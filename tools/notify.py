"""
tools/notify.py

End-of-run audible signal. Zero dependencies: winsound is stdlib on Windows.

Why not print("\\a")?  Windows Terminal and PowerShell do not ring a bell on
BEL by default, and it is silent entirely when stdout is redirected (Tee-Object).
winsound talks to the audio endpoint directly and ignores redirection.

Never raises: a notification failure must not mask a backtest result.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

# (frequency Hz, duration ms). Rising = finished well, falling = trouble.
_PATTERNS = {
    "complete":  [(880, 130), (1175, 130), (1568, 240)],
    "no_trades": [(740, 170), (740, 170)],
    "aborted":   [(523, 200), (392, 200), (262, 340)],
}


def _play(tones: list[tuple[int, int]]) -> bool:
    if sys.platform == "win32":
        try:
            import winsound
            for freq, ms in tones:
                winsound.Beep(freq, ms)
            return True
        except Exception:
            # Beep can fail with no audio endpoint. System sound is the net.
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
                return True
            except Exception:
                return False

    if sys.platform == "darwin":
        try:
            subprocess.run(
                ["afplay", "/System/Library/Sounds/Glass.aiff"],
                check=False, timeout=5,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            return False

    # Linux / other: BEL to the real terminal. Best effort only.
    try:
        for _ in tones:
            sys.stdout.write("\a")
            sys.stdout.flush()
            time.sleep(0.18)
        return True
    except Exception:
        return False


def notify(kind: str = "complete", label: str = "", enabled: bool = True) -> None:
    """Fire the end-of-run signal. Swallows every exception."""
    try:
        if not enabled or os.getenv("FOJ_NO_SOUND", "").strip() == "1":
            return
        kind = kind if kind in _PATTERNS else "aborted"
        ok = _play(_PATTERNS[kind])
        mark = {"complete": "✅", "no_trades": "⚪", "aborted": "⛔"}[kind]
        tail = "" if ok else "  (audio unavailable)"
        print(f"\n{mark} BACKTEST {kind.upper()}"
              f"{'  |  ' + label if label else ''}{tail}", flush=True)
    except Exception:
        pass