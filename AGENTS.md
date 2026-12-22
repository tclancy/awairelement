# awairelement

Logs an Awair Element air monitor every 30 seconds, alerts on spikes, and serves a small trend dashboard. Python and Flask, one SQLite file.

## Commands

```bash
uv sync --all-groups
uv run pytest
uv run ruff check awair/ tests/
uv run ruff format --check awair/ tests/
```

The pre-commit hooks also run a complexity gate, `scripts/radon-gate.sh`.

## Where things are

- `awair/poller.py` reads the monitor, `awair/web.py` serves the dashboard, `static/dashboard.js` draws it.
- Each optional feed (outdoor, mini split, humidifier, basement) is its own process with its own unit in `systemd/`.
- `SCOPE.md` holds the requirements, `docs/decisions/` the decision records, and `docs/reading-the-dashboard.md` what each chart means.

## Rules

- Work on a branch and open a pull request. Do not push to `main`.
- Check `GLOSSARY.md` before naming a new concept. Add a one-line row in the same pull request that introduces a term.
- Feeds write to the same database but must not depend on each other. One source going down cannot stop the rest.
- Alerting must never block recording a reading.
- A missing reading is `null`, not `0`. "We never had an answer" and "the answer was none" are different.
- Never log the VeSync account's password.
- Never factory-reset the monitor casually. Its Local API may not be possible to switch on again.
- `restart.sh` runs on every deploy and restarts every installed unit.
