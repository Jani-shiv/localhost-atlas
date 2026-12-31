"""Localhost Atlas: history, alerts, export and SSH discovery.

Standard library only, like the rest of the tool. Everything here is
local: history stays on your disk, alerts print (and optionally use the
desktop notifier), export writes a file, and SSH runs read-only socket
listing commands on a host you name.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .core import (Service, ZOMBIE_UPTIME_SECONDS, format_memory,
                   format_uptime, parse_docker_ps, parse_lsof,
                   parse_netstat, parse_ss)

HISTORY_CAP = 500
TIMELINE_WIDTH = 48


# ------------------------------------------------------------------ history

def history_path(env=None) -> Path:
    """ATLAS_HISTORY override, else ~/.local/share/localhost-atlas/history.json."""
    env = os.environ if env is None else env
    override = env.get("ATLAS_HISTORY")
    if override:
        return Path(override).expanduser()
    return (Path.home() / ".local" / "share" / "localhost-atlas"
            / "history.json")


def make_snapshot(services: list[Service], now: float | None = None) -> dict:
    now = time.time() if now is None else now
    return {
        "ts": now,
        "time": datetime.fromtimestamp(now, tz=timezone.utc)
                        .isoformat(timespec="seconds"),
        "ports": [s.port for s in services],
        "services": [{"port": s.port, "process": s.process, "pid": s.pid,
                      "source": s.source, "custom_name": s.custom_name}
                     for s in services],
    }


def load_history(path=None, env=None) -> list[dict]:
    """Stored snapshots, oldest first; [] if missing or unreadable."""
    try:
        data = json.loads(Path(path or history_path(env))
                          .expanduser().read_text())
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [snap for snap in data
            if isinstance(snap, dict) and isinstance(snap.get("ports"), list)]


def record_snapshot(services: list[Service], path=None, env=None,
                    now: float | None = None,
                    cap: int = HISTORY_CAP) -> dict | None:
    """Append one snapshot, keeping at most `cap`. None on write failure.

    Recording must never break the map itself, so failures are swallowed.
    """
    target = Path(path or history_path(env)).expanduser()
    snapshots = load_history(target)
    snapshot = make_snapshot(services, now=now)
    snapshots.append(snapshot)
    snapshots = snapshots[-cap:] if cap > 0 else snapshots
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(snapshots))
        tmp.replace(target)
    except OSError:
        return None
    return snapshot


def history_events(snapshots: list[dict]) -> list[dict]:
    """Port start/stop events between consecutive snapshots.

    The first snapshot reports every port as started (first seen).
    """
    events: list[dict] = []
    previous: dict[int, dict] = {}
    for index, snap in enumerate(snapshots):
        current = {}
        for svc in snap.get("services") or []:
            if isinstance(svc, dict) and isinstance(svc.get("port"), int):
                current[svc["port"]] = svc
        for port in snap.get("ports") or []:
            if isinstance(port, int):
                current.setdefault(port, {"port": port, "process": "unknown"})
        for port in sorted(current):
            if port not in previous:
                events.append({
                    "ts": snap.get("ts"), "time": snap.get("time", ""),
                    "event": "started", "port": port,
                    "process": current[port].get("process", "unknown"),
                    "first_seen": index == 0,
                })
        for port in sorted(previous):
            if port not in current:
                events.append({
                    "ts": snap.get("ts"), "time": snap.get("time", ""),
                    "event": "stopped", "port": port,
                    "process": previous[port].get("process", "unknown"),
                    "first_seen": False,
                })
        previous = current
    return events


def render_history(snapshots: list[dict]) -> str:
    if not snapshots:
        return ("No history yet. Run `atlas` a few times and the map "
                "will remember what came and went.")
    events = history_events(snapshots)
    lines = ["🕰️  Localhost Atlas history", "",
             f"{len(snapshots)} snapshot(s), {len(events)} event(s).", ""]
    for event in events[-30:]:
        mark = "▶" if event["event"] == "started" else "■"
        when = (event["time"] or "").replace("T", " ")[:19]
        lines.append(f"{mark} {when}  port {event['port']:<6} "
                     f"{event['event']:<7} {event['process']}")
    if len(events) > 30:
        lines.append(f"… and {len(events) - 30} earlier event(s) "
                     "(use --json for all).")

    window = snapshots[-TIMELINE_WIDTH:]
    ports = sorted({p for snap in window for p in snap.get("ports") or []
                    if isinstance(p, int)})
    if ports:
        lines += ["", "Timeline (oldest → newest, █ = listening):"]
        for port in ports:
            row = "".join("█" if port in (snap.get("ports") or []) else "·"
                          for snap in window)
            lines.append(f"{port:>6} {row}")
    return "\n".join(lines)


# ------------------------------------------------------------------- alerts

@dataclass
class Alert:
    kind: str           # "new-port" | "zombie"
    port: int
    process: str
    message: str

    def to_dict(self):
        return asdict(self)


def find_alerts(services: list[Service],
                previous_ports: set[int] | None = None) -> list[Alert]:
    """Zombie alerts always; new-port alerts when a baseline is known."""
    alerts: list[Alert] = []
    for svc in services:
        label = svc.custom_name or svc.process
        if previous_ports is not None and svc.port not in previous_ports:
            alerts.append(Alert(
                "new-port", svc.port, svc.process,
                f"New listener: {label} on port {svc.port} "
                f"(PID {svc.pid or '-'}, source {svc.source})."))
        if svc.zombie_suspect or (svc.uptime_seconds is not None
                                  and svc.uptime_seconds
                                  >= ZOMBIE_UPTIME_SECONDS):
            alerts.append(Alert(
                "zombie", svc.port, svc.process,
                f"Zombie suspect: {label} on port {svc.port} has been "
                f"running {format_uptime(svc.uptime_seconds)} (24h+). "
                f"Fix: `atlas kill {svc.port}` or "
                f"`atlas restart {svc.port}`."))
    return alerts


def desktop_notify(title: str, message: str, run_fn=subprocess.run,
                   which_fn=shutil.which) -> bool:
    """Best-effort desktop notification; False when no notifier exists."""
    try:
        if sys.platform == "darwin" and which_fn("osascript"):
            script = (f'display notification {json.dumps(message)} '
                      f'with title {json.dumps(title)}')
            run_fn(["osascript", "-e", script], capture_output=True,
                   timeout=5)
            return True
        if which_fn("notify-send"):
            run_fn(["notify-send", title, message], capture_output=True,
                   timeout=5)
            return True
    except Exception:
        return False
    return False


# ------------------------------------------------------------------- export

def render_html_report(services: list[Service],
                       generated_at: str | None = None) -> str:
    """Standalone newspaper-style HTML report; inline CSS, no assets."""
    generated_at = generated_at or datetime.now(timezone.utc).strftime(
        "%Y-%m-%d %H:%M UTC")
    zombies = sum(1 for s in services if s.zombie_suspect)
    rows = []
    for s in services:
        likely = s.custom_name or s.detail or s.guess or "-"
        uptime = format_uptime(s.uptime_seconds)
        if s.zombie_suspect:
            uptime += " ⚠"
        rows.append(
            f'<tr class="{"zombie" if s.zombie_suspect else ""}">'
            f"<td>{s.port}</td><td>{html.escape(s.process)}</td>"
            f"<td>{s.pid or '-'}</td><td>{html.escape(s.project or '-')}</td>"
            f"<td>{html.escape(uptime)}</td>"
            f"<td>{html.escape(format_memory(s.memory_mb))}</td>"
            f"<td>{html.escape(likely)}</td>"
            f"<td>{html.escape(s.source)}</td></tr>")
    body_rows = "\n".join(rows) or (
        '<tr><td colspan="8">Nothing listening. '
        "Your localhost is quiet.</td></tr>")
    zombie_note = (f"<p class='warn'>⚠ {zombies} service(s) running 24h+ "
                   "— possible zombies.</p>") if zombies else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Localhost Atlas — what's running on this machine</title>
<meta name="description" content="Every listening port, process, Docker container and Kubernetes port-forward on this machine, in one map.">
<style>
body {{ background:#f7f0dc; color:#111; font-family:Georgia,serif;
       margin:0; padding:2rem 1rem; }}
main {{ max-width:960px; margin:0 auto; background:#fffdf4;
       border:3px solid #111; padding:2rem; }}
h1 {{ font-size:2.6rem; margin:.2rem 0; text-transform:uppercase;
     letter-spacing:.02em; }}
.kicker {{ background:#111; color:#f7f0dc; padding:.4rem .8rem;
          letter-spacing:.3em; font-size:.8rem; text-transform:uppercase; }}
.rule {{ border-bottom:6px solid #b91c1c; margin:1rem 0; }}
table {{ width:100%; border-collapse:collapse; font-family:monospace;
        font-size:.9rem; }}
th {{ background:#111; color:#f7f0dc; text-align:left; padding:.5rem; }}
td {{ padding:.5rem; border-bottom:1px solid #d8cdb2; }}
tr.zombie td {{ background:#fde8e8; }}
.warn {{ color:#b91c1c; font-weight:bold; }}
footer {{ margin-top:1.5rem; font-style:italic; }}
</style>
</head>
<body>
<main>
<p class="kicker">The Daily Build · Localhost Atlas</p>
<h1>What's running on this machine</h1>
<p>Generated {html.escape(generated_at)} · {len(services)} service(s)
listening on localhost.</p>
<div class="rule"></div>
{zombie_note}
<table>
<thead><tr><th>Port</th><th>Process</th><th>PID</th><th>Project</th>
<th>Uptime</th><th>Memory</th><th>Likely</th><th>Source</th></tr></thead>
<tbody>
{body_rows}
</tbody>
</table>
<footer>— 30 —<br>Produced by <code>atlas export</code> from Localhost
Atlas, the zero-dependency localhost map.</footer>
</main>
</body>
</html>
"""


def export_report(services: list[Service], fmt: str = "html",
                  output: str | None = None) -> Path:
    """Write the report to `output` (default atlas-report.<fmt>)."""
    fmt = fmt.lower()
    if fmt not in ("html", "json"):
        raise ValueError(f"Unsupported export format: {fmt} (use html|json)")
    target = Path(output or f"atlas-report.{fmt}").expanduser()
    if fmt == "html":
        target.write_text(render_html_report(services), encoding="utf-8")
    else:
        target.write_text(json.dumps(
            {"generated_at": datetime.now(timezone.utc)
                             .isoformat(timespec="seconds"),
             "services": [s.to_dict() for s in services]}, indent=2),
            encoding="utf-8")
    return target


# ---------------------------------------------------------------------- ssh

_SSH_TARGET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]*$")

REMOTE_SCRIPT = (
    "if command -v ss >/dev/null 2>&1; then "
    "echo '===ATLAS:ss==='; ss -tlnp 2>/dev/null || ss -tln; "
    "elif command -v netstat >/dev/null 2>&1; then "
    "echo '===ATLAS:netstat==='; netstat -tlnp 2>/dev/null || netstat -an; "
    "elif command -v lsof >/dev/null 2>&1; then "
    "echo '===ATLAS:lsof==='; lsof -iTCP -sTCP:LISTEN -P -n; "
    "fi; "
    "if command -v docker >/dev/null 2>&1; then "
    "echo '===ATLAS:docker==='; "
    "docker ps --format '{{.Names}}\t{{.Ports}}\t{{.RunningFor}}' "
    "2>/dev/null; fi"
)


def build_ssh_command(target: str) -> list[str]:
    """ssh argv for read-only remote discovery; rejects unsafe targets."""
    if not _SSH_TARGET.match(target or ""):
        raise ValueError(
            f"Invalid SSH target {target!r}; expected user@host or a "
            "host alias from your SSH config.")
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
            target, REMOTE_SCRIPT]


_PARSERS = {"ss": parse_ss, "netstat": parse_netstat,
            "lsof": parse_lsof, "docker": parse_docker_ps}


def parse_remote_output(output: str) -> list[Service]:
    """Parse marker-delimited remote output (sniffs format if unmarked)."""
    sections: dict[str, list[str]] = {}
    current = None
    for line in (output or "").splitlines():
        marker = re.fullmatch(r"===ATLAS:(\w+)===", line.strip())
        if marker:
            current = marker.group(1)
            sections.setdefault(current, [])
        elif current:
            sections[current].append(line)
    services: list[Service] = []
    if sections:
        for kind, lines in sections.items():
            parser = _PARSERS.get(kind)
            if parser:
                services += parser("\n".join(lines))
    elif "LISTENING" in output or "LISTEN" in output and "users:(" in output:
        services = parse_ss(output) if "users:(" in output \
            else parse_netstat(output)
    elif output.strip().startswith("COMMAND"):
        services = parse_lsof(output)

    by_port: dict[int, Service] = {}
    for svc in services:
        existing = by_port.get(svc.port)
        if existing is None or (existing.process == "unknown"
                                and svc.process != "unknown"):
            by_port[svc.port] = svc
    return [by_port[p] for p in sorted(by_port)]


def discover_ssh(target: str, run_fn=subprocess.run) -> list[Service]:
    """Discover listening services on a remote host over SSH.

    Raises ValueError for a bad target, RuntimeError when ssh fails.
    Uptime/memory/project are local-only fields and stay unknown remotely.
    """
    command = build_ssh_command(target)
    try:
        result = run_fn(command, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"SSH to {target} failed: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()
        hint = detail[-1] if detail else f"exit code {result.returncode}"
        raise RuntimeError(f"SSH to {target} failed: {hint}")
    return parse_remote_output(result.stdout or "")
