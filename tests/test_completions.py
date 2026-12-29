import pytest

from atlas.cli import main
from atlas.completions import COMMANDS, completion_script


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_script_names_every_subcommand(shell):
    script = completion_script(shell)
    for name in COMMANDS:
        if name:
            assert name in script
    assert "--json" in script or "json" in script


def test_bash_script_is_sourceable_shape():
    script = completion_script("bash")
    assert "complete -F _atlas atlas" in script
    assert "kill|restart" in script or "kill" in script


def test_cli_prints_script(capsys):
    assert main(["completions", "fish"]) == 0
    assert "complete -c atlas" in capsys.readouterr().out


def test_cli_rejects_unknown_shell():
    with pytest.raises(SystemExit):
        main(["completions", "powershell"])
