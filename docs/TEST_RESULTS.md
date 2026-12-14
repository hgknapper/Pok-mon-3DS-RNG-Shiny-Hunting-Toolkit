# Release validation — 2026-12-14

All packaging tests run against the separate clean release tree. The original development installation is preserved in place and has a separate complete private backup.

- Python 3.13 isolated `.venv` install: passed after pinning the working RapidOCR 1.2.3 (later versions exclude Python 3.13).
- `pip check`: passed.
- Full unittest discovery: **1,156 tests run, 96 skipped, no failures/errors**.
- Full pytest collection: **1,065 passed, 96 skipped; 104 subtests passed**.
- Five original egg-prediction regression vectors retained; trainer identities replaced by synthetic pairs where necessary.
- Synthetic PK6, party and live-breeding-reader fixtures replace private captured records.
- No gameplay input was sent by release verification.

Skips are explicit: private capture/executable replay tests cannot be distributed with the public package, plus pre-existing optional/private checks. See `private-replay-exclusions.json` and the skip reasons reported by pytest. These are not counted as passing live verification. The optional private research-index database is excluded because redistribution permission is unresolved.

Release checks completed so far are recorded below; public download verification follows publication. Existing historical live results are described in SUPPORT.md; a clean test suite does not certify new live gameplay.

Hidden GUI construction passed: no-game hides the game tabs, XY/AS/OR each exposes its own three tabs. The release read-only detector recognized the running Alpha Sapphire update-7280. No window was activated and no input was sent.

A second directory populated from the staged index installed successfully, passed `pip check`, launched the CLI, and ran all 1,156 unittest cases (96 explicit skips) without errors. Host keyboard and speed hotkeys were read and checked against INSTALL.md, without sending them. Screenshots are not included: the active emulator/development window contains personal state; hidden-widget rendering was used instead.

Live GDB connection/trainer RAM verification was not executed: automatic approval review timed out on the bounded check and its retry. Read-only window/configuration identity detection succeeded; this is not claimed as a successful RAM/trainer validation. No existing emulator or toolkit process was restarted. Public clone/download verification must be completed after publication.
