"""Desktop notifications without a dependency.

Preferred: the terminal's own notification escape sequence, which also works
when gtop-tui itself runs on a remote machine. Otherwise the system's command
(`osascript` / `notify-send`) when this is a local desktop session.
"""
from __future__ import annotations

import html
import os
import shutil
import sys
from subprocess import DEVNULL, Popen
from typing import Callable, Mapping, Optional

# Terminals that show OSC 9 as a desktop notification.
_OSC9_PROGRAMS = {"iterm.app", "wezterm", "ghostty"}
_OSC9_TERMS = {"xterm-kitty", "xterm-ghostty"}


def _one_line(text: str) -> str:
    """Host and job names come from remote machines: no control characters may
    reach the terminal (they could end the escape sequence and start another)."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())


def terminal_sequence(title: str, body: str, env: Mapping[str, str]) -> Optional[str]:
    if env.get("TMUX") or env.get("STY"):
        return None     # multiplexers swallow the sequence
    programs = {env.get("TERM_PROGRAM", "").lower(), env.get("LC_TERMINAL", "").lower()}
    if env.get("TERM") in _OSC9_TERMS or programs & (_OSC9_PROGRAMS | {"iterm2"}):
        return f"\x1b]9;{_one_line(f'{title}: {body}')}\x07"
    return None


def system_command(title: str, body: str, env: Mapping[str, str], platform: str) -> Optional[list[str]]:
    if env.get("SSH_CONNECTION") or env.get("SSH_TTY"):
        return None     # would pop up on the remote machine, if anywhere
    title, body = _one_line(title), _one_line(body)
    if platform == "darwin" and shutil.which("osascript"):
        # The text travels as arguments, never as AppleScript source.
        return [
            "osascript",
            "-e", "on run argv",
            "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
            "-e", "end run",
            title, body,
        ]
    if platform.startswith("linux") and (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        if shutil.which("notify-send"):
            return ["notify-send", "--app-name=gtop-tui", "--", title, html.escape(body, quote=False)]
    return None


def send(title: str, body: str, write_terminal: Callable[[str], None]) -> None:
    """Best effort: the in-app notice and the bell never depend on it."""
    sequence = terminal_sequence(title, body, os.environ)
    if sequence is not None:
        write_terminal(sequence)
        return
    command = system_command(title, body, os.environ, sys.platform)
    if command is None:
        return
    try:
        Popen(
            command,
            stdin=DEVNULL,
            stdout=DEVNULL,
            stderr=DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass
