"""CLI: atlas [--json] [--ssh host] [--sort port|uptime|memory] | top |
kill/restart | serve | watch | completions |
doctor | history | alert | export | who/free | env | diff | share"""
import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import time

from .core import (HIGH_MEMORY_MB, PROTECTED, diagnose, discover,
                   discover_all, process_cmdline, process_cwd, render_doctor,
                   render_table, sort_services)
from .completions import SHELLS, completion_script
from .features import (diff_since, render_diff, render_env_scan,
                       render_solve, scan_env, share_summary, solve_port,
                       valid_port, write_share)
from .insights import (desktop_notify, discover_ssh, export_report,
                       find_alerts, history_events, load_history,
                       record_snapshot, render_history)

__all__ = ["PROTECTED", "cmd_alert", "cmd_diff", "cmd_doctor", "cmd_env",
           "cmd_export", "cmd_free", "cmd_history", "cmd_kill",
           "cmd_restart", "cmd_share", "cmd_top", "cmd_watch", "cmd_who",
           "main"]


def _find(port):
    matches = [s for s in discover() if s.port == port and s.pid]
    return matches[0] if matches else None


def _guard(svc, force):
    if svc.process.lower() in PROTECTED and not force:
        print(f"Refusing to touch protected process {svc.process} "
              f"(PID {svc.pid}). Use --force if you really mean it.")
        return False
    return True


def cmd_kill(port, force=False, input_fn=input):
    svc = _find(port)
    if svc is None:
        print(f"Nothing with a known PID is listening on port {port}.")
        return 1
    if not _guard(svc, force):
        return 1
    answer = input_fn(f"Kill {svc.process} (PID {svc.pid}) on port {port}? [y/N] ")
    if answer.strip().lower() not in ("y", "yes"):
        print("Cancelled.")
        return 1
    try:
        os.kill(svc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError) as exc:
        print(f"Could not kill PID {svc.pid}: {exc}")
        return 1
    print(f"Sent SIGTERM to {svc.process} (PID {svc.pid}).")
    return 0


def _wait_exit(pid, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        time.sleep(0.1)
    return False


def _spawn(cmdline, cwd):
    proc = subprocess.Popen(
        cmdline, cwd=cwd or None, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True)
    return proc.pid


def cmd_restart(port, force=False, input_fn=input):
    svc = _find(port)
    if svc is None:
        print(f"Nothing with a known PID is listening on port {port}.")
        return 1
    if not _guard(svc, force):
        return 1
    cmdline = process_cmdline(svc.pid)
    if not cmdline:
        print(f"Cannot restart {svc.process} (PID {svc.pid}): its command "
              "line is not readable on this platform. Stop it with "
              f"`atlas kill {port}` and start it the usual way.")
        return 1
    cwd = process_cwd(svc.pid)
    print(f"Restart {svc.process} (PID {svc.pid}) on port {port}?")
    print(f"  command: {shlex.join(cmdline)}")
    if cwd:
        print(f"  cwd:     {cwd}")
    answer = input_fn("Proceed? [y/N] ")
    if answer.strip().lower() not in ("y", "yes"):
        print("Cancelled.")
        return 1
    try:
        os.kill(svc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError) as exc:
        print(f"Could not stop PID {svc.pid}: {exc}")
        return 1
    if not _wait_exit(svc.pid):
        print(f"PID {svc.pid} is still running after SIGTERM; not respawning "
              "a second copy. Check it, then retry.")
        return 1
    try:
        new_pid = _spawn(cmdline, cwd)
    except OSError as exc:
        print(f"Stopped the old process but could not respawn it: {exc}")
        print(f"Start it manually: {shlex.join(cmdline)}")
        return 1
    print(f"Restarted {svc.process}: PID {svc.pid} → {new_pid} (port {port}).")
    return 0


def _color_enabled(no_color=False):
    """Honor NO_COLOR even when empty; never color redirected output."""
    return not no_color and "NO_COLOR" not in os.environ and sys.stdout.isatty()


def cmd_watch(interval=2.0, discover_fn=discover, sleep_fn=time.sleep,
              out=None, max_frames=None, no_color=False):
    """Live-refreshing table until Ctrl+C (max_frames is for tests)."""
    if out is None:
        def out(*args, **kwargs):
            print(*args, flush=True, **kwargs)
    if interval <= 0:
        print("Interval must be greater than 0 seconds.")
        return 2
    frames = 0
    try:
        while max_frames is None or frames < max_frames:
            color = _color_enabled(no_color)
            if color:
                out("\033[2J\033[H", end="")
            out("🗺️  Localhost Atlas — watching "
                f"(refresh every {interval:g}s, Ctrl+C to stop)\n")
            out(render_table(discover_fn(), color=color))
            frames += 1
            if max_frames is None or frames < max_frames:
                sleep_fn(interval)
    except KeyboardInterrupt:
        out("\nStopped watching.")
    return 0


def cmd_doctor(json_output=False, memory_threshold_mb=HIGH_MEMORY_MB,
               services=None, out=print):
    """Health report; exit 1 when issues are found, else 0."""
    services = discover_all() if services is None else services
    issues = diagnose(services, memory_threshold_mb=memory_threshold_mb)
    if json_output:
        out(json.dumps({"ok": not issues,
                        "services_checked": len(services),
                        "issues": [i.to_dict() for i in issues]}, indent=2))
    else:
        out(render_doctor(issues, len(services)))
    return 1 if issues else 0


def cmd_history(json_output=False, snapshots=None, out=print):
    """Show recorded port start/stop events and an ASCII timeline."""
    snapshots = load_history() if snapshots is None else snapshots
    if json_output:
        out(json.dumps({"snapshots": snapshots,
                        "events": history_events(snapshots)}, indent=2))
    else:
        out(render_history(snapshots))
    return 0


def _previous_ports():
    snapshots = load_history()
    if not snapshots:
        return None
    return {p for p in snapshots[-1].get("ports") or []
            if isinstance(p, int)}


def cmd_alert(interval=30.0, once=False, discover_fn=discover,
              sleep_fn=time.sleep, notify_fn=desktop_notify, out=print,
              max_cycles=None, previous_ports="history"):
    """Watch for new listeners and zombies. --once exits 1 on alerts."""
    if interval <= 0:
        print("Interval must be greater than 0 seconds.")
        return 2
    if previous_ports == "history":
        previous_ports = _previous_ports()
    seen_zombies: set[int] = set()
    cycles = 0
    try:
        while max_cycles is None or cycles < max_cycles:
            services = discover_fn()
            alerts = find_alerts(services, previous_ports)
            fresh = [a for a in alerts
                     if a.kind != "zombie" or a.port not in seen_zombies]
            for alert in fresh:
                out(f"🚨 [{alert.kind}] {alert.message}")
                notify_fn("Localhost Atlas", alert.message)
                if alert.kind == "zombie":
                    seen_zombies.add(alert.port)
            if once:
                if not alerts:
                    out("No alerts: no new listeners, no zombies. ✅")
                return 1 if alerts else 0
            previous_ports = {s.port for s in services}
            cycles += 1
            if max_cycles is None or cycles < max_cycles:
                sleep_fn(interval)
    except KeyboardInterrupt:
        out("\nStopped watching for alerts.")
    return 0


def cmd_export(fmt="html", output=None, services=None, out=print):
    """Write a standalone HTML (or JSON) report of the current map."""
    services = discover() if services is None else services
    try:
        target = export_report(services, fmt=fmt, output=output)
    except (ValueError, OSError) as exc:
        print(f"Export failed: {exc}")
        return 1
    out(f"Wrote {target} ({len(services)} service(s), {fmt}).")
    return 0


def _kill_service(svc):
    """SIGTERM an already-confirmed service; returns a status message."""
    if svc.process.lower() in PROTECTED:
        return (f"Refusing to touch protected process {svc.process} "
                f"(PID {svc.pid}).")
    try:
        os.kill(svc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError) as exc:
        return f"Could not kill PID {svc.pid}: {exc}"
    return f"Sent SIGTERM to {svc.process} (PID {svc.pid})."


def _restart_service(svc):
    """Restart an already-confirmed service; returns a status message."""
    if svc.process.lower() in PROTECTED:
        return (f"Refusing to touch protected process {svc.process} "
                f"(PID {svc.pid}).")
    cmdline = process_cmdline(svc.pid)
    if not cmdline:
        return (f"Cannot restart {svc.process} (PID {svc.pid}): its "
                "command line is not readable on this platform.")
    cwd = process_cwd(svc.pid)
    try:
        os.kill(svc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError) as exc:
        return f"Could not stop PID {svc.pid}: {exc}"
    if not _wait_exit(svc.pid):
        return (f"PID {svc.pid} is still running after SIGTERM; "
                "not respawning a second copy.")
    try:
        new_pid = _spawn(cmdline, cwd)
    except OSError as exc:
        return (f"Stopped the old process but could not respawn it: "
                f"{exc}. Start it manually: {shlex.join(cmdline)}")
    return (f"Restarted {svc.process}: PID {svc.pid} → {new_pid} "
            f"(port {svc.port}).")


def cmd_top(interval=2.0, discover_fn=discover, out=print, is_tty=None,
            no_color=False):
    """Live terminal map: arrows select, k kill, r restart, q quit."""
    from .tui import run_top
    return run_top(discover_fn, _kill_service, _restart_service,
                   interval=interval, out=out, is_tty=is_tty,
                   no_color=no_color or "NO_COLOR" in os.environ)


def cmd_who(port, json_output=False, services=None, out=print,
            is_free_fn=None):
    """Who is on this port? Exit 0 when taken, 1 when free."""
    services = discover() if services is None else services
    kwargs = {} if is_free_fn is None else {"is_free_fn": is_free_fn}
    result = solve_port(services, port, **kwargs)
    out(json.dumps(result, indent=2) if json_output
        else render_solve(result))
    return 1 if result["free"] else 0


def cmd_free(port, json_output=False, services=None, out=print,
             is_free_fn=None):
    """Is this port free — and if not, which nearby ports are?"""
    services = discover() if services is None else services
    kwargs = {} if is_free_fn is None else {"is_free_fn": is_free_fn}
    result = solve_port(services, port, **kwargs)
    out(json.dumps(result, indent=2) if json_output
        else render_solve(result))
    return 0


def cmd_env(path=".", json_output=False, services=None, out=print):
    """.env declared ports vs reality. Exit 1 if any need attention."""
    services = discover() if services is None else services
    entries = scan_env(path, services)
    if json_output:
        out(json.dumps([e.to_dict() for e in entries], indent=2))
    else:
        out(render_env_scan(entries, path))
    return 1 if any(e.status != "listening" for e in entries) else 0


def cmd_diff(since="yesterday", json_output=False, snapshots=None,
             services=None, out=print, now=None):
    """What started/stopped since a point in recorded history."""
    snapshots = load_history() if snapshots is None else snapshots
    services = discover() if services is None else services
    try:
        result = diff_since(snapshots, services, spec=since, now=now)
    except ValueError as exc:
        print(str(exc))
        return 2
    out(json.dumps(result, indent=2) if json_output
        else render_diff(result))
    return 0


def cmd_share(output=None, services=None, out=print, summary_only=False):
    """Write one shareable HTML file + copy-ready summary.

    Nothing is uploaded: the file is local, sharing it (chat attachment,
    issue, any static host or gist you choose) is up to you.
    """
    services = discover() if services is None else services
    summary = share_summary(services)
    if summary_only:
        out(summary)
        return 0
    try:
        target = write_share(services, output=output)
    except OSError as exc:
        print(f"Share failed: {exc}")
        return 1
    out(summary)
    out("")
    out(f"Wrote {target} — one standalone file, nothing uploaded. "
        "Attach it in chat/an issue, or put it on any static host "
        "or gist yourself to share a link.")
    return 0


def _record(services):
    """Best-effort history snapshot; never breaks the map."""
    if os.environ.get("ATLAS_NO_HISTORY"):
        return
    try:
        record_snapshot(services)
    except Exception:
        pass


def _parser(*args, **kwargs):
    parser = argparse.ArgumentParser(*args, **kwargs)
    parser.add_argument("--no-color", action="store_true",
                        help="disable ANSI output (also honors NO_COLOR)")
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Also allow the global switch before a subcommand.
    if len(argv) > 1 and argv[0] == "--no-color" and not argv[1].startswith("-"):
        argv = argv[1:] + ["--no-color"]
    if argv and argv[0] in ("kill", "restart"):
        action = argv[0]
        parser = _parser(prog=f"atlas {action}")
        parser.add_argument("port", type=int)
        parser.add_argument("--force", action="store_true",
                            help="allow touching protected processes")
        args = parser.parse_args(argv[1:])
        handler = cmd_kill if action == "kill" else cmd_restart
        return handler(args.port, force=args.force)
    if argv and argv[0] == "watch":
        parser = _parser(prog="atlas watch")
        parser.add_argument("--interval", type=float, default=2.0,
                            help="seconds between refreshes (default 2)")
        args = parser.parse_args(argv[1:])
        return cmd_watch(interval=args.interval, no_color=args.no_color)
    if argv and argv[0] == "doctor":
        parser = _parser(prog="atlas doctor")
        parser.add_argument("--json", action="store_true",
                            help="output JSON instead of a report")
        parser.add_argument("--memory-mb", type=float,
                            default=HIGH_MEMORY_MB,
                            help="flag services holding at least this "
                                 f"much memory (default {HIGH_MEMORY_MB:g})")
        args = parser.parse_args(argv[1:])
        return cmd_doctor(json_output=args.json,
                          memory_threshold_mb=args.memory_mb)
    if argv and argv[0] == "history":
        parser = _parser(prog="atlas history")
        parser.add_argument("--json", action="store_true",
                            help="output snapshots and events as JSON")
        args = parser.parse_args(argv[1:])
        return cmd_history(json_output=args.json)
    if argv and argv[0] == "alert":
        parser = _parser(prog="atlas alert")
        parser.add_argument("--interval", type=float, default=30.0,
                            help="seconds between checks (default 30)")
        parser.add_argument("--once", action="store_true",
                            help="check once; exit 1 if alerts are found")
        args = parser.parse_args(argv[1:])
        return cmd_alert(interval=args.interval, once=args.once)
    if argv and argv[0] == "export":
        parser = _parser(prog="atlas export")
        parser.add_argument("--format", choices=("html", "json"),
                            default="html", help="report format")
        parser.add_argument("-o", "--output",
                            help="output file (default atlas-report.<fmt>)")
        args = parser.parse_args(argv[1:])
        return cmd_export(fmt=args.format, output=args.output)
    if argv and argv[0] == "top":
        parser = _parser(prog="atlas top")
        parser.add_argument("--interval", type=float, default=2.0,
                            help="seconds between refreshes (default 2)")
        args = parser.parse_args(argv[1:])
        return cmd_top(interval=args.interval, no_color=args.no_color)
    if argv and argv[0] in ("who", "free"):
        action = argv[0]
        parser = _parser(
            prog=f"atlas {action}",
            description="Who is on a port, and which nearby ports "
                        "are free?" if action == "who" else
            "Is a port free — and if not, which nearby ports are?")
        parser.add_argument("port", type=valid_port)
        parser.add_argument("--json", action="store_true",
                            help="output JSON instead of a report")
        args = parser.parse_args(argv[1:])
        handler = cmd_who if action == "who" else cmd_free
        return handler(args.port, json_output=args.json)
    if argv and argv[0] == "env":
        parser = _parser(
            prog="atlas env",
            description="Compare PORT variables in .env files with "
                        "what is actually listening. Values are never "
                        "printed, only names and ports.")
        parser.add_argument("path", nargs="?", default=".",
                            help="file or directory to scan (default .)")
        parser.add_argument("--json", action="store_true",
                            help="output JSON instead of a report")
        args = parser.parse_args(argv[1:])
        return cmd_env(path=args.path, json_output=args.json)
    if argv and argv[0] == "diff":
        parser = _parser(
            prog="atlas diff",
            description="What started or stopped since a point in "
                        "recorded history.")
        parser.add_argument("--since", default="yesterday",
                            help="yesterday, 24h, 3d, or a date like "
                                 "2026-12-30 (default yesterday)")
        parser.add_argument("--json", action="store_true",
                            help="output JSON instead of a report")
        args = parser.parse_args(argv[1:])
        return cmd_diff(since=args.since, json_output=args.json)
    if argv and argv[0] == "share":
        parser = _parser(
            prog="atlas share",
            description="Write one standalone HTML report plus a "
                        "copy-ready summary. Nothing is uploaded.")
        parser.add_argument("-o", "--output",
                            help="output file (default atlas-share.html)")
        parser.add_argument("--summary-only", action="store_true",
                            help="print only the copy-ready summary")
        args = parser.parse_args(argv[1:])
        return cmd_share(output=args.output,
                         summary_only=args.summary_only)
    if argv and argv[0] == "completions":
        parser = _parser(prog="atlas completions")
        parser.add_argument("shell", choices=SHELLS,
                            help="shell to print a completion script for")
        args = parser.parse_args(argv[1:])
        print(completion_script(args.shell), end="")
        return 0
    if argv and argv[0] == "serve":
        from .server import serve
        parser = _parser(prog="atlas serve")
        parser.add_argument("--port", type=int, default=8765,
                            help="dashboard port (default 8765)")
        args = parser.parse_args(argv[1:])
        return serve(args.port)
    parser = _parser(
        prog="atlas", description="See everything running on your localhost.")
    parser.add_argument("--json", action="store_true",
                        help="output JSON instead of a table")
    parser.add_argument("--sort", choices=("port", "uptime", "memory"),
                        default="port",
                        help="sort by port ascending (default), or uptime/memory "
                             "descending with unknown values last")
    parser.add_argument("--ssh", metavar="USER@HOST",
                        help="map a remote host over SSH instead of "
                             "this machine (read-only)")
    args = parser.parse_args(argv)
    if args.ssh:
        try:
            services = discover_ssh(args.ssh)
        except (ValueError, RuntimeError) as exc:
            print(str(exc))
            return 1
    else:
        services = discover()
        _record(services)
    services = sort_services(services, args.sort)
    if args.json:
        print(json.dumps([s.to_dict() for s in services], indent=2))
    else:
        where = f" on {args.ssh}" if args.ssh else ""
        print(f"🗺️  Localhost Atlas{where}\n")
        print(render_table(services, color=_color_enabled(args.no_color)))
        if not args.ssh:
            print("\nTip: `atlas top` is the live map (arrows + k/r/q), "
                  "`atlas kill <port>` stops a service, "
                  "`atlas who <port>` names a port's owner and free "
                  "alternatives, `atlas env` checks .env ports against "
                  "reality, `atlas diff` shows what changed since "
                  "yesterday, `atlas doctor` checks health, "
                  "`atlas serve` opens the dashboard.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
