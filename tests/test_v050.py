"""v0.5.0: top TUI, who/free, env scan, diff, share."""
import json
import time

import pytest

from atlas import cli
from atlas.core import Service
from atlas.features import (diff_services, diff_since, extract_env_port,
                            find_env_files, parse_env_text, parse_since,
                            pick_baseline, render_diff, render_env_scan,
                            render_share_html, render_solve, scan_env,
                            share_summary, solve_port, suggest_free_ports,
                            valid_port)
from atlas.tui import TopState, render_top_lines, run_top


def svc(port, process="node", pid=100, **kw):
    return Service(port=port, process=process, pid=pid, **kw)


# --------------------------------------------------------------------- top

def test_top_navigation_and_quit():
    state = TopState([svc(3000), svc(5432, "postgres", 200), svc(6379)])
    assert state.current.port == 3000
    state.handle_key("KEY_DOWN")
    assert state.current.port == 5432
    state.handle_key("j")
    state.handle_key("KEY_DOWN")          # clamps at the bottom
    assert state.current.port == 6379
    state.handle_key("KEY_UP")
    assert state.current.port == 5432
    assert state.handle_key("q") == ("quit", None)


def test_top_kill_needs_confirm():
    state = TopState([svc(3000)])
    assert state.handle_key("k") is None
    assert state.confirm == "kill"
    assert state.handle_key("n") is None  # any non-y cancels
    assert state.confirm is None
    state.handle_key("k")
    action, target = state.handle_key("y")
    assert action == "kill" and target.port == 3000


def test_top_restart_confirm_and_protected_refusal():
    state = TopState([svc(22, "sshd", 1), svc(3000)])
    assert state.handle_key("k") is None
    assert state.confirm is None
    assert "protected" in state.message
    state.handle_key("KEY_DOWN")
    state.handle_key("r")
    action, target = state.handle_key("y")
    assert action == "restart" and target.port == 3000


def test_top_no_pid_and_empty():
    state = TopState([svc(6379, "redis", None, source="docker")])
    assert state.handle_key("k") is None
    assert "No known PID" in state.message
    empty = TopState([])
    assert empty.current is None
    assert empty.handle_key("KEY_DOWN") is None
    assert "quiet" in "\n".join(render_top_lines(empty))


def test_top_render_selection_and_confirm_prompt():
    state = TopState([svc(3000, project="shop"), svc(5432, "postgres", 2)])
    lines = render_top_lines(state)
    assert any(line.startswith("▶3000") for line in lines)
    assert any("k kill" in line for line in lines)
    state.handle_key("k")
    assert any("Kill node (PID 100) on port 3000? [y/N]" in line
               for line in render_top_lines(state))


def test_top_refresh_keeps_selection_on_same_port():
    state = TopState([svc(3000), svc(5432, "postgres", 2)])
    state.handle_key("KEY_DOWN")
    state.refresh([svc(3000), svc(4000), svc(5432, "postgres", 2)])
    assert state.current.port == 5432
    state.refresh([svc(3000)])
    assert state.current.port == 3000


def test_top_fallback_without_tty(capsys):
    lines = []
    code = run_top(lambda: [svc(3000)], lambda s: "", lambda s: "",
                   out=lines.append, is_tty=False)
    assert code == 0
    text = "\n".join(lines)
    assert "needs an interactive terminal" in text
    assert "3000" in text


def test_cmd_top_fallback(capsys):
    lines = []
    assert cli.cmd_top(discover_fn=lambda: [svc(8080)],
                       out=lines.append, is_tty=False) == 0
    assert "8080" in "\n".join(lines)


# ---------------------------------------------------------------- who/free

def test_valid_port():
    assert valid_port("3000") == 3000
    for bad in ("0", "65536", "abc", "-1"):
        with pytest.raises(ValueError):
            valid_port(bad)


def test_suggest_free_ports_skips_occupied_and_unbindable():
    occupied = {3001, 3003}
    unbindable = {3002}
    got = suggest_free_ports(occupied, 3000, count=3,
                             is_free_fn=lambda p: p not in unbindable)
    assert got == [3004, 3005, 3006]


def test_solve_port_free_and_taken():
    services = [svc(3000, project="shop", uptime_seconds=3600,
                    memory_mb=128)]
    free = solve_port(services, 4000, is_free_fn=lambda p: True)
    assert free["free"] and free["owner"] is None
    assert "free" in render_solve(free)

    taken = solve_port(services, 3000, is_free_fn=lambda p: p > 3000)
    assert not taken["free"]
    assert taken["owner"]["process"] == "node"
    assert taken["suggestions"][:2] == [3001, 3002]
    text = render_solve(taken)
    assert "taken" in text and "shop" in text and "atlas kill 3000" in text


def test_solve_port_unidentified_listener():
    result = solve_port([], 3000, is_free_fn=lambda p: p != 3000)
    assert not result["free"] and result["owner"] is None
    assert "cannot identify" in render_solve(result)


def test_cmd_who_and_free_exit_codes_and_json():
    services = [svc(3000)]
    lines = []
    assert cli.cmd_who(3000, services=services, out=lines.append,
                       is_free_fn=lambda p: p > 3000) == 0
    assert cli.cmd_who(4000, services=services, out=lines.append,
                       is_free_fn=lambda p: True) == 1
    assert cli.cmd_free(3000, services=services, out=lines.append,
                        is_free_fn=lambda p: p > 3000) == 0
    lines.clear()
    cli.cmd_free(3000, json_output=True, services=services,
                 out=lines.append, is_free_fn=lambda p: p > 3000)
    payload = json.loads(lines[0])
    assert payload["owner"]["port"] == 3000
    assert payload["suggestions"]


# --------------------------------------------------------------------- env

def test_parse_env_text():
    pairs = parse_env_text(
        "# comment\nPORT=3000\nexport APP_PORT='4000'\nEMPTY=\n"
        "NO_EQUALS\nDATABASE_URL=postgres://u:p@localhost:5432/db\n")
    assert ("PORT", "3000") in pairs
    assert ("APP_PORT", "4000") in pairs
    assert ("DATABASE_URL", "postgres://u:p@localhost:5432/db") in pairs
    assert all(name != "NO_EQUALS" for name, _ in pairs)


def test_parse_env_text_inline_comments():
    pairs = dict(parse_env_text(
        "PORT=3000 # dev server\n"
        "APP_PORT=4000#not-a-comment\n"
        'NAME="a # b" # trailing\n'
        "REDIS_URL=redis://localhost:6379/0 # cache\n"))
    assert pairs["PORT"] == "3000"
    assert pairs["APP_PORT"] == "4000#not-a-comment"
    assert pairs["NAME"] == "a # b"
    assert extract_env_port("PORT", pairs["PORT"]) == 3000
    assert extract_env_port("REDIS_URL", pairs["REDIS_URL"]) == 6379


def test_extract_env_port():
    assert extract_env_port("PORT", "3000") == 3000
    assert extract_env_port("PORT", "003000") == 3000
    assert extract_env_port("APP_PORT", "8080") == 8080
    assert extract_env_port("PORT", "not-a-number") is None
    assert extract_env_port("PORT", "99999") is None
    assert extract_env_port("PORT", "9" * 5000) is None
    assert extract_env_port("DATABASE_URL",
                            "postgres://u:secret@localhost:5432/db") == 5432
    assert extract_env_port("REDIS_URL", "redis://localhost:6379/0") == 6379
    assert extract_env_port("API_KEY", "3000") is None
    assert extract_env_port("HOME_URL", "https://example.com/path") is None


def _write_env(tmp_path, name, text, subdir="app"):
    folder = tmp_path / subdir
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(text)
    return path


def test_scan_env_listening_not_running_mismatch(tmp_path):
    _write_env(tmp_path, ".env",
               "PORT=3000\nDB_PORT=5432\nCACHE_PORT=6379\n"
               "DATABASE_URL=postgres://u:topsecret@localhost:5432/db\n")
    services = [svc(3000, project="app"),
                svc(4000, project="app")]   # app up, but not on 5432/6379
    entries = scan_env(tmp_path, services)
    by_var = {e.var: e for e in entries}
    assert by_var["PORT"].status == "listening"
    assert by_var["DB_PORT"].status == "mismatch"
    assert "4000" in by_var["DB_PORT"].detail
    assert by_var["DATABASE_URL"].port == 5432
    # Secrets never surface.
    assert "topsecret" not in render_env_scan(entries, tmp_path)
    assert "topsecret" not in json.dumps([e.to_dict() for e in entries])


def test_scan_env_not_running_and_duplicate_declaration(tmp_path):
    _write_env(tmp_path, ".env", "PORT=5000\n", subdir="one")
    _write_env(tmp_path, ".env", "PORT=5000\n", subdir="two")
    _write_env(tmp_path, ".env.example", "PORT=6000\n", subdir="one")
    entries = scan_env(tmp_path, [])
    assert len(entries) == 2               # .env.example skipped
    assert all(e.status == "mismatch" for e in entries)
    assert "fight over it" in entries[0].detail


def test_scan_env_interpolation_and_defaults(tmp_path):
    _write_env(tmp_path, ".env",
               "BASE=3000 # c\nEMPTY=\nFIRST_PORT=$BASE\nBASE=3001\n"
               'SECOND_PORT="${BASE}"\nSET_C_PORT=${BASE:-9001}\n'
               "SET_D_PORT=${BASE-9002}\nUNSET_C_PORT=${MISS:-3002}\n"
               "UNSET_D_PORT=${MISS-3003}\nEMPTY_C_PORT=${EMPTY:-3004}\n"
               "EMPTY_D_PORT=${EMPTY-3005}\nEMPTY_PORT=$EMPTY\n")
    assert {e.var: e.port for e in scan_env(tmp_path, [])} == {
        "FIRST_PORT": 3000, "SECOND_PORT": 3001, "SET_C_PORT": 3001,
        "SET_D_PORT": 3001, "UNSET_C_PORT": 3002, "UNSET_D_PORT": 3003,
        "EMPTY_C_PORT": 3004, "EMPTY_D_PORT": 3005}


def test_scan_env_unknown_forward_and_cyclic(tmp_path, monkeypatch):
    monkeypatch.setenv("EXT_VAL", "4501")
    _write_env(tmp_path, ".env",
               "FWD_PORT=$LATER\nLATER=3200\nOK_PORT=$LATER\n"
               "UNK_PORT=$NO_SUCH\nGUESS_PORT=30${NO_SUCH}\n"
               "UNK_URL=redis://${NO_SUCH}:6379/0\n"
               "SELF=$SELF\nSELF_PORT=$SELF\nA=$B\nB=$A\nCYCLE_PORT=$B\n"
               "HOST_PORT=$EXT_VAL\nHOST_DEF_PORT=${EXT_VAL:-4502}\n"
               "CMD_PORT=$(echo 4601)\n")
    got = {e.var: e.port for e in scan_env(tmp_path, [])}
    assert got == {"OK_PORT": 3200, "HOST_DEF_PORT": 4502}


def test_scan_env_file_scope_and_url_redaction(tmp_path):
    _write_env(tmp_path, ".env",
               "SHARED=5100\nDB_NUM=5432\nDB_PASS=synth_secret_x\n"
               "APP_PORT=$SHARED\nREV_PORT=$LOCAL_ONLY\n"
               "DATABASE_URL=postgres://u:${DB_PASS}@localhost:${DB_NUM}/db\n")
    _write_env(tmp_path, ".env.local",
               "LOCAL_ONLY=5102\nTOK=synth_tok_y\nLEAK_PORT=$SHARED\n"
               "REDIS_URL=redis://u:${TOK}@localhost:${SHARED:-6379}/0\n")
    entries = scan_env(tmp_path, [svc(5100, project="app")])
    assert {e.var: e.port for e in entries} == {
        "APP_PORT": 5100, "DATABASE_URL": 5432, "REDIS_URL": 6379}
    out = (render_env_scan(entries, tmp_path)
           + json.dumps([e.to_dict() for e in entries]))
    assert all(s not in out for s in (
        "synth_secret_x", "synth_tok_y", "postgres://", "redis://"))


def test_find_env_files_skips_node_modules(tmp_path):
    _write_env(tmp_path, ".env", "PORT=3000\n", subdir="node_modules/pkg")
    _write_env(tmp_path, ".env.local", "PORT=3001\n", subdir="app")
    found = find_env_files(tmp_path)
    assert [p.name for p in found] == [".env.local"]
    assert find_env_files(found[0]) == found


def test_cmd_env_exit_codes(tmp_path):
    _write_env(tmp_path, ".env", "PORT=3000\n")
    lines = []
    assert cli.cmd_env(str(tmp_path), services=[svc(3000)],
                       out=lines.append) == 0
    assert cli.cmd_env(str(tmp_path), services=[],
                       out=lines.append) == 1
    lines.clear()
    cli.cmd_env(str(tmp_path), json_output=True, services=[],
                out=lines.append)
    assert json.loads(lines[0])[0]["status"] == "not-running"


# -------------------------------------------------------------------- diff

def test_parse_since():
    now = 1_800_000_000.0
    assert parse_since("yesterday", now=now) == now - 86400
    assert parse_since("24h", now=now) == now - 86400
    assert parse_since("3d", now=now) == now - 3 * 86400
    assert parse_since("30m", now=now) == now - 1800
    date_epoch = parse_since("2026-12-30", now=now)
    assert time.localtime(date_epoch).tm_mday == 30
    with pytest.raises(ValueError):
        parse_since("whenever", now=now)


def _snapshot(ts, ports):
    return {"ts": ts, "time": "2026-12-30T10:00:00+00:00",
            "ports": [p for p, _, _ in ports],
            "services": [{"port": p, "process": proc, "pid": pid}
                         for p, proc, pid in ports]}


def test_pick_baseline():
    snaps = [_snapshot(100, []), _snapshot(200, []), _snapshot(300, [])]
    assert pick_baseline(snaps, 250)["ts"] == 200
    assert pick_baseline(snaps, 50)["ts"] == 100   # earliest fallback
    assert pick_baseline([], 50) is None


def test_diff_services_added_stopped_changed():
    old = {3000: {"port": 3000, "process": "node", "pid": 1},
           5432: {"port": 5432, "process": "postgres", "pid": 2},
           6379: {"port": 6379, "process": "redis", "pid": 3}}
    new = {3000: {"port": 3000, "process": "node", "pid": 1},
           5432: {"port": 5432, "process": "postgres", "pid": 99},
           8080: {"port": 8080, "process": "python", "pid": 4}}
    result = diff_services(old, new)
    assert [s["port"] for s in result["added"]] == [8080]
    assert [s["port"] for s in result["stopped"]] == [6379]
    assert [c["port"] for c in result["changed"]] == [5432]
    assert result["unchanged_ports"] == [3000]


def test_diff_since_and_render():
    now = 1_800_000_000.0
    snaps = [_snapshot(now - 90000, [(3000, "node", 1),
                                     (6379, "redis", 3)])]
    result = diff_since(snaps, [svc(3000, pid=1), svc(8080, "python", 4)],
                        spec="yesterday", now=now)
    assert result["baseline_exact"]
    assert [s["port"] for s in result["added"]] == [8080]
    assert [s["port"] for s in result["stopped"]] == [6379]
    text = render_diff(result)
    assert "NEW" in text and "STOPPED" in text

    empty = diff_since([], [svc(3000)], spec="yesterday", now=now)
    assert "No history yet" in render_diff(empty)


def test_cmd_diff_bad_since_and_json():
    lines = []
    assert cli.cmd_diff(since="whenever", snapshots=[], services=[],
                        out=lines.append) == 2
    now = 1_800_000_000.0
    snaps = [_snapshot(now - 90000, [(3000, "node", 1)])]
    assert cli.cmd_diff(since="24h", json_output=True, snapshots=snaps,
                        services=[svc(3000, pid=1)], out=lines.append,
                        now=now) == 0
    assert json.loads(lines[-1])["unchanged_ports"] == [3000]


# ------------------------------------------------------------------- share

def test_share_summary_and_html():
    services = [svc(3000, project="shop", uptime_seconds=7200,
                    memory_mb=200),
                svc(5432, "postgres", 2, uptime_seconds=90000,
                    memory_mb=96, zombie_suspect=True)]
    summary = share_summary(services, generated_at="2026-12-31 10:00 UTC")
    assert "2 service(s)" in summary
    assert "• 3000 node" in summary
    assert "possible zombies" in summary and "5432" in summary

    page = render_share_html(services, generated_at="2026-12-31 10:00 UTC")
    assert page.startswith("<!DOCTYPE html>")
    assert "Copy-ready summary" in page
    assert "3000" in page and "postgres" in page
    assert "http://" not in page.replace(
        "https://github.com/Jani-shiv/localhost-atlas", "")


def test_cmd_share_writes_file_and_summary_only(tmp_path):
    target = tmp_path / "share.html"
    lines = []
    assert cli.cmd_share(output=str(target), services=[svc(3000)],
                         out=lines.append) == 0
    assert target.exists()
    assert "nothing uploaded" in "\n".join(lines)
    assert "Copy-ready summary" in target.read_text(encoding="utf-8")

    lines.clear()
    assert cli.cmd_share(services=[svc(3000)], out=lines.append,
                         summary_only=True) == 0
    assert "1 service(s)" in lines[0]


# ------------------------------------------------------------------ wiring

def test_main_routes_new_commands(monkeypatch, capsys):
    monkeypatch.setattr(cli, "discover", lambda: [svc(3000)])
    assert cli.main(["who", "3000"]) in (0, 1)   # bind check is real
    assert cli.main(["free", "3000"]) == 0
    assert cli.main(["share", "--summary-only"]) == 0
    assert "service(s)" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["who", "99999"])
