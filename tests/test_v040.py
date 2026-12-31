"""Tests for v0.4.0: history, alert, export, SSH remote discovery."""
import json
import subprocess

import pytest

import atlas.cli as cli
from atlas.core import Service, parse_netstat
from atlas.insights import (build_ssh_command, desktop_notify,
                            discover_ssh, export_report, find_alerts,
                            history_events, history_path, load_history,
                            make_snapshot, parse_remote_output,
                            record_snapshot, render_history,
                            render_html_report)


def svc(port, process="node", uptime=None, zombie=False):
    s = Service(port, process, 1000 + port, "")
    s.uptime_seconds = uptime
    s.zombie_suspect = zombie
    return s


# --- history -----------------------------------------------------------------

def test_history_path_env_override(tmp_path):
    assert history_path({"ATLAS_HISTORY": str(tmp_path / "h.json")}) == \
        tmp_path / "h.json"
    default = history_path({})
    assert default.name == "history.json"
    assert default.parent.name == "localhost-atlas"


def test_record_and_load_history(tmp_path):
    path = tmp_path / "deep" / "history.json"
    snap = record_snapshot([svc(3000), svc(5432, "postgres")],
                           path=path, now=1_700_000_000)
    assert snap["ports"] == [3000, 5432]
    assert snap["services"][1]["process"] == "postgres"
    loaded = load_history(path)
    assert len(loaded) == 1 and loaded[0]["ts"] == 1_700_000_000


def test_history_cap_keeps_newest(tmp_path):
    path = tmp_path / "history.json"
    for i in range(7):
        record_snapshot([svc(3000 + i)], path=path, now=float(i), cap=5)
    loaded = load_history(path)
    assert [s["ports"] for s in loaded] == [[3002], [3003], [3004],
                                            [3005], [3006]]


def test_load_history_missing_and_garbage(tmp_path):
    assert load_history(tmp_path / "missing.json") == []
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert load_history(bad) == []
    bad.write_text(json.dumps({"not": "a list"}))
    assert load_history(bad) == []
    bad.write_text(json.dumps([{"ports": [3000]}, {"nope": 1}, "x"]))
    assert len(load_history(bad)) == 1


def test_history_events_start_stop():
    snaps = [make_snapshot([svc(3000), svc(5432, "postgres")], now=100),
             make_snapshot([svc(3000), svc(8080, "python")], now=200),
             make_snapshot([], now=300)]
    events = history_events(snaps)
    got = [(e["event"], e["port"]) for e in events]
    assert got == [("started", 3000), ("started", 5432),
                   ("started", 8080), ("stopped", 5432),
                   ("stopped", 3000), ("stopped", 8080)]
    assert events[0]["first_seen"] is True
    assert events[2]["process"] == "python"


def test_render_history_timeline():
    snaps = [make_snapshot([svc(3000)], now=100),
             make_snapshot([svc(3000), svc(5432)], now=200),
             make_snapshot([svc(5432)], now=300)]
    text = render_history(snaps)
    assert "Timeline" in text
    assert "3000 ██·" in text
    assert "5432 ·██" in text
    assert render_history([]).startswith("No history yet")


def test_cmd_history_json(capsys):
    snaps = [make_snapshot([svc(3000)], now=100)]
    assert cli.cmd_history(json_output=True, snapshots=snaps) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["events"][0]["port"] == 3000


def test_normal_run_records_history(tmp_path, monkeypatch):
    path = tmp_path / "history.json"
    monkeypatch.setenv("ATLAS_HISTORY", str(path))
    monkeypatch.delenv("ATLAS_NO_HISTORY", raising=False)
    monkeypatch.setattr(cli, "discover", lambda: [svc(3000)])
    assert cli.main([]) == 0
    assert load_history(path)[0]["ports"] == [3000]
    monkeypatch.setenv("ATLAS_NO_HISTORY", "1")
    assert cli.main([]) == 0
    assert len(load_history(path)) == 1


# --- alert -------------------------------------------------------------------

def test_find_alerts_new_and_zombie():
    services = [svc(3000), svc(5432, "postgres", uptime=3 * 86400,
                                zombie=True)]
    alerts = find_alerts(services, previous_ports={3000})
    assert [(a.kind, a.port) for a in alerts] == [("new-port", 5432),
                                                  ("zombie", 5432)]
    # No baseline: only zombies, never "everything is new".
    assert [a.kind for a in find_alerts(services, None)] == ["zombie"]
    assert find_alerts([svc(3000)], {3000}) == []


def test_cmd_alert_once_exit_codes():
    zombie = svc(5432, "postgres", uptime=90000, zombie=True)
    lines, notes = [], []
    rc = cli.cmd_alert(once=True, discover_fn=lambda: [zombie],
                       notify_fn=lambda t, m: notes.append(m),
                       out=lines.append, previous_ports=set())
    assert rc == 1 and len(notes) == 2  # new-port + zombie
    rc = cli.cmd_alert(once=True, discover_fn=lambda: [svc(3000)],
                       notify_fn=lambda t, m: None, out=lines.append,
                       previous_ports={3000})
    assert rc == 0
    assert cli.cmd_alert(interval=0, once=True) == 2


def test_cmd_alert_watch_cycles():
    scans = [[svc(3000)], [svc(3000), svc(9999, "python")],
             [svc(3000), svc(9999, "python")]]
    lines = []
    rc = cli.cmd_alert(interval=0.01, discover_fn=lambda: scans.pop(0),
                       sleep_fn=lambda _: None,
                       notify_fn=lambda t, m: None, out=lines.append,
                       max_cycles=3, previous_ports=None)
    assert rc == 0
    assert sum("new-port" in line for line in lines) == 1
    assert "9999" in lines[0]


def test_desktop_notify_fallbacks():
    calls = []
    ok = desktop_notify("t", "m",
                        run_fn=lambda cmd, **kw: calls.append(cmd),
                        which_fn=lambda name: "/usr/bin/" + name)
    assert ok is True and calls and calls[0][0] in ("notify-send",
                                                    "osascript")
    assert desktop_notify("t", "m", which_fn=lambda name: None) is False

    def boom(cmd, **kw):
        raise OSError("nope")
    assert desktop_notify("t", "m", run_fn=boom,
                          which_fn=lambda name: "/usr/bin/x") is False


# --- export ------------------------------------------------------------------

def test_render_html_report_standalone_and_escaped():
    evil = svc(3000, "<script>alert(1)</script>")
    evil.project = "shop-frontend"
    zombie = svc(5432, "postgres", uptime=3 * 86400, zombie=True)
    page = render_html_report([evil, zombie],
                              generated_at="2026-12-28 10:00 UTC")
    assert page.startswith("<!DOCTYPE html>")
    assert "&lt;script&gt;" in page and "<script>alert" not in page
    assert "shop-frontend" in page and "possible zombies" in page
    assert "http://" not in page and "https://" not in page
    assert "<link" not in page and "src=" not in page


def test_export_report_files(tmp_path):
    html_file = export_report([svc(3000)], "html",
                              str(tmp_path / "r.html"))
    assert "3000" in html_file.read_text(encoding="utf-8")
    json_file = export_report([svc(3000)], "json",
                              str(tmp_path / "r.json"))
    data = json.loads(json_file.read_text(encoding="utf-8"))
    assert data["services"][0]["port"] == 3000
    with pytest.raises(ValueError):
        export_report([], "pdf", str(tmp_path / "r.pdf"))


def test_cmd_export(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    lines = []
    assert cli.cmd_export("html", services=[svc(8080)],
                          out=lines.append) == 0
    assert (tmp_path / "atlas-report.html").exists()
    assert "atlas-report.html" in lines[0]


# --- ssh ---------------------------------------------------------------------

SS_OUTPUT = """===ATLAS:ss===
State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process
LISTEN 0      4096         0.0.0.0:3000       0.0.0.0:*    users:(("node",pid=5678,fd=20))
LISTEN 0      244          127.0.0.1:5432       0.0.0.0:*    users:(("postgres",pid=1234,fd=7))
===ATLAS:docker===
cache\\t0.0.0.0:6379->6379/tcp\\t3 days ago
"""


def test_build_ssh_command():
    cmd = build_ssh_command("shiv@server.example.com")
    assert cmd[:2] == ["ssh", "-o"]
    assert "BatchMode=yes" in cmd
    assert cmd[-2] == "shiv@server.example.com"
    assert "ss -tlnp" in cmd[-1] and "===ATLAS:ss===" in cmd[-1]
    for bad in ("-oProxyCommand=evil", "host; rm -rf /", "a b", "", "@x"):
        with pytest.raises(ValueError):
            build_ssh_command(bad)


def test_parse_remote_output_markers():
    services = parse_remote_output(SS_OUTPUT.replace("\\t", "\t"))
    assert [(s.port, s.process, s.source) for s in services] == [
        (3000, "node", "port"), (5432, "postgres", "port"),
        (6379, "cache", "docker")]
    assert services[2].zombie_suspect is True


def test_parse_remote_output_sniffing_and_empty():
    plain = ('LISTEN 0 4096 0.0.0.0:8080 0.0.0.0:* '
             'users:(("python",pid=42,fd=3))')
    assert parse_remote_output(plain)[0].port == 8080
    assert parse_remote_output("") == []
    assert parse_remote_output("garbage\nmore garbage") == []


def test_parse_netstat_linux_format():
    out = ("Active Internet connections (only servers)\n"
           "Proto Recv-Q Send-Q Local Address Foreign Address State "
           "PID/Program name\n"
           "tcp        0      0 0.0.0.0:3000    0.0.0.0:*       LISTEN"
           "      5678/node\n"
           "tcp6       0      0 :::5432         :::*            LISTEN"
           "      1234/postgres\n")
    services = parse_netstat(out)
    assert [(s.port, s.process, s.pid) for s in services] == [
        (3000, "node", 5678), (5432, "postgres", 1234)]


def test_discover_ssh_success_and_failure():
    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0,
                                           stdout=SS_OUTPUT.replace(
                                               "\\t", "\t"), stderr="")
    services = discover_ssh("user@host", run_fn=fake_run)
    assert [s.port for s in services] == [3000, 5432, 6379]

    def failing_run(cmd, **kw):
        return subprocess.CompletedProcess(
            cmd, 255, stdout="",
            stderr="ssh: connect to host port 22: Connection refused")
    with pytest.raises(RuntimeError, match="Connection refused"):
        discover_ssh("user@host", run_fn=failing_run)

    def missing_ssh(cmd, **kw):
        raise FileNotFoundError("ssh not found")
    with pytest.raises(RuntimeError, match="failed"):
        discover_ssh("user@host", run_fn=missing_ssh)


def test_cli_ssh_json_and_error(monkeypatch, capsys):
    monkeypatch.setattr(cli, "discover_ssh", lambda target: [svc(3000)])
    assert cli.main(["--ssh", "user@host", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["port"] == 3000

    def boom(target):
        raise RuntimeError("SSH to user@host failed: refused")
    monkeypatch.setattr(cli, "discover_ssh", boom)
    assert cli.main(["--ssh", "user@host"]) == 1
    assert "refused" in capsys.readouterr().out
