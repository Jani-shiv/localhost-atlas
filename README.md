<p align="center">
  <img src="./assets/header.svg" width="100%" alt="Localhost Atlas — everything running on your machine, in one map"/>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.10%2B-111111?style=flat-square&logo=python&logoColor=white"/>
  <img src="https://img.shields.io/pypi/v/localhost-atlas?style=flat-square&color=b91c1c&label=pypi"/>
  <img src="https://img.shields.io/badge/license-MIT-b91c1c?style=flat-square"/>
  <img src="https://img.shields.io/badge/dependencies-zero-111111?style=flat-square"/>
  <img src="https://img.shields.io/badge/platform-Linux%20%C2%B7%20macOS%20%C2%B7%20Windows-111111?style=flat-square"/>
</p>

---

## 🗞️ Front Page

> **"What's running on my laptop right now?"** — Port 3000 is some old
> frontend. 5432 is a Postgres you forgot. Docker has twelve containers,
> three of them zombies. Localhost Atlas answers in one command.

<p align="center">
  <img src="./assets/demo.gif" width="90%" alt="Localhost Atlas demo"/>
</p>

```bash
atlas
```

```
🗺️  Localhost Atlas

PORT   PROCESS    PID    PROJECT         UPTIME  MEM     LIKELY                    SOURCE
-----  ---------  -----  --------------  ------  ------  ------------------------  ------
3000   node       5678   shop-frontend   2h 14m  184 MB  web dev server            port
5432   postgres   1234   -               3d 4h ⚠ 96 MB   postgres                  port
6379   redis      9999   -               -       -       redis                     docker
8080   kubectl    7777   -               45m     38 MB   k8s svc/api (ns: prod) → 80  k8s
9200   java       2222   search-lab      6h 2m   1.2 GB  Elasticsearch             port

5 service(s) listening on localhost.
⚠ 1 running 24h+ — possible zombie(s), check before they surprise you.
```

Every row also tells you **how long** it has been running, **how much
memory** it holds, **which project** it belongs to, and whether it is a
**Kubernetes port-forward** — so the three-day-old Postgres you forgot
about cannot hide.

---

## ⚙️ The Toolbox

| Command | What it does |
|---|---|
| `atlas` | Map of every listening port, process and Docker container — with uptime, memory and project per service |
| `atlas --no-color` | Disable ANSI output (also set the `NO_COLOR` environment variable); watch prints plain frames and top falls back to a plain map |
| `atlas --json` | Machine-readable output for scripts (raw uptime/memory values included) |
| `atlas --sort port\|uptime\|memory` | Sort the map by port ascending (default), or uptime/memory descending with unknown values last and ties broken by port |
| `atlas kill <port>` | Stop a service safely — shows what it is, asks first, refuses protected processes |
| `atlas restart <port>` | Restart a service in place — captures its command + working directory, stops it, respawns it detached |
| `atlas serve [--port 8765]` | Newspaper-style web dashboard on `127.0.0.1` — live table, auto-refresh, kill buttons with confirmation |
| `atlas watch [--interval 2]` | The same map, refreshing live in your terminal — Ctrl+C to stop |
| `atlas doctor [--json]` | Health report: zombies (24h+), port conflicts, high-memory services and forgotten Docker containers, each with a fix suggestion. Exits non-zero when it finds something, so scripts and CI can use it |
| `atlas history [--json]` | What came and went: every normal `atlas` run records a snapshot (last 500, in `~/.local/share/localhost-atlas/history.json`, override with `ATLAS_HISTORY`, opt out with `ATLAS_NO_HISTORY=1`); history shows port start/stop events and an ASCII timeline |
| `atlas alert [--interval 30] [--once]` | Watch for new listening ports and zombie (24h+) services — prints alerts and uses the desktop notifier when available. `--once` checks a single time and exits non-zero if anything alerts, for scripts and cron |
| `atlas export [--format html\|json] [-o file]` | Standalone newspaper-style HTML report of the current map (inline CSS, no external assets) or a JSON file, ready to share |
| `atlas completions bash\|zsh\|fish` | Print a shell completion script for subcommands and flags (see Install) |
| `atlas top [--interval 2]` | Live terminal map — arrow keys select a service, `k` kills it (asks first, refuses protected processes), `r` restarts it, `q` quits. No terminal? It prints the plain map instead of crashing |
| `atlas who <port>` / `atlas free <port>` | Port conflict solver — who owns the port (process, PID, project, uptime), plus the next free ports you could move to, each verified with a real bind |
| `atlas env [path]` | Scan `.env` files for `PORT`-like variables and URL ports (`DATABASE_URL=...:5432/...`) and compare with reality: ✅ listening, ⚠️ mismatch (project up on a different port, or two projects declaring the same one), 💤 not running. Values are never printed — only names and ports |
| `atlas diff [--since yesterday\|24h\|3d\|2026-12-30]` | What started, stopped or changed owner since then, from recorded history vs the current map |
| `atlas share [-o file] [--summary-only]` | One standalone HTML report with a copy-ready summary for chat/issues. Nothing is uploaded — attach the file, or put it on any static host or gist yourself |
| `atlas --ssh user@host [--json]` | Map a remote machine over SSH instead of your own — read-only (`ss`/`netstat`/`lsof` plus Docker), nothing installed on the server |

**Name your ports.** Drop a config file at
`~/.config/localhost-atlas/config.json` (or point `ATLAS_CONFIG` at one)
and your own names show up in the table, JSON and dashboard:

```json
{ "ports": { "3000": "my frontend", "5432": "work database" } }
```

**Watch it live.** Refresh the map every 5 seconds instead of the
default 2 (`--interval` takes any positive number of seconds; Ctrl+C
stops):

```bash
atlas watch --interval 5
```

```
🗺️  Localhost Atlas — watching (refresh every 5s, Ctrl+C to stop)

PORT   PROCESS    PID    PROJECT         UPTIME  MEM     LIKELY                    SOURCE
-----  ---------  -----  --------------  ------  ------  ------------------------  ------
3000   node       5678   shop-frontend   2h 14m  184 MB  web dev server            port
5432   postgres   1234   -               3d 4h ⚠ 96 MB   postgres                  port

2 service(s) listening on localhost.
⚠ 1 running 24h+ — possible zombie(s), check before they surprise you.
```

The screen clears and redraws on each refresh, so a service that
starts or stops shows up within one interval.
**Keep intentional long-running services.** A port can also use an object
instead of a name string:

```json
{ "ports": { "3000": "my frontend", "5432": { "name": "work database", "keep": true }, "6379": { "keep": true } } }
```

Only `"keep": true` (a JSON boolean) suppresses the 24h+ zombie or forgotten
container warnings in `atlas doctor` and `atlas alert`. The service remains
visible with its uptime, and port conflicts, high-memory findings and new
listener alerts still work. The optional name and the original string
format continue to work as before.


**How it works:** Linux reads `ss`, macOS reads `lsof`, Windows reads
`netstat` plus PowerShell CIM (`Win32_Process`) for process names,
command lines, start times and memory; Docker containers are merged
into the same map, with how long each has been up. Uptime and memory
come from `/proc` on Linux and `ps` on macOS; the project is found by
walking up from the process working directory to the nearest `.git` /
`package.json` / `pyproject.toml` / `go.mod` / `Cargo.toml`;
`kubectl port-forward` and `kubefwd` processes are recognised and
labelled with their target and namespace. Services running 24h+ are
flagged ⚠ as possible zombies. Zero dependencies — Python 3.10+
standard library only, dashboard included.

---

## 📦 Install

```bash
pip install localhost-atlas
atlas
```

Homebrew (formula lives in [`packaging/`](./packaging/) until the tap is
published) and Docker:

```bash
brew install --formula ./packaging/localhost-atlas.rb
docker build -t localhost-atlas .
docker run --rm --network host localhost-atlas
```

Windows package manifests (winget, Scoop) are also in
[`packaging/`](./packaging/), and a VS Code extension lives in
[`vscode-extension/`](./vscode-extension/).

Or from source:

```bash
git clone https://github.com/Jani-shiv/localhost-atlas
cd localhost-atlas
pip install -e .
atlas
```

Shell completions (bash, zsh, fish):

```bash
# bash
atlas completions bash > ~/.local/share/bash-completion/completions/atlas
# zsh (a directory on your $fpath)
atlas completions zsh > ~/.zfunc/_atlas
# fish
atlas completions fish > ~/.config/fish/completions/atlas.fish
```

Published on PyPI as [`localhost-atlas`](https://pypi.org/project/localhost-atlas/) — zero dependencies, Python 3.10+.

---

## 🛣️ Roadmap

- [x] Port + process + Docker map
- [x] `atlas kill <port>` with confirmation
- [x] Uptime + memory per service (zombie detection)
- [x] Project detection — which repo does this process belong to?
- [x] Kubernetes port-forward detection
- [x] Web dashboard (`atlas serve`)
- [x] `atlas restart <port>`
- [x] `atlas watch` — live-refreshing terminal map
- [x] `atlas doctor` — zombie / conflict / memory / forgotten-container report
- [x] Custom port names via config file
- [x] Windows process names, command lines and uptime via PowerShell CIM
- [x] `atlas history` — port start/stop events + ASCII timeline
- [x] `atlas alert` — new-port and zombie alerts, desktop notifications
- [x] `atlas export` — standalone HTML/JSON report
- [x] `atlas --ssh user@host` — map a remote machine, read-only
- [x] Docker image, Homebrew/winget/Scoop packaging, VS Code extension
- [x] Docs website in [`docs/`](./docs/)
- [x] `atlas top` — live terminal map with kill/restart keys
- [x] `atlas who` / `atlas free` — port conflict solver
- [x] `atlas env` — `.env` ports vs reality
- [x] `atlas diff` — what changed since yesterday
- [x] `atlas share` — standalone report + copy-ready summary

---

## 🤝 Contributing

Issues and PRs welcome — start with a
[good first issue](https://github.com/Jani-shiv/localhost-atlas/issues?q=label%3A%22good+first+issue%22).
See [CONTRIBUTING.md](./CONTRIBUTING.md).

If Localhost Atlas saves you a few terminal round-trips, consider
[sponsoring the project](https://github.com/sponsors/Jani-shiv) — it keeps
the map updated. ⭐

---

## ⭐ Star History

<p align="center">
  <a href="https://star-history.com/#Jani-shiv/localhost-atlas&Date">
    <img src="https://api.star-history.com/svg?repos=Jani-shiv/localhost-atlas&type=Date" alt="Star History Chart" width="80%"/>
  </a>
</p>

---

<p align="center">
  <i>— 30 —</i><br/>
  Built in public by <a href="https://github.com/Jani-shiv">Shiv Jani</a> · MIT License
</p>
