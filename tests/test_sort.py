"""Regression tests for sorting the main atlas listing."""
import json

import pytest

from atlas import cli
from atlas.core import Service


@pytest.fixture
def services():
    # Keep discovery in normal port order. Include blank/zero metrics and ties.
    return [
        Service(1000, "unknown", uptime_seconds=None, memory_mb=None),
        Service(2000, "a", uptime_seconds=30, memory_mb=20),
        Service(3000, "b", uptime_seconds=10, memory_mb=80),
        Service(4000, "c", uptime_seconds=30, memory_mb=80),
        Service(5000, "d", uptime_seconds=0, memory_mb=0),
    ]


@pytest.mark.parametrize(
    "args,expected",
    [
        ([], [1000, 2000, 3000, 4000, 5000]),
        (["--sort", "port"], [1000, 2000, 3000, 4000, 5000]),
        (["--sort", "uptime"], [2000, 4000, 3000, 5000, 1000]),
        (["--sort", "memory"], [3000, 4000, 2000, 5000, 1000]),
    ],
)
def test_cli_sorts_json(args, expected, services, monkeypatch, capsys):
    monkeypatch.setattr(cli, "discover", lambda: services)
    monkeypatch.setattr(cli, "_record", lambda _: None)
    assert cli.main(["--json", *args]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [row["port"] for row in rows] == expected
    # The sorting option should not change the original discovery list.
    assert [service.port for service in services] == [1000, 2000, 3000, 4000, 5000]


def test_cli_sorts_table(services, monkeypatch, capsys):
    monkeypatch.setattr(cli, "discover", lambda: services)
    monkeypatch.setattr(cli, "_record", lambda _: None)
    assert cli.main(["--sort", "memory"]) == 0
    lines = capsys.readouterr().out.splitlines()
    header = next(i for i, line in enumerate(lines) if line.startswith("PORT"))
    rows = lines[header + 2:lines.index("", header + 2)]
    ports = [int(row.split()[0]) for row in rows]
    assert ports == [3000, 4000, 2000, 5000, 1000]


def test_cli_sorts_ssh_results(services, monkeypatch, capsys):
    monkeypatch.setattr(cli, "discover_ssh", lambda target: services)
    assert cli.main(["--ssh", "test@example.invalid", "--sort", "uptime", "--json"]) == 0
    assert [row["port"] for row in json.loads(capsys.readouterr().out)] == [
        2000, 4000, 3000, 5000, 1000,
    ]


def test_cli_rejects_unknown_sort(monkeypatch, capsys):
    def unexpected_discovery():
        pytest.fail("invalid arguments must fail before discovery")

    monkeypatch.setattr(cli, "discover", unexpected_discovery)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--sort", "size"])
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert "invalid choice" in error
    assert all(option in error for option in ("port", "uptime", "memory"))
