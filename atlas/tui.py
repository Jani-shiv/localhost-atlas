"""`atlas top` — live terminal map (curses, standard library only).

Arrow keys (or j) move, k kills the selected service after a y/N
confirm, r restarts it after a confirm, q quits. The state machine is
pure and testable; curses is only the paint. Without a TTY (or without
curses, e.g. Windows) it falls back to the plain table instead of
crashing.
"""
from __future__ import annotations

import sys

from .core import PROTECTED, Service, format_memory, format_uptime

KEY_UP = ("KEY_UP", "UP")
KEY_DOWN = ("KEY_DOWN", "DOWN", "j")
HEADER = "🗺️  Localhost Atlas — top"
FOOTER = "↑/↓ select · k kill · r restart · q quit"


class TopState:
    """Selection + pending-confirm state for the live map."""

    def __init__(self, services: list[Service]):
        self.services = list(services)
        self.selected = 0
        self.confirm: str | None = None   # "kill" | "restart"
        self.message = ""

    def refresh(self, services: list[Service]):
        """Swap in a fresh map, keeping the selection on the same port."""
        port = self.current.port if self.current else None
        self.services = list(services)
        if port is not None:
            for index, svc in enumerate(self.services):
                if svc.port == port:
                    self.selected = index
                    break
        self.selected = max(0, min(self.selected,
                                   len(self.services) - 1)) \
            if self.services else 0

    @property
    def current(self) -> Service | None:
        if not self.services:
            return None
        return self.services[max(0, min(self.selected,
                                        len(self.services) - 1))]

    def handle_key(self, key: str):
        """Apply one key. Returns ("quit"|"kill"|"restart", svc) or None.

        Kill/restart are only returned after an explicit y at the
        confirm prompt; any other key cancels.
        """
        if self.confirm:
            action, self.confirm = self.confirm, None
            if key.lower() == "y" and self.current is not None:
                return (action, self.current)
            self.message = "Cancelled."
            return None
        if key in ("q", "Q", "\x1b"):
            return ("quit", None)
        if not self.services:
            return None
        if key in KEY_UP:
            self.selected = max(0, self.selected - 1)
        elif key in KEY_DOWN:
            self.selected = min(len(self.services) - 1, self.selected + 1)
        elif key == "g":
            self.selected = 0
        elif key == "G":
            self.selected = len(self.services) - 1
        elif key in ("k", "r"):
            svc = self.current
            if svc is None or not svc.pid:
                self.message = "No known PID for that service — " \
                               "cannot touch it from here."
                return None
            if svc.process.lower() in PROTECTED:
                self.message = (f"Refusing to touch protected process "
                                f"{svc.process} (PID {svc.pid}).")
                return None
            self.confirm = "kill" if key == "k" else "restart"
            self.message = ""
        return None


def render_top_lines(state: TopState, width: int = 100,
                     height: int = 24) -> list[str]:
    """The whole screen as plain lines (curses just paints these)."""
    lines = [HEADER, ""]
    if not state.services:
        lines.append("Nothing listening. Your localhost is quiet. 🌙")
    else:
        lines.append(f"{'PORT':<7}{'PROCESS':<21}{'PID':<8}"
                     f"{'PROJECT':<21}{'UPTIME':<10}{'MEM':<10}LIKELY")
        # Keep the selected row visible in a short terminal.
        body_room = max(1, height - 6)
        start = 0
        if state.selected >= body_room:
            start = state.selected - body_room + 1
        for index, svc in enumerate(state.services[start:start + body_room],
                                    start=start):
            marker = "▶" if index == state.selected else " "
            uptime = format_uptime(svc.uptime_seconds)
            if svc.zombie_suspect:
                uptime += " ⚠"
            likely = svc.custom_name or svc.detail or svc.guess or "-"
            lines.append(
                f"{marker}{svc.port:<6}{svc.process[:20]:<21}"
                f"{str(svc.pid or '-'):<8}{(svc.project or '-')[:20]:<21}"
                f"{uptime:<10}{format_memory(svc.memory_mb):<10}{likely}")
        zombies = sum(1 for s in state.services if s.zombie_suspect)
        lines.append("")
        lines.append(f"{len(state.services)} service(s) listening."
                     + (f" ⚠ {zombies} running 24h+." if zombies else ""))
    lines.append("")
    if state.confirm and state.current is not None:
        svc = state.current
        verb = "Kill" if state.confirm == "kill" else "Restart"
        lines.append(f"{verb} {svc.process} (PID {svc.pid}) on port "
                     f"{svc.port}? [y/N]")
    elif state.message:
        lines.append(state.message)
    else:
        lines.append(FOOTER)
    return [line[:width] for line in lines]


def run_top(discover_fn, kill_fn, restart_fn, interval: float = 2.0,
            out=print, is_tty=None, no_color=False) -> int:
    """Curses loop; plain-table fallback when there is no terminal.

    kill_fn/restart_fn take a Service and return a status message, so
    the CLI's guarded kill/restart logic is reused, not duplicated.
    """
    if no_color:
        from .core import render_table
        out("ANSI output disabled; here is the plain map instead:")
        out(render_table(discover_fn()))
        return 0
    tty = (sys.stdout.isatty() and sys.stdin.isatty()) \
        if is_tty is None else is_tty
    try:
        import curses
    except ImportError:
        curses = None
    if not tty or curses is None:
        from .core import render_table
        out("`atlas top` needs an interactive terminal; "
            "here is the plain map instead:")
        out(render_table(discover_fn()))
        return 0

    state = TopState(discover_fn())

    def loop(screen):
        curses.curs_set(0)
        screen.timeout(int(interval * 1000))
        while True:
            height, width = screen.getmaxyx()
            screen.erase()
            for row, line in enumerate(
                    render_top_lines(state, width - 1, height)):
                if row >= height - 1:
                    break
                style = curses.A_REVERSE if line.startswith("▶") else 0
                try:
                    screen.addstr(row, 0, line, style)
                except curses.error:
                    pass
            screen.refresh()
            key = screen.getch()
            if key == -1:            # timeout: refresh the map
                state.refresh(discover_fn())
                continue
            name = {curses.KEY_UP: "KEY_UP",
                    curses.KEY_DOWN: "KEY_DOWN"}.get(key)
            if name is None:
                try:
                    name = chr(key)
                except (ValueError, OverflowError):
                    continue
            result = state.handle_key(name)
            if result is None:
                continue
            action, svc = result
            if action == "quit":
                return
            handler = kill_fn if action == "kill" else restart_fn
            state.message = handler(svc)
            state.refresh(discover_fn())

    try:
        curses.wrapper(loop)
    except KeyboardInterrupt:
        pass
    return 0
