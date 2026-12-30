"""Kept long-running services are intentional, not forgotten."""
import json

import atlas.cli as cli
import atlas.core as core
from atlas.core import Service, apply_config, diagnose, load_config, parse_config
from atlas.insights import find_alerts


def old_service(port, source="port", memory_mb=None):
    return Service(port, "postgres", port+1, source=source,
                   uptime_seconds=3*86400, zombie_suspect=True,
                   memory_mb=memory_mb)


def test_kept_port_keeps_name_and_suppresses_uptime_only():
    config = parse_config({"ports": {
        "5432": {"name": "work database", "keep": True},
        "5433": "old database",
        "5434": {"keep": True},
    }})
    services = [old_service(5432), old_service(5433), old_service(5434, "docker")]
    apply_config(services, config)
    assert services[0].custom_name == "work database"
    assert services[1].custom_name == "old database"
    assert services[2].custom_name == ""
    assert [s.keep for s in services] == [True, False, True]
    assert [s.uptime_seconds for s in services] == [3*86400]*3
    assert [s.zombie_suspect for s in services] == [False, True, False]
    assert [(i.kind, i.port) for i in diagnose(services)] == [("zombie", 5433)]
    assert [(a.kind, a.port) for a in find_alerts(services, {5432,5433,5434})] == [
        ("zombie", 5433)
    ]


def test_keep_does_not_hide_other_health_or_new_listener_alerts():
    services = [old_service(5432, memory_mb=2048), Service(5432, "node", 1)]
    apply_config(services, parse_config({"5432": {"keep": True}}))
    assert [i.kind for i in diagnose(services)] == ["port-conflict", "high-memory"]
    assert [a.kind for a in find_alerts(services[:1], set())] == ["new-port"]


def test_false_or_invalid_keep_never_suppresses_warning():
    for keep in (False, "true", 1, None):
        service = old_service(5432)
        apply_config([service], parse_config(
            {"names": {"5432": {"name": "named", "keep": keep}}}
        ))
        assert service.custom_name == "named"
        assert not service.keep
        assert [i.kind for i in diagnose([service])] == ["zombie"]


def test_doctor_and_alert_use_loaded_config(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"ports": {"5432": {"name": "db", "keep": True}}}))
    monkeypatch.setenv("ATLAS_CONFIG", str(path))
    monkeypatch.setattr(core, "discover_ports", lambda: [old_service(5432)])
    monkeypatch.setattr(core, "discover_docker", lambda: [])
    monkeypatch.setattr(core, "enrich", lambda services: None)
    assert load_config(path)
    lines = []
    assert cli.cmd_doctor(json_output=True, out=lines.append) == 0
    assert json.loads(lines[-1]) == {"ok": True, "services_checked": 1, "issues": []}
    notifications = []
    assert cli.cmd_alert(once=True, previous_ports={5432},
                         notify_fn=lambda *a: notifications.append(a),
                         out=lines.append) == 0
    assert notifications == []
