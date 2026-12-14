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

Release checks, including verification of the published public download, are recorded below. Existing historical live results are described in SUPPORT.md; a clean test suite does not certify new live gameplay.

Hidden GUI construction passed: no-game hides the game tabs, XY/AS/OR each exposes its own three tabs. The release read-only detector recognized the running Alpha Sapphire update-7280. No window was activated and no input was sent.

A second directory populated from the staged index installed successfully, passed `pip check`, launched the CLI, and ran all 1,156 unittest cases (96 explicit skips) without errors. Host keyboard and speed hotkeys were read and checked against INSTALL.md, without sending them. Screenshots are not included: the active emulator/development window contains personal state; hidden-widget rendering was used instead.

Live GDB connection/trainer RAM verification was not executed: automatic approval review timed out on the bounded check and its retry. Read-only window/configuration identity detection succeeded; this is not claimed as a successful RAM/trainer validation. No existing emulator or toolkit process was restarted. Public download verification completed after publication (below).

## Published asset verification

On 2026-12-14 the public repository API and v0.1.0-beta prerelease were accessed **without authentication**. The published ZIP was downloaded anonymously and its SHA-256 matched:

`9e8ec132fa28b8587bce306b6283324ac900fac6620e53155083deefb10f2264`

The downloaded ZIP was extracted into a third, independent directory. `install.sh`, `pip check`, CLI startup and full pytest passed: **1,065 passed, 96 skipped, 104 subtests passed**. Hidden GUI construction checked no-game visibility and the XY, Alpha Sapphire and Omega Ruby tabs. No gameplay inputs were sent. The immutable release tag is commit `c75cf01a0ee7d316fd06bc0032d8e38d66a70823`; these post-publication verification notes do not alter the tagged source or ZIP.
