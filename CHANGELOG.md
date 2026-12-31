# Changelog

All notable changes to Localhost Atlas are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [Semantic Versioning](https://semver.org/).

## [0.5.0] - 2026-12-31

### Added
- `atlas top [--interval N]` — live terminal map (curses): arrow keys
  select a service, `k` kills it after a y/N confirm (protected
  processes refused), `r` restarts it after a confirm, `q` quits.
  Without an interactive terminal it prints the plain map instead.
- `atlas who <port>` / `atlas free <port> [--json]` — port conflict
  solver: names the owner (process, PID, project, uptime, memory) and
  suggests the next free ports, each checked with a real bind so
  suggestions do not collide with listeners Atlas cannot see.
- `atlas env [path] [--json]` — scans `.env` / `.env.*` files
  (examples and `node_modules` skipped) for `PORT`-like variables and
  URL ports, and reports each as listening, mismatch (project up on a
  different port, or the same port declared by several projects) or
  not running. Values are never printed, only names and ports.
  Exits non-zero when anything needs attention.
- `atlas diff [--since yesterday|24h|3d|YYYY-MM-DD] [--json]` — new,
  stopped and owner-changed services between the recorded snapshot in
  effect at that point and the current map.
- `atlas share [-o file] [--summary-only]` — one standalone
  newspaper-style HTML report with a copy-ready plain-text summary
  for chat and issues. Nothing is uploaded; the file is local and
  sharing it (attachment, static host, gist) is your call.

## [0.4.0] - 2026-12-28

### Added
- `atlas history [--json]` — every normal run records a snapshot
  (last 500 in `~/.local/share/localhost-atlas/history.json`,
  `ATLAS_HISTORY` override, `ATLAS_NO_HISTORY=1` opt-out); shows port
  start/stop events and an ASCII timeline.
- `atlas alert [--interval N] [--once]` — watches for new listening
  ports and zombie (24h+) services, prints alerts and uses the desktop
  notifier (`notify-send` / `osascript`) when available; `--once`
  exits non-zero when alerts are found.
- `atlas export [--format html|json] [-o file]` — standalone
  newspaper-style HTML report (inline CSS, no external assets) or JSON.
- `atlas --ssh user@host [--json]` — read-only map of a remote machine
  over SSH (`ss`/`netstat`/`lsof` plus Docker), nothing to install on
  the server.
- Dockerfile + `.dockerignore` (host networking recommended).
- Docs website in `docs/index.html` with install guides and FAQ.
- Packaging: Homebrew formula, winget and Scoop manifests in
  `packaging/`; minimal VS Code extension in `vscode-extension/`.
- `SECURITY.md` and this changelog.

## [0.3.0] - 2026-12-28

### Added
- `atlas watch [--interval N]` — live-refreshing terminal map.
- `atlas doctor [--json] [--memory-mb N]` — health report for zombies,
  port conflicts, high-memory services and forgotten Docker
  containers, each with a fix suggestion; non-zero exit on issues.
- Custom port names via `~/.config/localhost-atlas/config.json`
  (`ATLAS_CONFIG` override), shown in table, JSON and dashboard.
- Windows process names, command lines, uptime and memory via
  PowerShell CIM (`Win32_Process`).

## [0.2.0] - 2026-12-27

### Added
- Uptime and memory per service, with a ⚠ zombie flag at 24h+.
- Project detection — which repo each process belongs to.
- Kubernetes port-forward detection (`kubectl port-forward`, `kubefwd`)
  with target and namespace labels.
- `atlas serve` — newspaper-style web dashboard on `127.0.0.1`.
- `atlas restart <port>` — restart a service in place.
- Published on PyPI: `pip install localhost-atlas`.

## [0.1.0] - 2026-12-27

### Added
- First release: one-command map of listening ports, processes and
  Docker containers on Linux (`ss`), macOS (`lsof`) and Windows
  (`netstat`), with `--json` output.
- `atlas kill <port>` with confirmation and protected-process guard.
