# Sanitised XY / ORAS technical summary

This document deliberately contains no saves, raw RAM, trainer identities or captured Pokémon history. Precise profile values and safety checks remain in source. Dynamic heap addresses from a single capture are not universal constants.

## Shared foundations

- Gen 6 PK6 core is 232 bytes; party structures include additional data. Checksum/sanity and stable duplicates are necessary but do not prove encounter ownership.
- Full shiny XOR is `PID_high ^ PID_low ^ TID ^ SID`; shiny when below 16. Shifted PSV and TSV must be equal, not within 16.
- Main MT state observations are 2,500 bytes. Full-state reconciliation distinguishes RNG distance from elapsed time. Intrinsic delay and execution bias remain separate.
- One GDB observation owner, guarded input pulses, focus/profile checks and STOP are used throughout.
- Capture target identity includes species, PID and EC. A caught record must be new relative to the pre-catch party/storage baseline.

## XY

X 1.0 historical position candidates were X/Y/Z `0x08C670AC/B0/B4`, facing `0x08C670A2`. The 1.5 position group is `0x08C671A0/A4/A8`, facing `0x08C67192`, map candidate `0x08C67190`. Controlled lane movements changed horizontal position by approximately 18 units per tile. These observations do not prove arbitrary-map pathfinding.

Y 1.5 daycare: occupied flags `0x08C7FF44` and `0x08C80034`; parent PK6 `0x08C7FF4C` and `0x08C8003C`; egg-ready `0x08C80124`; 8-byte seed `0x08C8012C`. The waiting egg uses `[low32, high32]` directly. All six random IV draws occur unconditionally before inheritance replacement. Skipping inherited positions shifts later EC/PID output. Parent languages determine Masuda; Charm is item 632, Destiny Knot 280, Everstone 229. Read actual parent roles and items.

The observed rejection trigger is acknowledgement of the final “Well then, I'll hang on to it. Thank you!” message, after two Yes/No menus. Next seed is two consecutive Main MT outputs, first low then high. Historical timing constants are not universal input delays. The menu cursor candidate `0x088047F4` mapped Yes=0/No=1 in the researched context; it is not authorization without ownership/state evidence.

Move-learning classification uses process/UI structure, owned substitutions and actual selected row, not changing runtime EXPH IDs. The researched selection chain is UI `+0x23C → menu +0xE4 → selected row +0x14`; row 0/1 semantics depend on the confirmed menu. Information pages advance one verified input at a time; separate move events reset evidence. Two-Pokémon structural evidence is not proof of every species/event route.

Dynamic XY module comparisons in this release use SHA-256 fingerprints of the original bounded reference slices. No extracted CRO files are distributed or required by the normal Wild reader.

## ORAS

AS and OR keep separate title/revision admission, then reuse the ORAS worker and compatible structures. ORAS Bag categories are distinct: Battle Items is not the Poké Ball pocket. Ball priorities refer to item identities; physical Bag ordering comes from validated live inventory/menu observations. The cursor may persist across throws, so reopening cannot assume the first ball.

Throw consumption, breakout, capture, registration, nickname and replacement are distinct transitions. A retained battle message is not enough to classify fainting or authorize another throw. Party replacement reads current live six-slot occupancy and HP; the original two-slot save is not a live roster. Captures can enter party or PC. Registration and nickname must not be treated as a breakout, and nickname refusal must not open the keyboard.

See `oras_wild.py`, `oras_party.py` (where present), ORAS menu/outcome modules and tests for implemented owner/selection checks. OR porting and new regional releases require independent live checks even where structure matches.

## Public references

- [3DSRNGTool](https://github.com/wwwwwwzx/3DSRNGTool): Egg6 and RNG reference; MIT and bundled generator notices.
- [PKHeX](https://github.com/kwsch/PKHeX): PK6 layout/decryption reference; GPL-3.0.
- [XY Masuda/Charm egg RNG guide](https://www.pokemonrng.com/retail-xy-egg-mmsc/): current versus next egg, rejection timing.

Private development captures are intentionally excluded. Public tests use synthetic data where feasible; private replay exclusions are explicit rather than presented as passing validation.
