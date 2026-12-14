# Pokémon 3DS Toolkit development and publication workflow

These instructions apply to this repository and its descendants.

## Standing publication policy

The maintainer has authorised publishing completed, tested improvements to
`hgknapper/Pok-mon-3DS-RNG-Shiny-Hunting-Toolkit`. Unless a newer instruction
limits the task to local work or review, finish the implementation, test it,
update documentation, audit the public files, commit, and push to `main`.
Do not stop after a local fix when publication is part of the task. This is
not permission to publish unfinished work, bypass checks, overwrite others'
changes, force-push, or expose private development data. If authentication,
licensing, tests or repository protections block publication, report the exact
blocker and preserve the reviewable work. Use a PR if branch protection requires it.

## Protect working installations and gameplay

- Work in a separate Git checkout. Never overwrite a known-working private
  installation or include its captures, saves, configuration or history.
- Back up production files before changing them. Keep backups outside the repo.
- Preserve working XY/ORAS modules outside the requested scope.
- Offline changes and publication do not authorise new gameplay inputs. Respect
  the current task's live-testing permission, one GDB owner, focus checks, STOP,
  stable identity verification and fail-closed UNKNOWN handling.
- Never reset over an unsaved shiny or important progress.

## Complete each change

1. Read the relevant source, tests, current documentation and changelog. Check
   `git status` and fetch `origin`; preserve unrelated/uncommitted work.
2. Implement the smallest complete fix. Reuse existing observers/controllers;
   do not replace verified behavior with guessed delays or permissive gates.
3. Add a meaningful regression test when behavior changes. Keep public fixtures
   synthetic or demonstrably safe to redistribute. Never turn failures into
   skips just to publish; explain legitimate private-evidence exclusions.
4. Run focused tests, compilation and both complete offline suites:
   ```bash
   .venv/bin/python -m compileall -q pokemon3ds_bot.py pokemon3ds_support
   .venv/bin/python -m unittest discover -s pokemon3ds_support/tests
   .venv/bin/python -m pytest pokemon3ds_support/tests
   .venv/bin/python -m pip check
   ```
   Record exact pass/fail/skip counts. Distinguish offline tests, historical
   live evidence and new supervised live validation. Do not claim unperformed tests.
5. Update CHANGELOG.md and affected README/docs, including support limitations,
   required emulator settings and docs/TEST_RESULTS.md. Keep private development
   notes outside this repo; only sanitised summaries belong here.
6. Review every staged file and `git diff --cached --check`. Check for credentials,
   personal paths/IDs, logs/history, raw RAM, ROMs, extracted executable files,
   saves/states, emulator config, virtual environments and backups. `.gitignore`
   is a guard, not a substitute for review. Never copy entire private folders.
7. Commit with a clear problem/result message. Fetch again; integrate remote
   changes without rewriting published history. Push the tested change to main
   (or the required review branch). Verify the remote commit.

## Versioned releases

- VERSION is the release version without a `v` prefix. Use immutable tags such
  as `v0.1.0-beta`, then `v0.1.1-beta` for beta fixes. Never move or overwrite an
  existing published tag or asset. Check remote tags before choosing a version.
- For each completed user-visible batch, update VERSION, CHANGELOG.md,
  docs/RELEASE_NOTES.md and test results. Keep beta releases marked prerelease
  until the maintainer approves stable status.
- Build the downloadable ZIP from the committed Git tree, not a working folder:
  `git archive --format=zip --prefix=Pokemon3DS-Toolkit-VERSION/ TAG`.
  Include source, profiles, data, tests, docs, scripts and licences; no .git,
  dependencies, local state or development evidence. Publish a SHA-256 checksum.
- Use GitHub CLI or approved Git authentication, create the versioned GitHub
  release, and upload the ZIP and checksum. Release notes must include install
  commands, supported revisions, limitations, tests and contribution links.
- Download the public ZIP without authentication and verify its checksum.
  Clone/download into a new directory and verify install and startup independent
  of any original working installation. Do not invoke a hunt in packaging tests.
- Report the repository URL, release URL, direct asset URL, version/commit,
  test results and material remaining limitations.

## Licensing and authentication

The toolkit is distributed under GPL-3.0; retain LICENSE, all copyright notices,
THIRD_PARTY_NOTICES.md and upstream MIT/BSD licences in licenses/. Review every
new dependency or incorporated source for compatibility. Do not relicense
upstream code or silently drop attribution.

Use GitHub's official authentication flow. Credentials belong in the GitHub CLI
credential store/keyring, never source, URLs, commits, terminal logs, docs or ZIPs.
Never print tokens or ask the user to paste them into chat. Do not copy private
emulator configuration or authentication files into the release checkout.
