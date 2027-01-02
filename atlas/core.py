"""Localhost Atlas core: discover what is running on your machine."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

KNOWN_PORTS = {
    3000: "web dev server", 3001: "web dev server", 4200: "Angular",
    5173: "Vite", 8000: "web server", 8080: "web server", 8888: "Jupyter",
    5432: "PostgreSQL", 3306: "MySQL", 27017: "MongoDB", 6379: "Redis",
    9200: "Elasticsearch", 5601: "Kibana", 9090: "Prometheus",
    3002: "Grafana?", 11434: "Ollama", 22: "SSH", 2375: "Docker API",
    6443: "Kubernetes API", 10250: "kubelet",
}


PROTECTED = {"systemd", "init", "sshd", "dockerd", "containerd", "kubelet"}
ZOMBIE_UPTIME_SECONDS = 24 * 60 * 60
PROJECT_MARKERS = (".git", "package.json", "pyproject.toml", "go.mod",
                   "Cargo.toml", "docker-compose.yml", "docker-compose.yaml")


@dataclass
class Service:
    port: int
    process: str = "unknown"
    pid: int | None = None
    guess: str = ""
    source: str = "port"
    uptime_seconds: float | None = None
    memory_mb: float | None = None
    zombie_suspect: bool = False
    project: str = ""
    detail: str = ""
    custom_name: str = ""
    keep: bool = False

    def to_dict(self):
        return asdict(self)


def guess_service(port: int, process: str) -> str:
    p = process.lower()
    for name in ("postgres", "mysql", "mongod", "redis", "elasticsearch",
                 "kibana", "grafana", "prometheus", "ollama", "nginx",
                 "docker", "kube", "node", "python", "java", "go"):
        if name in p:
            return name
    return KNOWN_PORTS.get(port, "")


def parse_ss(output: str) -> list[Service]:
    """Parse `ss -tlnp` output."""
    services = []
    for line in output.splitlines():
        m = re.search(r":(\d+)\s", line)
        if not m or "LISTEN" not in line:
            continue
        port = int(m.group(1))
        u = re.search(r'users:\(\("([^"]+)",pid=(\d+)', line)
        proc = u.group(1) if u else "unknown"
        pid = int(u.group(2)) if u else None
        services.append(Service(port, proc, pid, guess_service(port, proc)))
    return services


def parse_lsof(output: str) -> list[Service]:
    """Parse `lsof -iTCP -sTCP:LISTEN -P -n` output."""
    services = []
    for line in output.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 9:
            continue
        m = re.search(r":(\d+)$", parts[8])
        if not m:
            continue
        port = int(m.group(1))
        services.append(Service(port, parts[0], int(parts[1]),
                                guess_service(port, parts[0])))
    return services


def parse_netstat(output: str) -> list[Service]:
    """Parse Windows `netstat -ano` and Linux `netstat -tlnp` output."""
    services = []
    for line in output.splitlines():
        m = re.search(r"TCP\s+\S+:(\d+)\s+\S+\s+LISTENING\s+(\d+)", line)
        if m:
            port, pid = int(m.group(1)), int(m.group(2))
            services.append(Service(port, "unknown", pid,
                                    guess_service(port, "")))
            continue
        # Linux: tcp 0 0 0.0.0.0:3000 0.0.0.0:* LISTEN 1234/node
        m = re.search(r"^tcp6?\s+\d+\s+\d+\s+\S+:(\d+)\s+\S+\s+LISTEN"
                      r"(?:\s+(\d+)/(\S+))?", line)
        if m:
            port = int(m.group(1))
            pid = int(m.group(2)) if m.group(2) else None
            proc = m.group(3) or "unknown"
            services.append(Service(port, proc, pid,
                                    guess_service(port, proc)))
    return services


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=10).stdout
    except Exception:
        return ""


def discover_ports() -> list[Service]:
    if os.name == "nt":
        return parse_netstat(_run(["netstat", "-ano"]))
    out = _run(["ss", "-tlnp"])
    if out:
        return parse_ss(out)
    return parse_lsof(_run(["lsof", "-iTCP", "-sTCP:LISTEN", "-P", "-n"]))


def parse_docker_running_for(text: str) -> float | None:
    """Parse Docker's RunningFor ('3 days ago', 'About an hour ago')."""
    text = (text or "").strip().lower()
    if not text:
        return None
    if "less than a second" in text or text.startswith("just now"):
        return 0.0
    m = re.search(r"(\d+)\s*(second|minute|hour|day|week|month|year)", text)
    if m:
        factor = {"second": 1, "minute": 60, "hour": 3600, "day": 86400,
                  "week": 604800, "month": 2592000, "year": 31536000}
        return float(int(m.group(1)) * factor[m.group(2)])
    if "an hour" in text:
        return 3600.0
    if "a minute" in text:
        return 60.0
    return None


def parse_docker_ps(output: str) -> list[Service]:
    """Parse `docker ps --format '{{.Names}}\\t{{.Ports}}\\t{{.RunningFor}}'`."""
    services = []
    for line in output.splitlines():
        if "\t" not in line:
            continue
        parts = line.split("\t")
        name, ports = parts[0], parts[1]
        uptime = parse_docker_running_for(parts[2]) if len(parts) > 2 else None
        for m in re.finditer(r":(\d+)->", ports):
            port = int(m.group(1))
            svc = Service(port, name, None, guess_service(port, name), "docker")
            svc.uptime_seconds = uptime
            svc.zombie_suspect = bool(uptime is not None
                                      and uptime >= ZOMBIE_UPTIME_SECONDS)
            services.append(svc)
    return services


def discover_docker() -> list[Service]:
    out = _run(["docker", "ps", "--format",
                "{{.Names}}\t{{.Ports}}\t{{.RunningFor}}"])
    return parse_docker_ps(out)


def discover_all() -> list[Service]:
    """Every listener found, duplicates included (doctor needs these)."""
    services = discover_ports() + discover_docker()
    enrich(services)
    return apply_config(services, load_config())


def discover() -> list[Service]:
    by_port: dict[int, Service] = {}
    for svc in discover_all():
        existing = by_port.get(svc.port)
        if existing is None or (existing.process == "unknown"
                                and svc.process != "unknown"):
            by_port[svc.port] = svc
    return [by_port[p] for p in sorted(by_port)]


def sort_services(services: list[Service], by: str = "port") -> list[Service]:
    """Sort ports ascending or known uptime/memory descending, unknown last."""
    if by == "port":
        return sorted(services, key=lambda s: s.port)
    field = {"uptime": "uptime_seconds", "memory": "memory_mb"}[by]

    def key(s: Service) -> tuple[bool, float, int]:
        value = getattr(s, field)
        return value is None, -(value if value is not None else 0), s.port

    return sorted(services, key=key)


# ------------------------------------------------------------------- config

def config_path(env=None) -> Path:
    """ATLAS_CONFIG override, else ~/.config/localhost-atlas/config.json."""
    env = os.environ if env is None else env
    override = env.get("ATLAS_CONFIG")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "localhost-atlas" / "config.json"


@dataclass(frozen=True)
class PortConfig:
    name: str = ""
    keep: bool = False


def parse_config(data) -> dict[int, str | PortConfig]:
    """Accept port names as strings or objects with name and/or keep.

    The "ports", "names" and flat formats are all supported. Malformed
    entries are skipped and only the JSON boolean true enables keep.
    """
    names: dict[int, str | PortConfig] = {}
    if not isinstance(data, dict):
        return names
    mapping = data
    for key in ("ports", "names"):
        if isinstance(data.get(key), dict):
            mapping = data[key]
            break
    for raw_port, raw_name in mapping.items():
        try:
            port = int(raw_port)
        except (TypeError, ValueError):
            continue
        if not 0 < port < 65536:
            continue
        if isinstance(raw_name, str) and raw_name.strip():
            names[port] = raw_name.strip()
        elif isinstance(raw_name, dict):
            name = raw_name.get("name")
            name = name.strip() if isinstance(name, str) else ""
            keep = raw_name.get("keep") is True
            if name or keep:
                names[port] = PortConfig(name, keep)
    return names


def load_config(path=None, env=None) -> dict[int, str | PortConfig]:
    """Port -> name or settings from config; {} if missing/invalid."""
    try:
        text = Path(path or config_path(env)).expanduser().read_text(encoding="utf-8")
        return parse_config(json.loads(text))
    except Exception:
        return {}


def apply_config(services: list[Service],
                 names: dict[int, str | PortConfig]) -> list[Service]:
    for svc in services:
        settings = names.get(svc.port)
        if isinstance(settings, PortConfig):
            svc.custom_name = settings.name
            svc.keep = settings.keep
            if svc.keep:
                svc.zombie_suspect = False
        elif isinstance(settings, str):
            svc.custom_name = settings
    return services


# ---------------------------------------------------------------- enrichment

def format_uptime(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h {(seconds % 3600) // 60}m"
    return f"{seconds // 86400}d {(seconds % 86400) // 3600}h"


def format_memory(memory_mb: float | None) -> str:
    if memory_mb is None:
        return "-"
    if memory_mb < 1:
        return f"{memory_mb * 1024:.0f} KB"
    if memory_mb < 1024:
        return f"{memory_mb:.0f} MB"
    return f"{memory_mb / 1024:.1f} GB"


def parse_etime(etime: str) -> float | None:
    """Parse `ps` etime format [[dd-]hh:]mm:ss into seconds."""
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)", etime.strip())
    if not m:
        return None
    days, hours, minutes, secs = (int(g or 0) for g in m.groups())
    return float(days * 86400 + hours * 3600 + minutes * 60 + secs)


def parse_ps_stats(output: str) -> tuple[float | None, float | None]:
    """Parse `ps -o etime=,rss=` output -> (uptime_seconds, memory_mb)."""
    parts = output.split()
    if len(parts) < 2:
        return None, None
    uptime = parse_etime(parts[0])
    try:
        memory_mb = int(parts[1]) / 1024
    except ValueError:
        memory_mb = None
    return uptime, memory_mb


def _linux_stats(pid: int, proc_root: str = "/proc"):
    """(uptime_seconds, memory_mb) from /proc, or (None, None)."""
    uptime = memory_mb = None
    try:
        stat = Path(proc_root, str(pid), "stat").read_text(encoding="utf-8")
        # comm may contain spaces/parens; fields after the last ')' start at field 3
        fields = stat[stat.rindex(")") + 2:].split()
        start_ticks = int(fields[19])  # field 22 overall
        boot_uptime = float(Path(proc_root, "uptime").read_text(encoding="utf-8").split()[0])
        clk_tck = os.sysconf("SC_CLK_TCK")
        uptime = max(0.0, boot_uptime - start_ticks / clk_tck)
    except Exception:
        pass
    try:
        for line in Path(proc_root, str(pid), "status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                memory_mb = int(line.split()[1]) / 1024
                break
    except Exception:
        pass
    return uptime, memory_mb


def parse_windows_creation(value, now: float | None = None) -> float | None:
    """Uptime seconds from a CIM CreationDate.

    PowerShell 7 emits ISO-8601 strings; Windows PowerShell 5.1 emits
    the legacy /Date(<epoch-ms>)/ form via ConvertTo-Json.
    """
    if value is None:
        return None
    now = time.time() if now is None else now
    text = str(value).strip()
    m = re.search(r"/Date\((-?\d+)", text)
    if m:
        return max(0.0, now - int(m.group(1)) / 1000)
    try:
        created = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return max(0.0, now - created.timestamp())


def split_windows_cmdline(command_line: str) -> list[str]:
    """Split a Windows command line, honouring double quotes."""
    if not command_line:
        return []
    try:
        parts = shlex.split(command_line, posix=False)
    except ValueError:
        parts = command_line.split()
    return [p.strip('"') for p in parts if p.strip('"')]


def parse_powershell_processes(output: str,
                               now: float | None = None) -> dict[int, dict]:
    """Parse ConvertTo-Json of Win32_Process rows into a pid -> info map."""
    try:
        data = json.loads(output) if output.strip() else []
    except (ValueError, AttributeError):
        return {}
    if isinstance(data, dict):  # single process: object, not a list
        data = [data]
    if not isinstance(data, list):
        return {}
    processes: dict[int, dict] = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        try:
            pid = int(row.get("ProcessId"))
        except (TypeError, ValueError):
            continue
        working_set = row.get("WorkingSetSize")
        processes[pid] = {
            "name": str(row.get("Name") or "unknown"),
            "cmdline": split_windows_cmdline(str(row.get("CommandLine") or "")),
            "uptime_seconds": parse_windows_creation(
                row.get("CreationDate"), now=now),
            "memory_mb": (working_set / (1024 * 1024)
                          if isinstance(working_set, (int, float)) else None),
            "executable": str(row.get("ExecutablePath") or ""),
        }
    return processes


_WINDOWS_PS = ("Get-CimInstance Win32_Process | Select-Object ProcessId,"
               "Name,CommandLine,CreationDate,WorkingSetSize,ExecutablePath "
               "| ConvertTo-Json -Compress")
_windows_cache: dict = {"at": 0.0, "map": {}}


def windows_process_map(run_fn=_run) -> dict[int, dict]:
    """All Windows processes via one PowerShell CIM query (cached 5s)."""
    if time.time() - _windows_cache["at"] < 5 and _windows_cache["map"]:
        return _windows_cache["map"]
    result = {}
    for shell in ("powershell", "pwsh"):
        result = parse_powershell_processes(
            run_fn([shell, "-NoProfile", "-Command", _WINDOWS_PS]))
        if result:
            break
    _windows_cache.update(at=time.time(), map=result)
    return result


def windows_process_info(pid: int) -> dict:
    try:
        return windows_process_map().get(pid, {})
    except Exception:
        return {}


def process_stats(pid: int) -> tuple[float | None, float | None]:
    if sys.platform.startswith("linux"):
        uptime, memory_mb = _linux_stats(pid)
        if uptime is not None or memory_mb is not None:
            return uptime, memory_mb
    if os.name == "nt":
        info = windows_process_info(pid)
        return info.get("uptime_seconds"), info.get("memory_mb")
    return parse_ps_stats(_run(["ps", "-o", "etime=,rss=", "-p", str(pid)]))


def parse_lsof_cwd(output: str) -> str | None:
    """Parse `lsof -a -p <pid> -d cwd -Fn` output (name lines start with 'n')."""
    for line in output.splitlines():
        if line.startswith("n/"):
            return line[1:]
    return None


def process_cwd(pid: int) -> str | None:
    if sys.platform.startswith("linux"):
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return None
    if sys.platform == "darwin":
        return parse_lsof_cwd(_run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"]))
    return None  # Windows: no cheap stdlib route; project stays unknown


def find_project_root(cwd: str | None) -> Path | None:
    if not cwd:
        return None
    current = Path(cwd)
    for directory in (current, *current.parents):
        if any((directory / marker).exists() for marker in PROJECT_MARKERS):
            return directory
    return None


def project_for_cwd(cwd: str | None) -> str:
    root = find_project_root(cwd)
    return root.name if root else ""


def process_cmdline(pid: int) -> list[str]:
    """Full command line of a process as argv list ([] if unknown)."""
    if sys.platform.startswith("linux"):
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            parts = [p.decode(errors="replace") for p in raw.split(b"\0") if p]
            if parts:
                return parts
        except OSError:
            pass
    if os.name == "nt":
        return windows_process_info(pid).get("cmdline", [])
    out = _run(["ps", "-o", "args=", "-p", str(pid)]).strip()
    try:
        return shlex.split(out) if out else []
    except ValueError:
        return out.split()


_K8S_KINDS = {"svc": "svc", "service": "svc", "services": "svc",
              "deploy": "deploy", "deployment": "deploy", "deployments": "deploy",
              "pod": "pod", "pods": "pod", "po": "pod"}


def parse_kubectl_port_forward(cmdline) -> dict | None:
    """Detect kubectl/kubefwd port-forward; return target/namespace/ports."""
    if isinstance(cmdline, str):
        try:
            argv = shlex.split(cmdline)
        except ValueError:
            argv = cmdline.split()
    else:
        argv = list(cmdline or [])
    if not argv:
        return None
    tool = Path(argv[0]).name.lower()
    if tool not in ("kubectl", "kubefwd"):
        return None
    args = argv[1:]
    if tool == "kubectl" and "port-forward" not in args:
        return None

    namespace = ""
    target = ""
    local_port = remote_port = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-n", "--namespace") and i + 1 < len(args):
            namespace = args[i + 1]
            i += 2
            continue
        if arg.startswith("--namespace="):
            namespace = arg.split("=", 1)[1]
        elif "/" in arg and not target:
            kind, _, name = arg.partition("/")
            if kind.lower() in _K8S_KINDS and name:
                target = f"{_K8S_KINDS[kind.lower()]}/{name}"
        elif re.fullmatch(r"\d+(:\d+)?", arg) and local_port is None:
            local, _, remote = arg.partition(":")
            local_port = int(local)
            remote_port = int(remote) if remote else local_port
        i += 1
    if tool == "kubefwd" and not target:
        target = "services"
    if not target and local_port is None:
        return None
    return {"tool": tool, "target": target, "namespace": namespace,
            "local_port": local_port, "remote_port": remote_port}


def k8s_detail(info: dict) -> str:
    text = f"k8s {info['target']}" if info["target"] else "k8s port-forward"
    if info["namespace"]:
        text += f" (ns: {info['namespace']})"
    if info["remote_port"] is not None:
        text += f" → {info['remote_port']}"
    return text


def enrich(services: list[Service], stats_fn=process_stats,
           cwd_fn=process_cwd, cmdline_fn=process_cmdline) -> list[Service]:
    """Fill uptime/memory/project/k8s fields for services with a PID."""
    cache: dict[int, tuple] = {}
    for svc in services:
        if not svc.pid:
            continue
        if svc.pid not in cache:
            cache[svc.pid] = (stats_fn(svc.pid), cwd_fn(svc.pid),
                              cmdline_fn(svc.pid))
        (uptime, memory_mb), cwd, cmdline = cache[svc.pid]
        if svc.process == "unknown" and os.name == "nt":
            name = windows_process_info(svc.pid).get("name")
            if name:
                svc.process = name
                svc.guess = guess_service(svc.port, name)
        svc.uptime_seconds = uptime
        svc.memory_mb = memory_mb
        svc.zombie_suspect = bool(uptime is not None
                                  and uptime >= ZOMBIE_UPTIME_SECONDS)
        svc.project = project_for_cwd(cwd)
        info = parse_kubectl_port_forward(cmdline)
        if info:
            svc.source = "k8s"
            svc.detail = k8s_detail(info)
            svc.guess = svc.detail
    return services


def _truncate(text: str, width: int) -> str:
    return text if len(text) <= width else text[:width - 1] + "…"


def render_table(services: list[Service], *, color: bool = False) -> str:
    if not services:
        return "Nothing listening. Your localhost is quiet. 🌙"
    rows = [("PORT", "PROCESS", "PID", "PROJECT", "UPTIME", "MEM",
             "LIKELY", "SOURCE")]
    for s in services:
        uptime = format_uptime(s.uptime_seconds)
        if s.zombie_suspect:
            uptime += " ⚠"
        rows.append((str(s.port), _truncate(s.process, 20),
                     str(s.pid or "-"), _truncate(s.project or "-", 20),
                     uptime, format_memory(s.memory_mb),
                     _truncate(s.custom_name or s.detail or s.guess or "-",
                               38), s.source))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    lines = []
    for i, row in enumerate(rows):
        line = "  ".join(c.ljust(widths[j]) for j, c in enumerate(row))
        if color and i == 0:
            line = f"\033[1;36m{line}\033[0m"
        lines.append(line)
        if i == 0:
            lines.append("  ".join("-" * w for w in widths))
    zombies = sum(1 for s in services if s.zombie_suspect)
    lines.append(f"\n{len(services)} service(s) listening on localhost.")
    if zombies:
        lines.append(f"⚠ {zombies} running 24h+ — possible zombie(s), "
                     "check before they surprise you.")
    return "\n".join(lines)


# ------------------------------------------------------------------- doctor

HIGH_MEMORY_MB = 1024.0


@dataclass
class Issue:
    kind: str
    port: int
    process: str
    message: str
    fix: str
    pid: int | None = None
    severity: str = "warning"

    def to_dict(self):
        return asdict(self)


def diagnose(services: list[Service],
             memory_threshold_mb: float = HIGH_MEMORY_MB) -> list[Issue]:
    """Health-check a service list (pass discover_all() to see duplicates)."""
    issues: list[Issue] = []

    by_port: dict[int, list[Service]] = {}
    for svc in services:
        by_port.setdefault(svc.port, []).append(svc)
    for port in sorted(by_port):
        owners = {(s.pid, s.process) for s in by_port[port]}
        # A Docker-published port and its host proxy are one owner, not two.
        non_docker = {(s.pid, s.process) for s in by_port[port]
                      if s.source != "docker"}
        if len(non_docker) > 1 or (len(owners) > 1 and not non_docker):
            who = ", ".join(sorted(f"{p} (PID {pid or '-'})"
                                   for pid, p in owners))
            issues.append(Issue(
                "port-conflict", port,
                ", ".join(sorted({p for _, p in owners})),
                f"Port {port} has multiple listeners: {who}. "
                "One of them is probably not the one answering.",
                f"Keep the one you need; stop the rest, e.g. "
                f"`atlas kill {port}` (check the PID it shows first).",
                severity="error"))

    for svc in services:
        label = svc.custom_name or svc.process
        uptime = svc.uptime_seconds
        if not svc.keep and svc.source == "docker" and uptime is not None \
                and uptime >= ZOMBIE_UPTIME_SECONDS:
            issues.append(Issue(
                "forgotten-container", svc.port, svc.process,
                f"Docker container {svc.process} on port {svc.port} has "
                f"been up {format_uptime(uptime)} — forgotten?",
                f"`docker stop {svc.process}` if you no longer need it.",
                pid=svc.pid))
        elif not svc.keep and (svc.zombie_suspect or (uptime is not None
                                and uptime >= ZOMBIE_UPTIME_SECONDS)):
            issues.append(Issue(
                "zombie", svc.port, svc.process,
                f"{label} on port {svc.port} has been running "
                f"{format_uptime(uptime)} (24h+) — possible zombie.",
                f"`atlas kill {svc.port}` if it should not still be up, "
                f"or `atlas restart {svc.port}` to refresh it.",
                pid=svc.pid))
        if svc.memory_mb is not None \
                and svc.memory_mb >= memory_threshold_mb:
            issues.append(Issue(
                "high-memory", svc.port, svc.process,
                f"{label} on port {svc.port} is holding "
                f"{format_memory(svc.memory_mb)} of memory.",
                f"`atlas restart {svc.port}` to reclaim it, or "
                f"`atlas kill {svc.port}` if it is not needed.",
                pid=svc.pid))
    return issues


def render_doctor(issues: list[Issue], service_count: int) -> str:
    if not issues:
        return (f"🩺 Localhost Atlas doctor\n\n"
                f"Checked {service_count} service(s). "
                "All clear — nothing forgotten, conflicting or bloated. ✅")
    lines = ["🩺 Localhost Atlas doctor", "",
             f"Checked {service_count} service(s), "
             f"found {len(issues)} issue(s):", ""]
    icons = {"zombie": "🧟", "port-conflict": "⚔️",
             "high-memory": "🐘", "forgotten-container": "🐳"}
    for issue in issues:
        lines.append(f"{icons.get(issue.kind, '⚠')} [{issue.kind}] "
                     f"{issue.message}")
        lines.append(f"   Fix: {issue.fix}")
    return "\n".join(lines)
