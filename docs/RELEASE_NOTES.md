# Pokémon 3DS RNG & Shiny Hunting Toolkit — Initial Public Beta

The initial Linux/Steam Deck beta packages XY starter RNG, wild/horde hunting, Auto Catch and breeding RNG, plus ORAS wild hunting and supported capture/party/storage handling.

Download the toolkit ZIP, extract it to a writable directory, run `./install.sh`, then `./launch.sh`. Read `docs/INSTALL.md` for Azahar 2126.1.1, GDB localhost:24689, input bindings, F6 restart and Ctrl+Z speed configuration. No ROMs, saves, emulator configuration or personal history are included.

Primary live-tested profiles: Pokémon Y 1.5, X 1.5 and Alpha Sapphire update 7280/1.4. Omega Ruby shares the ported ORAS path and still needs independent live validation. USUM is recognition/research only. Regional/revision admission remains strict.

Known limits: Steam Deck/KDE focus/input integration; one GDB owner; unknown menus stop; no automatic horde KO/capture; scoped breeding configuration and daycare lane; ongoing ORAS reliability testing. Windows, broader ORAS RNG and USUM/SOS are planned. DexNav is excluded.

See docs/TEST_RESULTS.md for the clean suite and private-fixture exclusions. Community contributions should include regression tests, sanitised evidence and a clear distinction between offline and live validation. See CONTRIBUTING.md and ROADMAP.md.

## Validation and licence

Clean-release pytest: **1,065 passed, 96 skipped**, plus 104 subtests. Unittest: **1,156 run, 96 skipped, no errors/failures**. Skipped private replay evidence is documented, not counted as passing live validation. Fresh-directory install, dependency check, CLI startup and hidden GUI/tab checks passed. Live GDB/trainer-RAM verification during packaging was not executed; historical gameplay validation is documented separately.

GPL-3.0, retaining all included upstream MIT/BSD notices and third-party acknowledgements. See AGENTS.md for ongoing publication and versioned-release procedures.

## Public download verified

The repository and ZIP are publicly accessible without authentication. The downloaded ZIP installed independently, passed `pip check`, CLI/hidden-GUI startup and **1,065 pytest cases (96 documented skips; 104 subtests)**. The original development installation remains unchanged. `SHA256SUMS.txt` accompanies the ZIP.

[Download the toolkit ZIP](https://github.com/hgknapper/Pok-mon-3DS-RNG-Shiny-Hunting-Toolkit/releases/download/v0.1.0-beta/pokemon3ds-toolkit-v0.1.0-beta.zip)
