"""
cli_controls.py – Configurable, non-blocking terminal hotkey controls & clean Ctrl+C menu.
Supports safe Ctrl+<key> combinations (e.g. ctrl+p, ctrl+r, ctrl+n, ctrl+x) or plain single keys
loaded from smart_engine/hotkeys.json so shortcuts can be changed anytime without editing code.
"""
import json
import os
import sys
import threading
import time
from typing import Dict, Optional

try:
    import msvcrt
except ImportError:
    msvcrt = None

DEFAULT_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hotkeys.json")

DEFAULT_HOTKEYS = {
    "pause": "ctrl+p",
    "resume": "ctrl+r",
    "skip": "ctrl+n",
    "stop": "ctrl+x",
}

RESERVED_KEYS = {
    "ctrl+c": "reserved by terminal interrupt (handled automatically as clean menu/exit)",
    "ctrl+s": "reserved by terminal output freeze (XOFF)",
    "ctrl+q": "reserved by terminal output resume (XON)",
    "ctrl+z": "reserved by terminal EOF/suspend",
    "ctrl+v": "reserved by terminal paste",
}


def parse_key_spec(spec: str) -> Optional[bytes]:
    """Converts a human-readable key spec like 'ctrl+p' or 'p' to its raw terminal byte."""
    if not isinstance(spec, str):
        return None
    s = spec.strip().lower()
    if not s:
        return None
    if s.startswith("ctrl+"):
        ch = s[5:]
        if len(ch) == 1 and "a" <= ch <= "z":
            return bytes([ord(ch) - 96])
        return None
    if len(s) == 1 and 32 <= ord(s) <= 126:
        return s.encode("ascii")
    return None


def format_key_label(spec: str) -> str:
    """Formats 'ctrl+p' -> 'Ctrl+P', 'p' -> 'P'."""
    s = str(spec).strip()
    if s.lower().startswith("ctrl+"):
        return f"Ctrl+{s[5:].upper()}"
    return s.upper()


def load_hotkeys(config_path: str = DEFAULT_CONFIG_PATH) -> Dict[str, str]:
    """Loads hotkey bindings from JSON config, falling back safely to defaults."""
    bindings = dict(DEFAULT_HOTKEYS)
    if config_path and os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for action in DEFAULT_HOTKEYS:
                    if action in raw and raw[action]:
                        spec = str(raw[action]).strip().lower()
                        if spec in RESERVED_KEYS:
                            print(
                                f"  [!] Hotkey '{spec}' for '{action}' is {RESERVED_KEYS[spec]}; "
                                f"keeping default '{DEFAULT_HOTKEYS[action]}'."
                            )
                            continue
                        if parse_key_spec(spec) is not None:
                            bindings[action] = spec
                        else:
                            print(
                                f"  [!] Invalid hotkey '{raw[action]}' for '{action}'; "
                                f"keeping default '{DEFAULT_HOTKEYS[action]}'."
                            )
        except Exception as e:
            print(f"  [!] Could not read hotkeys config ({e}); using defaults.")

    # Guard against duplicate bindings (two actions mapped to the same key)
    seen = {}
    for action, spec in list(bindings.items()):
        raw_key = parse_key_spec(spec)
        if raw_key in seen:
            print(
                f"  [!] Duplicate hotkey '{spec}' for '{action}' (already used by '{seen[raw_key]}'); "
                f"falling back to defaults for all hotkeys."
            )
            return dict(DEFAULT_HOTKEYS)
        seen[raw_key] = action
    return bindings


class CLIController:
    """Non-blocking background keyboard listener for Pause, Resume, Skip, and Stop."""

    def __init__(self, config_path: str = DEFAULT_CONFIG_PATH, enable_listener: bool = True):
        self.config_path = config_path
        self.bindings = load_hotkeys(config_path)
        self._key_to_action = {}
        for action, spec in self.bindings.items():
            raw = parse_key_spec(spec)
            if raw is not None:
                self._key_to_action[raw] = action
                # Also map uppercase variant for plain letters
                if not spec.startswith("ctrl+"):
                    self._key_to_action[raw.upper()] = action

        self._paused = threading.Event()
        self._skip = threading.Event()
        self._stop = threading.Event()
        self._in_prompt = threading.Event()
        self._shutdown = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._enable_listener = enable_listener

    def flush_input_buffer(self):
        """Drains any stale buffered keypresses from this console's stdin."""
        if msvcrt is None or not sys.stdin or not sys.stdin.isatty():
            return
        try:
            while msvcrt.kbhit():
                msvcrt.getch()
        except Exception:
            pass

    def banner(self) -> str:
        return (
            f"[*] Controls (this terminal only): "
            f"[{format_key_label(self.bindings['pause'])}] Pause | "
            f"[{format_key_label(self.bindings['resume'])}] Resume | "
            f"[{format_key_label(self.bindings['skip'])}] Skip | "
            f"[{format_key_label(self.bindings['stop'])}] Stop | "
            f"[Ctrl+C] Clean Menu"
        )

    def start(self):
        """
        Starts daemon listener thread on interactive Windows terminals.
        Uses process-local msvcrt console stdin (never global OS keyboard hooks),
        so keystrokes typed in other applications are never captured.
        """
        if not self._enable_listener or msvcrt is None or not sys.stdin or not sys.stdin.isatty():
            return
        if self._thread and self._thread.is_alive():
            return
        self.flush_input_buffer()
        self._shutdown.clear()
        self._thread = threading.Thread(target=self._listen_loop, name="cli-hotkeys", daemon=True)
        self._thread.start()

    def stop(self):
        """Stops the background keyboard listener cleanly."""
        self._shutdown.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.3)
        self._thread = None

    def _listen_loop(self):
        while not self._shutdown.is_set():
            try:
                if not self._in_prompt.is_set() and msvcrt.kbhit():
                    ch = msvcrt.getch()
                    # Consume extended key prefix (arrows/F-keys) so next byte isn't misread
                    if ch in (b"\x00", b"\xe0"):
                        if msvcrt.kbhit():
                            msvcrt.getch()
                        continue
                    self.handle_raw_key(ch)
            except Exception:
                pass
            time.sleep(0.05)

    def pause_listener_for_prompt(self):
        """Suspends background getch() while interactive input() prompt is active."""
        self._in_prompt.set()
        time.sleep(0.06)
        self.flush_input_buffer()

    def resume_listener_after_prompt(self):
        """Resumes background getch() after interactive input() prompt closes."""
        self.flush_input_buffer()
        self._in_prompt.clear()

    def handle_raw_key(self, raw_key: bytes) -> Optional[str]:
        """Processes a raw key byte and updates controller state. Returns triggered action."""
        action = self._key_to_action.get(raw_key)
        if not action:
            return None
        if action == "pause":
            if not self._paused.is_set():
                self._paused.set()
                print(
                    f"\n  [||] PAUSE requested ({format_key_label(self.bindings['pause'])}). "
                    f"Will pause at next safe checkpoint..."
                )
        elif action == "resume":
            if self._paused.is_set():
                self._paused.clear()
                print(f"\n  [>] RESUMED ({format_key_label(self.bindings['resume'])}).")
        elif action == "skip":
            self._skip.set()
            self._paused.clear()
            print(
                f"\n  [>>] SKIP requested ({format_key_label(self.bindings['skip'])}). "
                f"Moving to next consumer at next safe checkpoint..."
            )
        elif action == "stop":
            self._stop.set()
            self._paused.clear()
            print(
                f"\n  [x] STOP requested ({format_key_label(self.bindings['stop'])}). "
                f"Saving progress and exiting cleanly..."
            )
        return action

    @property
    def is_paused(self) -> bool:
        return self._paused.is_set()

    def should_stop(self) -> bool:
        return self._stop.is_set()

    def skip_requested(self) -> bool:
        return self._skip.is_set()

    def consume_skip(self) -> bool:
        if self._skip.is_set():
            self._skip.clear()
            return True
        return False

    def request_pause(self):
        self._paused.set()

    def request_resume(self):
        self._paused.clear()

    def request_skip(self):
        self._skip.set()
        self._paused.clear()

    def request_stop(self):
        self._stop.set()
        self._paused.clear()

    def wait_if_paused(self, context: str = "") -> str:
        """
        Blocks cleanly while paused.
        Returns 'continue', 'skip', or 'stop'.
        """
        if self._stop.is_set():
            return "stop"
        if self._skip.is_set():
            return "skip"
        if not self._paused.is_set():
            return "continue"

        label = f" ({context})" if context else ""
        print(
            f"\n  [||] PAUSED{label} | "
            f"[{format_key_label(self.bindings['resume'])}] Resume | "
            f"[{format_key_label(self.bindings['skip'])}] Skip | "
            f"[{format_key_label(self.bindings['stop'])}] Stop"
        )
        while self._paused.is_set() and not self._shutdown.is_set():
            if self._stop.is_set():
                return "stop"
            if self._skip.is_set():
                return "skip"
            time.sleep(0.1)
        if self._stop.is_set():
            return "stop"
        if self._skip.is_set():
            return "skip"
        return "continue"

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()


def prompt_interrupt_action(ca: str, idx: int, total: int) -> str:
    """
    Displays a clean, traceback-free menu after Ctrl+C.
    Returns one of: 'retry', 'skip', 'stop'.
    """
    print(f"\n{'='*60}")
    print(f" [!] PAUSED / INTERRUPTED on [{idx}/{total}] CA={ca}")
    print("     [c] Retry / Continue current consumer")
    print("     [n] Skip this consumer & try NEXT")
    print("     [p] Stay paused (press Enter when ready)")
    print("     [q] Save progress, sync completed bills & Stop")
    print(f"{'='*60}")
    while True:
        try:
            choice = input(" Select [c/n/p/q]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print("\n [!] Second Ctrl+C detected – stopping cleanly...")
            return "stop"

        if choice in ("c", "r", "retry", "continue"):
            return "retry"
        if choice in ("n", "s", "next", "skip"):
            return "skip"
        if choice in ("p", "pause"):
            try:
                input(" [||] Holding pause. Press Enter to resume menu... ")
            except (KeyboardInterrupt, EOFError):
                return "stop"
            continue
        if choice in ("q", "stop", "quit", "exit", ""):
            return "stop"
        print("  [!] Please enter c, n, p, or q.")
