"""Localhost Atlas v0.5.0: port solver, .env scan, diff and share.

Standard library only. Everything here is local and read-only: the port
solver only looks, the .env scanner never prints values (only variable
names and the ports inside them), diff reads recorded history, and share
writes one standalone HTML file — nothing is uploaded anywhere.
"""
from __future__ import annotations

import html
import os
import re
import socket
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from .core import Service, format_memory, format_uptime
from .insights import render_html_report

# ---------------------------------------------------------- port conflict

def valid_port(value) -> int:
    """argparse-friendly port validator (1-65535)."""
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"not a port number: {value!r}") from None
    if not 1 <= port <= 65535:
        raise ValueError(f"port out of range (1-65535): {port}")
    return port


def port_owner(services: list[Service], port: int) -> Service | None:
    """The service listening on `port`, preferring a known PID."""
    matches = [s for s in services if s.port == port]
    if not matches:
        return None
    return next((s for s in matches if s.pid), matches[0])


def socket_is_free(port: int) -> bool:
    """True if we can bind 127.0.0.1:port right now (best effort)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def suggest_free_ports(occupied, start: int, count: int = 5,
                       is_free_fn=socket_is_free) -> list[int]:
    """Next `count` free ports after `start`, skipping known listeners.

    A port counts as free only when discovery does not see it AND a real
    bind succeeds, so suggestions do not collide with listeners Atlas
    cannot see (other users, other network namespaces).
    """
    taken = set(occupied)
    suggestions: list[int] = []
    candidate = start + 1
    while len(suggestions) < count and candidate <= 65535:
        if candidate not in taken and is_free_fn(candidate):
            suggestions.append(candidate)
        candidate += 1
    return suggestions


def solve_port(services: list[Service], port: int, count: int = 5,
               is_free_fn=socket_is_free) -> dict:
    """Who owns `port`, and where could you move instead?"""
    owner = port_owner(services, port)
    occupied = {s.port for s in services}
    if owner is None and is_free_fn(port):
        return {"port": port, "free": True, "owner": None,
                "suggestions": []}
    return {
        "port": port,
        "free": False,
        "owner": owner.to_dict() if owner else None,
        "suggestions": suggest_free_ports(occupied, port, count,
                                          is_free_fn=is_free_fn),
    }


def render_solve(result: dict) -> str:
    port = result["port"]
    if result["free"]:
        return (f"✅ Port {port} is free — nothing is listening on it. "
                "Go ahead and use it.")
    owner = result["owner"]
    lines = [f"⚔️  Port {port} is taken."]
    if owner:
        label = owner.get("custom_name") or owner.get("detail") \
            or owner.get("guess") or owner["process"]
        lines.append(f"   Who:    {owner['process']} "
                     f"(PID {owner['pid'] or '-'}) — {label}")
        if owner.get("project"):
            lines.append(f"   Project: {owner['project']}")
        if owner.get("uptime_seconds") is not None:
            lines.append(f"   Uptime: {format_uptime(owner['uptime_seconds'])}"
                         f" · Memory: {format_memory(owner.get('memory_mb'))}")
        lines.append(f"   Source: {owner['source']}")
    else:
        lines.append("   Who:    a listener Atlas cannot identify "
                     "(another user, or outside its view).")
    if result["suggestions"]:
        lines.append("   Free instead: "
                     + ", ".join(str(p) for p in result["suggestions"]))
    lines.append(f"   Or stop it: `atlas kill {port}` "
                 "(asks first, refuses protected processes).")
    return "\n".join(lines)


# ---------------------------------------------------------------- .env scan

_ENV_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__",
                  ".tox", "dist", "build"}
_ENV_SKIP_SUFFIXES = (".example", ".sample", ".template", ".dist")
_PORT_VAR = re.compile(r"(^|_)PORT($|_)|^PORT$")
_URL_PORT = re.compile(r"://[^/@\s]+@?[^/:\s]*:(\d{1,5})(?:[/?#\s]|$)")
_ENV_VAR_REF = re.compile(
    r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)(?::?-([^}]*))?\}|"
    r"([A-Za-z_][A-Za-z0-9_]*))")
_MAX_ENV_VALUE_LEN = 4096


@dataclass
class EnvPort:
    file: str
    var: str
    port: int
    status: str = "not-running"   # listening | mismatch | not-running
    detail: str = ""

    def to_dict(self):
        return asdict(self)


def parse_env_text(text: str) -> list[tuple[str, str]]:
    """(name, value) pairs from .env content; comments/blank lines skipped."""
    pairs = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] in "\"'" and value[0] in value[1:]:
            # Quoted value: keep everything inside the quotes, so a
            # '#' there is data, not a comment.
            value = value[1:value.index(value[0], 1)]
        else:
            # Unquoted: an inline comment starts at whitespace + '#'
            # (PORT=3000 # dev). A '#' glued to the value stays.
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        if name:
            pairs.append((name, value))
    return pairs


def _interpolate_env_pairs(
    pairs: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Expand $VAR/${VAR}/${VAR:-default}/${VAR-default} from earlier pairs."""
    env: dict[str, str] = {}
    expanded: list[tuple[str, str]] = []
    for name, value in pairs:
        if "$" in value:
            parts: list[str] = []
            pos = total = 0
            for m in _ENV_VAR_REF.finditer(value):
                var, default = m.group(1) or m.group(3), m.group(2)
                if default is not None:
                    piece = env.get(var) or default
                else:
                    piece = env[var] if var in env else m.group(0)
                chunk = value[pos:m.start()]
                total += len(chunk) + len(piece)
                if total > _MAX_ENV_VALUE_LEN:
                    break
                parts.extend((chunk, piece))
                pos = m.end()
            else:
                tail = value[pos:]
                if total + len(tail) <= _MAX_ENV_VALUE_LEN:
                    value = "".join(parts) + tail
        env[name] = value
        expanded.append((name, value))
    return expanded


def extract_env_port(name: str, value: str) -> int | None:
    """Port declared by a variable, or None.

    PORT-like names (PORT, APP_PORT, PORT_...) with a numeric value, and
    any variable whose value is a URL with an explicit port
    (DATABASE_URL=postgres://localhost:5432/db). The value itself is
    never returned or printed — it may hold a password.
    """
    if _PORT_VAR.search(name.upper()):
        digits = value.strip()
        if digits.isdecimal():
            try:
                port = int(digits)
            except ValueError:
                return None
            if 1 <= port <= 65535:
                return port
        return None
    if "://" in value:
        try:
            port = urlparse(value).port
        except ValueError:
            port = None
        if port and 1 <= port <= 65535:
            return port
        m = _URL_PORT.search(value)
        if m and 1 <= int(m.group(1)) <= 65535:
            return int(m.group(1))
    return None


def find_env_files(path) -> list[Path]:
    """`.env` / `.env.*` files at `path` (a file, or a tree to walk)."""
    root = Path(path).expanduser()
    if root.is_file():
        return [root]
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _ENV_SKIP_DIRS]
        for filename in sorted(filenames):
            if filename == ".env" or filename.startswith(".env."):
                if filename.endswith(_ENV_SKIP_SUFFIXES):
                    continue
                found.append(Path(dirpath) / filename)
    return sorted(found)


def scan_env(path, services: list[Service]) -> list[EnvPort]:
    """Declared ports from .env files vs what is actually listening."""
    listening = {s.port: s for s in services}
    by_project: dict[str, list[Service]] = {}
    for svc in services:
        if svc.project:
            by_project.setdefault(svc.project, []).append(svc)

    results: list[EnvPort] = []
    declared: dict[int, list[EnvPort]] = {}
    for env_file in find_env_files(path):
        try:
            text = env_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name, value in _interpolate_env_pairs(parse_env_text(text)):
            if _ENV_VAR_REF.search(value):
                continue
            port = extract_env_port(name, value)
            if port is None:
                continue
            entry = EnvPort(file=str(env_file), var=name, port=port)
            owner = listening.get(port)
            if owner is not None:
                entry.status = "listening"
                entry.detail = (f"{owner.process} "
                                f"(PID {owner.pid or '-'}) is on it")
            else:
                # The project is up, just not where its .env says.
                siblings = [s for s in by_project.get(env_file.parent.name,
                                                      [])
                            if s.port != port]
                if siblings:
                    entry.status = "mismatch"
                    entry.detail = (
                        f"nothing on {port}, but project "
                        f"{env_file.parent.name} is listening on "
                        + ", ".join(str(s.port) for s in siblings))
                else:
                    entry.detail = f"nothing listening on {port}"
            results.append(entry)
            declared.setdefault(port, []).append(entry)

    for port, entries in declared.items():
        files = {e.file for e in entries}
        if len(files) > 1 and port not in listening:
            for entry in entries:
                if entry.status == "not-running":
                    entry.status = "mismatch"
                    entry.detail += (f"; also declared in "
                                     f"{len(files) - 1} other .env file(s) "
                                     "— they will fight over it")
    return results


def render_env_scan(entries: list[EnvPort], path) -> str:
    if not entries:
        return (f"🔎 No PORT-like variables found in .env files under "
                f"{path}. Nothing to compare.")
    icons = {"listening": "✅", "mismatch": "⚠️", "not-running": "💤"}
    lines = [f"🔎 .env ports vs reality ({path})", ""]
    for entry in entries:
        lines.append(f"{icons.get(entry.status, '?')} {entry.var}="
                     f"{entry.port}  [{entry.status}]  {entry.detail}")
        lines.append(f"   {entry.file}")
    bad = sum(1 for e in entries if e.status != "listening")
    lines.append("")
    lines.append(f"{len(entries)} declared port(s), "
                 f"{len(entries) - bad} listening, {bad} need attention.")
    return "\n".join(lines)


# -------------------------------------------------------------- snapshot diff

_SINCE_RELATIVE = re.compile(r"^(\d+)(m|h|d|w)$")


def parse_since(spec: str, now: float | None = None) -> float:
    """Epoch for 'yesterday', '24h', '3d', '2026-12-30' or an ISO datetime."""
    now = time.time() if now is None else now
    text = (spec or "").strip().lower()
    if text in ("yesterday", "1d"):
        return now - 86400
    if text in ("today",):
        start = datetime.fromtimestamp(now).replace(
            hour=0, minute=0, second=0, microsecond=0)
        return start.timestamp()
    if text in ("last-week", "last week"):
        return now - 7 * 86400
    m = _SINCE_RELATIVE.match(text)
    if m:
        factor = {"m": 60, "h": 3600, "d": 86400, "w": 604800}
        return now - int(m.group(1)) * factor[m.group(2)]
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M",
                "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(spec)
    except (ValueError, TypeError):
        raise ValueError(
            f"Cannot parse --since {spec!r}; use yesterday, 24h, 3d, "
            "or a date like 2026-12-30.") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def pick_baseline(snapshots: list[dict], cutoff: float) -> dict | None:
    """Snapshot in effect at `cutoff`: last one at/before it.

    If history starts after the cutoff, the earliest snapshot is the
    closest honest baseline (callers should say so).
    """
    if not snapshots:
        return None
    before = [s for s in snapshots
              if isinstance(s.get("ts"), (int, float)) and s["ts"] <= cutoff]
    if before:
        return max(before, key=lambda s: s["ts"])
    return min(snapshots, key=lambda s: s.get("ts") or 0)


def _snapshot_services(snapshot: dict) -> dict[int, dict]:
    services = {}
    for svc in snapshot.get("services") or []:
        if isinstance(svc, dict) and isinstance(svc.get("port"), int):
            services[svc["port"]] = svc
    for port in snapshot.get("ports") or []:
        if isinstance(port, int):
            services.setdefault(port, {"port": port, "process": "unknown"})
    return services


def diff_services(old: dict[int, dict], new: dict[int, dict]) -> dict:
    """Added / stopped / changed (same port, different owner) services."""
    added = [new[p] for p in sorted(new) if p not in old]
    stopped = [old[p] for p in sorted(old) if p not in new]
    changed = []
    for port in sorted(old.keys() & new.keys()):
        before, after = old[port], new[port]
        if (before.get("process") != after.get("process")
                or before.get("pid") != after.get("pid")):
            changed.append({"port": port, "before": before, "after": after})
    unchanged = [p for p in sorted(old.keys() & new.keys())
                 if p not in {c["port"] for c in changed}]
    return {"added": added, "stopped": stopped, "changed": changed,
            "unchanged_ports": unchanged}


def diff_since(snapshots: list[dict], current: list[Service],
               spec: str = "yesterday", now: float | None = None) -> dict:
    """Diff recorded history at `--since` against the current map."""
    cutoff = parse_since(spec, now=now)
    baseline = pick_baseline(snapshots, cutoff)
    if baseline is None:
        return {"since": spec, "baseline_time": None,
                "baseline_exact": False, "added": [], "stopped": [],
                "changed": [], "unchanged_ports": [],
                "note": "No history yet — run `atlas` a few times first."}
    current_map = {s.port: {"port": s.port, "process": s.process,
                            "pid": s.pid, "source": s.source,
                            "custom_name": s.custom_name}
                   for s in current}
    result = diff_services(_snapshot_services(baseline), current_map)
    result.update({
        "since": spec,
        "baseline_time": baseline.get("time", ""),
        "baseline_exact": bool(
            isinstance(baseline.get("ts"), (int, float))
            and baseline["ts"] <= cutoff),
    })
    if not result["baseline_exact"]:
        result["note"] = ("History starts after that point, so this "
                          "compares against the earliest snapshot.")
    return result


def render_diff(result: dict) -> str:
    lines = [f"🕰️  Localhost Atlas diff — since {result['since']}"]
    if result.get("baseline_time"):
        lines.append(f"Baseline snapshot: "
                     f"{result['baseline_time'].replace('T', ' ')[:19]}")
    if result.get("note"):
        lines.append(result["note"])
    if not (result["added"] or result["stopped"] or result["changed"]):
        if result.get("baseline_time"):
            lines.append("")
            lines.append("No change — the same services are listening. ✅")
        return "\n".join(lines)
    lines.append("")
    for svc in result["added"]:
        lines.append(f"▶ NEW      port {svc['port']:<6} {svc['process']} "
                     f"(PID {svc.get('pid') or '-'})")
    for svc in result["stopped"]:
        lines.append(f"■ STOPPED  port {svc['port']:<6} {svc['process']} "
                     f"(was PID {svc.get('pid') or '-'})")
    for change in result["changed"]:
        before, after = change["before"], change["after"]
        lines.append(f"↻ CHANGED  port {change['port']:<6} "
                     f"{before['process']} (PID {before.get('pid') or '-'})"
                     f" → {after['process']} (PID {after.get('pid') or '-'})")
    lines.append("")
    lines.append(f"{len(result['added'])} new, {len(result['stopped'])} "
                 f"stopped, {len(result['changed'])} changed, "
                 f"{len(result['unchanged_ports'])} unchanged.")
    return "\n".join(lines)


# -------------------------------------------------------------------- share

def share_summary(services: list[Service],
                  generated_at: str | None = None) -> str:
    """Copy-ready plain-text summary for chat, issues and standups."""
    generated_at = generated_at or datetime.now(timezone.utc).strftime(
        "%Y-%m-%d %H:%M UTC")
    zombies = [s for s in services if s.zombie_suspect]
    lines = [f"🗺️ Localhost Atlas — {len(services)} service(s) listening "
             f"({generated_at})"]
    for svc in services:
        label = svc.custom_name or svc.detail or svc.guess or svc.process
        lines.append(f"• {svc.port} {svc.process} — {label} "
                     f"(up {format_uptime(svc.uptime_seconds)}, "
                     f"{format_memory(svc.memory_mb)})")
    if zombies:
        lines.append(f"⚠ {len(zombies)} running 24h+ (possible zombies): "
                     + ", ".join(str(s.port) for s in zombies))
    lines.append("Mapped with Localhost Atlas: "
                 "https://github.com/Jani-shiv/localhost-atlas")
    return "\n".join(lines)


def render_share_html(services: list[Service],
                      generated_at: str | None = None) -> str:
    """Standalone shareable report: the newspaper page plus a summary
    block a teammate can copy straight into chat. One file, no assets,
    nothing uploaded — sharing it is the user's call."""
    page = render_html_report(services, generated_at=generated_at)
    summary = html.escape(share_summary(services, generated_at))
    block = (
        "<section><h2>Copy-ready summary</h2>"
        "<p>Select, copy, paste it into chat or an issue:</p>"
        f"<pre style='white-space:pre-wrap;background:#111;color:#f7f0dc;"
        f"padding:1rem;font-size:.85rem'>{summary}</pre></section>\n")
    return page.replace("<footer>", block + "<footer>", 1)


def write_share(services: list[Service], output: str | None = None,
                generated_at: str | None = None) -> Path:
    target = Path(output or "atlas-share.html").expanduser()
    target.write_text(render_share_html(services, generated_at),
                      encoding="utf-8")
    return target
