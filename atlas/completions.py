"""Shell completion scripts for bash, zsh and fish (`atlas completions <shell>`).

One table of subcommands and their flags drives all three scripts, so adding
a command here is the only edit a new subcommand needs for completion.
"""

# subcommand -> flags it accepts ("" is the bare `atlas` map command)
COMMANDS = {
    "": ("--json", "--sort", "--ssh", "--help"),
    "kill": ("--force", "--help"),
    "restart": ("--force", "--help"),
    "serve": ("--port", "--help"),
    "watch": ("--interval", "--help"),
    "doctor": ("--json", "--memory-mb", "--help"),
    "history": ("--json", "--help"),
    "alert": ("--interval", "--once", "--help"),
    "export": ("--format", "--output", "--help"),
    "top": ("--interval", "--help"),
    "who": ("--json", "--help"),
    "free": ("--json", "--help"),
    "env": ("--json", "--help"),
    "diff": ("--since", "--json", "--help"),
    "share": ("--output", "--summary-only", "--help"),
    "completions": ("--help",),
}
COMMANDS = {name: flags + ("--no-color",) for name, flags in COMMANDS.items()}
SHELLS = ("bash", "zsh", "fish")


def _bash():
    cases = "\n".join(
        f'            {name or "atlas"}) opts="{" ".join(flags)}" ;;'
        for name, flags in COMMANDS.items()
    )
    subs = " ".join(name for name in COMMANDS if name)
    return f"""# bash completion for atlas
_atlas() {{
    local cur prev sub opts
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    sub="atlas"
    if [ "$COMP_CWORD" -ge 2 ]; then
        case "${{COMP_WORDS[1]}}" in
            {subs.replace(" ", "|")}) sub="${{COMP_WORDS[1]}}" ;;
        esac
    fi
    case "$sub" in
{cases}
    esac
    if [ "$COMP_CWORD" -eq 1 ]; then
        COMPREPLY=( $(compgen -W "{subs} ${{opts}}" -- "$cur") )
    elif [ "$sub" = "completions" ]; then
        COMPREPLY=( $(compgen -W "bash zsh fish" -- "$cur") )
    else
        COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
    fi
}}
complete -F _atlas atlas
"""


def _zsh():
    lines = ["#compdef atlas", "_atlas() {", "  local -a subcommands", "  subcommands=("]
    lines += [f"    '{name}'" for name in COMMANDS if name]
    lines += ["  )", "  if (( CURRENT == 2 )); then",
              "    _describe 'command' subcommands",
              f"    _arguments '{' '.join(COMMANDS[''])}'",
              "    return", "  fi", "  case ${words[2]} in"]
    for name, flags in COMMANDS.items():
        if not name:
            continue
        words = "bash zsh fish" if name == "completions" else " ".join(flags)
        lines.append(f"    {name}) _arguments '{words}' ;;")
    lines += ["  esac", "}", "_atlas \"$@\""]
    return "\n".join(lines) + "\n"


def _fish():
    lines = ["# fish completion for atlas",
             "complete -c atlas -f"]
    for name in COMMANDS:
        if name:
            lines.append(
                f"complete -c atlas -n '__fish_use_subcommand' -a {name}")
    for name, flags in COMMANDS.items():
        cond = "__fish_use_subcommand" if not name else f"__fish_seen_subcommand_from {name}"
        for flag in flags:
            if flag == "--help":
                lines.append(f"complete -c atlas -n '{cond}' -l help")
            else:
                lines.append(f"complete -c atlas -n '{cond}' -l {flag[2:]}")
    lines.append(
        "complete -c atlas -n '__fish_seen_subcommand_from completions' "
        "-a 'bash zsh fish'")
    return "\n".join(lines) + "\n"


def completion_script(shell):
    """The completion script for `shell`, or raise ValueError."""
    return {"bash": _bash, "zsh": _zsh, "fish": _fish}[shell]()
