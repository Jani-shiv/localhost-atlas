"""Tests for v0.3.0: watch, doctor, config names, Windows CIM parsing."""
import json

import atlas.cli as cli
from atlas.core import (Service, apply_config, config_path, diagnose,
                        load_config, parse_config, parse_docker_ps,
                        parse_docker_running_for, parse_powershell_processes,
                        parse_windows_creation, render_doctor, render_table,
                        split_windows_cmdline)


# --- config ------------------------------------------------------------------

def test_parse_config_formats():
    assert parse_config({"ports": {"3000": "my frontend"}}) == {3000: "my frontend"}
    assert parse_config({"names": {"5432": "work db"}}) == {5432: "work db"}
    assert parse_config({"8080": "api"}) == {8080: "api"}
    assert parse_config({3000: "int key"}) == {3000: "int key"}


def test_parse_config_skips_garbage():
    assert parse_config(None) == {}
    assert parse_config("nope") == {}
    assert parse_config({"ports": {"abc": "x", "99999": "x",
                                   "3000": "", "3001": 42}}) == {}
    assert parse_config({"ports": {"3000": "  padded  "}}) == {3000: "padded"}


def test_config_path_env_override(tmp_path):
    assert config_path({"ATLAS_CONFIG": str(tmp_path / "c.json")}) == \
        tmp_path / "c.json"
    default = config_path({})
    assert default.name == "config.json"
    assert default.parent.name == "localhost-atlas"


def test_load_config_missing_and_invalid(tmp_path):
    assert load_config(tmp_path / "missing.json") == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert load_config(bad) == {}
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"ports": {"3000": "my frontend"}}))
    assert load_config(good) == {3000: "my frontend"}
    assert load_config(env={"ATLAS_CONFIG": str(good)}) == {3000: "my frontend"}


def test_custom_name_in_table_and_json():
    svc = Service(3000, "node", 42, "web dev server")
    apply_config([svc], {3000: "my frontend"})
    assert svc.custom_name == "my frontend"
    assert "my frontend" in render_table([svc])
    assert svc.to_dict()["custom_name"] == "my frontend"
    json.dumps(svc.to_dict())


# --- docker uptime -----------------------------------------------------------

def test_parse_docker_running_for():
    assert parse_docker_running_for("3 days ago") == 3 * 86400
    assert parse_docker_running_for("About an hour ago") == 3600
    assert parse_docker_running_for("25 minutes ago") == 1500
    assert parse_docker_running_for("2 weeks ago") == 2 * 604800
    assert parse_docker_running_for("") is None
    assert parse_docker_running_for("whenever") is None


def test_parse_docker_ps_with_uptime():
    out = "old-redis\t0.0.0.0:6379->6379/tcp\t3 days ago\n" \
          "fresh-api\t0.0.0.0:8000->8000/tcp\t5 minutes ago\n"
    services = parse_docker_ps(out)
    assert [s.port for s in services] == [6379, 8000]
    assert services[0].uptime_seconds == 3 * 86400
    assert services[0].zombie_suspect is True
    assert services[1].zombie_suspect is False


# --- doctor ------------------------------------------------------------------

def test_doctor_all_clear():
    services = [Service(3000, "node", 42, uptime_seconds=600,
                        memory_mb=128)]
    assert diagnose(services) == []
    assert "All clear" in render_doctor([], 1)


def test_doctor_zombie_and_fix():
    svc = Service(5432, "postgres", 42, uptime_seconds=3 * 86400,
                  zombie_suspect=True)
    issues = diagnose([svc])
    assert [i.kind for i in issues] == ["zombie"]
    assert "atlas kill 5432" in issues[0].fix
    assert "zombie" in render_doctor(issues, 1)


def test_doctor_high_memory_threshold():
    svc = Service(9200, "java", 42, uptime_seconds=60, memory_mb=1536)
    issues = diagnose([svc])
    assert [i.kind for i in issues] == ["high-memory"]
    assert "atlas restart 9200" in issues[0].fix
    assert diagnose([svc], memory_threshold_mb=2048) == []


def test_doctor_forgotten_container_not_double_counted():
    svc = Service(6379, "old-redis", None, source="docker",
                  uptime_seconds=3 * 86400, zombie_suspect=True)
    issues = diagnose([svc])
    assert [i.kind for i in issues] == ["forgotten-container"]
    assert "docker stop old-redis" in issues[0].fix


def test_doctor_port_conflict():
    services = [Service(3000, "node", 42), Service(3000, "python", 43)]
    issues = diagnose(services)
    assert [i.kind for i in issues] == ["port-conflict"]
    assert issues[0].severity == "error"
    # Same process twice (IPv4+IPv6) and docker proxy are not conflicts.
    assert diagnose([Service(3000, "node", 42),
                     Service(3000, "node", 42)]) == []
    assert diagnose([Service(6379, "docker-proxy", 42),
                     Service(6379, "old-redis", None,
                             source="docker")]) == []


def test_cmd_doctor_exit_codes():
    healthy = [Service(3000, "node", 42, uptime_seconds=60)]
    assert cli.cmd_doctor(services=healthy, out=lambda _: None) == 0
    sick = [Service(3000, "node", 42, uptime_seconds=90000,
                    zombie_suspect=True)]
    assert cli.cmd_doctor(services=sick, out=lambda _: None) == 1


def test_cmd_doctor_json_shape():
    lines = []
    sick = [Service(3000, "node", 42, uptime_seconds=90000,
                    zombie_suspect=True)]
    assert cli.cmd_doctor(json_output=True, services=sick,
                          out=lines.append) == 1
    payload = json.loads(lines[0])
    assert payload["ok"] is False
    assert payload["services_checked"] == 1
    assert payload["issues"][0]["kind"] == "zombie"
    assert payload["issues"][0]["fix"]


# --- watch -------------------------------------------------------------------

def test_cmd_watch_frames_and_clear(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    printed, slept = [], []
    rc = cli.cmd_watch(interval=0.5,
                       discover_fn=lambda: [Service(3000, "node", 42)],
                       sleep_fn=slept.append,
                       out=lambda *a, **k: printed.append(a[0]),
                       max_frames=3)
    assert rc == 0
    assert slept == [0.5, 0.5]
    assert sum("\033[2J" in p for p in printed) == 3
    assert any("watching" in p for p in printed)
    assert any("3000" in p for p in printed)


def test_cmd_watch_ctrl_c_clean_exit():
    printed = []

    def boom(_):
        raise KeyboardInterrupt

    rc = cli.cmd_watch(interval=1, discover_fn=lambda: [],
                       sleep_fn=boom,
                       out=lambda *a, **k: printed.append(a[0]))
    assert rc == 0
    assert any("Stopped watching" in p for p in printed)


def test_cmd_watch_rejects_bad_interval():
    assert cli.cmd_watch(interval=0) == 2
    assert cli.cmd_watch(interval=-1) == 2


# --- Windows CIM parsing -----------------------------------------------------

def test_parse_windows_creation_iso_and_legacy():
    now = 1_700_000_000.0
    assert parse_windows_creation("2023-11-14T21:13:20+00:00",
                                  now=now) == 3600
    assert parse_windows_creation("/Date(1699996400000)/", now=now) == 3600
    assert parse_windows_creation(None, now=now) is None
    assert parse_windows_creation("garbage", now=now) is None


def test_split_windows_cmdline():
    assert split_windows_cmdline(
        '"C:\\Program Files\\node\\node.exe" server.js --port 3000') == \
        ["C:\\Program Files\\node\\node.exe", "server.js", "--port", "3000"]
    assert split_windows_cmdline("") == []


def test_parse_powershell_processes():
    now = 1_700_000_000.0
    out = json.dumps([
        {"ProcessId": 4321, "Name": "node.exe",
         "CommandLine": "node server.js",
         "CreationDate": "/Date(1699996400000)/",
         "WorkingSetSize": 256 * 1024 * 1024,
         "ExecutablePath": "C:\\node\\node.exe"},
        {"ProcessId": "bad", "Name": "skip.exe"},
        {"Name": "no-pid.exe"},
    ])
    procs = parse_powershell_processes(out, now=now)
    assert list(procs) == [4321]
    info = procs[4321]
    assert info["name"] == "node.exe"
    assert info["cmdline"] == ["node", "server.js"]
    assert info["uptime_seconds"] == 3600
    assert info["memory_mb"] == 256.0


def test_parse_powershell_single_object_and_garbage():
    single = json.dumps({"ProcessId": 7, "Name": "python.exe",
                         "CommandLine": None, "CreationDate": None,
                         "WorkingSetSize": None, "ExecutablePath": None})
    procs = parse_powershell_processes(single)
    assert procs[7]["cmdline"] == []
    assert procs[7]["uptime_seconds"] is None
    assert procs[7]["memory_mb"] is None
    assert parse_powershell_processes("") == {}
    assert parse_powershell_processes("not json") == {}
    assert parse_powershell_processes("42") == {}
