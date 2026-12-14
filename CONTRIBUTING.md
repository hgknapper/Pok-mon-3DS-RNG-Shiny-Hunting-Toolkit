# Contributing

This beta targets Linux/Steam Deck Desktop Mode and Azahar. Windows and new game revisions need separate validation.

1. Fork the repository and create a branch.
2. Run `./install.sh`, then `.venv/bin/python -m pip install -r requirements-dev.txt`.
3. Run `.venv/bin/python -m unittest discover -s pokemon3ds_support/tests` and `.venv/bin/python -m pytest pokemon3ds_support/tests`.
4. Include a focused regression test and describe offline versus live evidence separately.

Keep title/revision admission, STOP, focus validation, single GDB ownership, exact encounter identity and input verification intact. An UNKNOWN state must never authorize a throw, rejection or reset. Do not add generic message-ID allowlists without proof of ownership and semantic meaning.

Submit sanitised logs only. Never attach ROMs, executable dumps, saves, raw RAM, emulator configuration, trainer identity, access tokens or personal hunting history. Use fabricated PK6 records for public tests. Private replay exclusions are listed in `docs/private-replay-exclusions.json`.

For reports include toolkit revision, operating system, Azahar version, game title/update/region, mode, last verified state and the exact error. Do not post your trainer ID or paths. Contributions to ORAS/USUM, portability, documentation and independent fixture validation are welcome. DexNav is outside the roadmap.
