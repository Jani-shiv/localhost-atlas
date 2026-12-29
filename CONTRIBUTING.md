# Contributing to Localhost Atlas 🗺️

Thanks for stopping by! Localhost Atlas maps everything running on your
machine — ports, processes, Docker containers, Kubernetes forwards — in
one command. Every contribution makes that map better.

## ⭐ Before you start

If this project is useful to you, please:

1. **⭐ Star this repo** — it helps other developers discover Localhost Atlas
2. **Follow [@Jani-shiv](https://github.com/Jani-shiv)** — to see new tools
   and releases as they ship

It takes two clicks and means a lot to an independent open-source project.
Thank you! 🙏

## 🚀 How to contribute

1. Pick an issue — [`good first issue`](https://github.com/Jani-shiv/localhost-atlas/issues?q=label%3A%22good+first+issue%22)
   is the best place to start, or open a new one to discuss your idea
2. Fork and clone the repo
3. Set up: `pip install -e .` and `pip install pytest`
4. Make your change — small and focused is best
5. Add a test in `tests/` for anything you change
6. Run `pytest -q` — it must pass
7. Open a PR with a short description of what and why

## 💡 Guidelines

- **Zero dependencies** — Python 3.10+ standard library only
- **Cross-platform** — Linux, macOS, and Windows should all keep working
- **Read-only by default** — anything that changes a user's machine needs
  explicit confirmation (see `atlas kill` for the pattern)
- **Honest output** — if Atlas doesn't know something, it says so

## 🤝 After your PR merges

You'll be thanked in the PR thread — and if you starred and followed,
you're officially part of the crew. Welcome aboard! 🎉
