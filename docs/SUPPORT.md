# Support and validation scope

This is a public beta, not a universal Pokémon automation package. Runtime title/revision fingerprints remain authoritative. A game name appearing in the GUI does not prove its automation is implemented.

| Title/revision | Status |
|---|---|
| Pokémon Y 1.5 | Primary live-tested XY profile: starter Chespin RNG, wild/Auto Catch, horde inspection/escape, breeding and collected shiny egg validation |
| Pokémon X 1.5 | XY port, live wild/catch testing and starter Froakie evidence; shared breeding route implemented, validate on your save |
| Pokémon X 1.0 | Historical read/RNG/position research profile; not equivalent to complete 1.5 automation |
| Alpha Sapphire 1.4, update title version 7280 | Live-tested wild/catch, inventory, supported healthy party replacement, party/PC verification; ongoing reliability testing |
| Omega Ruby 1.4, update title version 7280 | Port shares the ORAS workflow with its own title/profile checks; independent full live validation pending |
| Ultra Sun / Ultra Moon | Recognition and future development only; no released hunting/RNG automation claim |

The development game installation used European releases. Other regions, update revisions and executables require their own fingerprint validation; do not bypass a mismatch. Profiles contain the precise admitted title IDs and hashes.

XY horde hunting means inspecting the encounter and preserving a match, with the supported escape workflow. It does **not** promise automatic horde KO/capture. ORAS horde automation is future work.

XY breeding currently supports the implemented Ditto-plus-partner, Masuda/Shiny Charm egg-local PID path. Parent languages/items, trainer identity and Charm are read from state. Normal breeding without either shiny modifier has a separate Main-RNG PID strategy and is not validated by the egg-local fixtures. Other inheritance/species configurations can stop as unsupported.

The ORAS workflow is working in Alpha Sapphire with continued reliability testing. No claim of 50 consecutive error-free catches is made by this release. Level-up, evolution and move-learning handling is restricted to supported observed structures; UNKNOWN stops rather than guessing.

The clean-release test report describes packaging validation separately from historical live evidence. Packaging does not constitute a new live catch or shiny-generation test.
