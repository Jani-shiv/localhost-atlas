"""CLI: atlas [--json] [--ssh host] [--sort port|uptime|memory] | kill/restart | serve | watch |
doctor | history | alert | export"""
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
from .insights import (desktop_notify, discover_ssh, export_report,
                       find_alerts, history_events, load_history,
                       record_snapshot, render_history)

__all__ = ["PROTECTED", "cmd_alert", "cmd_doctor", "cmd_export",
           "cmd_history", "cmd_kill", "cmd_restart", "cmd_watch", "main"]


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


def cmd_watch(interval=2.0, discover_fn=discover, sleep_fn=time.sleep,
              out=None, max_frames=None):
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
            out("\033[2J\033[H", end="")
            out("🗺️  Localhost Atlas — watching "
                f"(refresh every {interval:g}s, Ctrl+C to stop)\n")
            out(render_table(discover_fn()))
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


def _record(services):
    """Best-effort history snapshot; never breaks the map."""
    if os.environ.get("ATLAS_NO_HISTORY"):
        return
    try:
        record_snapshot(services)
    except Exception:
        pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("kill", "restart"):
        action = argv[0]
        parser = argparse.ArgumentParser(prog=f"atlas {action}")
        parser.add_argument("port", type=int)
        parser.add_argument("--force", action="store_true",
                            help="allow touching protected processes")
        args = parser.parse_args(argv[1:])
        handler = cmd_kill if action == "kill" else cmd_restart
        return handler(args.port, force=args.force)
    if argv and argv[0] == "watch":
        parser = argparse.ArgumentParser(prog="atlas watch")
        parser.add_argument("--interval", type=float, default=2.0,
                            help="seconds between refreshes (default 2)")
        args = parser.parse_args(argv[1:])
        return cmd_watch(interval=args.interval)
    if argv and argv[0] == "doctor":
        parser = argparse.ArgumentParser(prog="atlas doctor")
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
        parser = argparse.ArgumentParser(prog="atlas history")
        parser.add_argument("--json", action="store_true",
                            help="output snapshots and events as JSON")
        args = parser.parse_args(argv[1:])
        return cmd_history(json_output=args.json)
    if argv and argv[0] == "alert":
        parser = argparse.ArgumentParser(prog="atlas alert")
        parser.add_argument("--interval", type=float, default=30.0,
                            help="seconds between checks (default 30)")
        parser.add_argument("--once", action="store_true",
                            help="check once; exit 1 if alerts are found")
        args = parser.parse_args(argv[1:])
        return cmd_alert(interval=args.interval, once=args.once)
    if argv and argv[0] == "export":
        parser = argparse.ArgumentParser(prog="atlas export")
        parser.add_argument("--format", choices=("html", "json"),
                            default="html", help="report format")
        parser.add_argument("-o", "--output",
                            help="output file (default atlas-report.<fmt>)")
        args = parser.parse_args(argv[1:])
        return cmd_export(fmt=args.format, output=args.output)
    if argv and argv[0] == "completions":
        parser = argparse.ArgumentParser(prog="atlas completions")
        parser.add_argument("shell", choices=SHELLS,
                            help="shell to print a completion script for")
        args = parser.parse_args(argv[1:])
        print(completion_script(args.shell), end="")
        return 0
    if argv and argv[0] == "serve":
        from .server import serve
        parser = argparse.ArgumentParser(prog="atlas serve")
        parser.add_argument("--port", type=int, default=8765,
                            help="dashboard port (default 8765)")
        args = parser.parse_args(argv[1:])
        return serve(args.port)
    parser = argparse.ArgumentParser(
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
        print(render_table(services))
        if not args.ssh:
            print("\nTip: `atlas kill <port>` stops a service, "
                  "`atlas restart <port>` restarts it, "
                  "`atlas watch` refreshes live, `atlas doctor` checks "
                  "health, `atlas history` shows what came and went, "
                  "`atlas serve` opens the dashboard.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
