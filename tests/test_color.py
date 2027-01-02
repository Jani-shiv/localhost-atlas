import pytest

from atlas import cli
from atlas.core import Service


@pytest.mark.parametrize("tty,no_color,env,expected", [
    (True, False, None, True),
    (True, True, None, False),
    (True, False, "", False),
    (True, False, "0", False),
    (True, False, "1", False),
    (False, False, None, False),
])
def test_map_and_watch_color(monkeypatch, capsys, tty, no_color, env, expected):
    monkeypatch.setattr("sys.stdout.isatty", lambda: tty)
    monkeypatch.delenv("NO_COLOR", raising=False)
    if env is not None:
        monkeypatch.setenv("NO_COLOR", env)
    services = [Service(3000, "node", 42)]
    monkeypatch.setattr(cli, "discover", lambda: services)
    monkeypatch.setattr(cli, "_record", lambda services: None)
    argv = ["--no-color"] if no_color else []
    assert cli.main(argv) == 0
    output = capsys.readouterr().out
    assert ("\x1b[" in output) == expected
    assert "3000" in output
    assert cli.main(argv + ["--json"]) == 0
    assert "\x1b[" not in capsys.readouterr().out
    frames = []
    assert cli.cmd_watch(discover_fn=lambda: services,
                         out=lambda text, **kwargs: frames.append(text),
                         max_frames=1, no_color=no_color) == 0
    assert ("\x1b[" in "".join(frames)) == expected


def test_global_flag_and_top(monkeypatch, capsys):
    monkeypatch.setattr(cli, "cmd_watch", lambda **kwargs: kwargs)
    assert cli.main(["--no-color", "watch"])["no_color"]
    assert cli.main(["watch", "--no-color"])["no_color"]
    monkeypatch.setattr(cli, "cmd_top", lambda **kwargs: kwargs)
    assert cli.main(["top", "--no-color"])["no_color"] is True
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "--no-color" in capsys.readouterr().out


def test_top_no_color(monkeypatch):
    services = [Service(3000, "node", 42)]
    for no_color, env in [(True, None), (False, "")]:
        monkeypatch.delenv("NO_COLOR", raising=False)
        if env is not None:
            monkeypatch.setenv("NO_COLOR", env)
        lines = []
        assert cli.cmd_top(discover_fn=lambda: services, out=lines.append,
                           is_tty=True, no_color=no_color) == 0
        assert "ANSI output disabled" in lines[0]
        assert "\x1b[" not in "".join(lines)
        assert "3000" in "".join(lines)
