# Starting each mode

## XY starter RNG

Use a supported XY 1.5 profile, with the starter event still available and a normal in-game save at the researched Aquacorde approach. The controller's supported starter gate is the actual position/facing in `profiles/XY_*_1.5.json`, under `player.starter_approach`; read the corresponding profile rather than assuming arbitrary NPC proximity works. The admitted approach has X=8253, height=147, Z in {9837, 9855, 9873, 9891}, facing LEFT=2. Save **before** choosing a starter, not after. Set F6 restart and the documented buttons; start at 100% speed. Pick the starter and target filters in the GUI. The controller reads the current trainer, calibrates in its own encounter context and verifies the obtained PK6. Calibration can restart the game. A shiny already obtained must be preserved before restarting.

## XY wild and hordes

Start in the overworld, within a clear horizontal or vertical movement lane in grass. Select the movement pattern, speed, targets and eligible balls. Confirm the route is safe; this is not a general map navigator. Catch All intentionally captures non-shinies for testing; turn it off for target-only hunting. Shiny/IV criteria and Auto Catch are distinct settings. An unsupported shiny horde remains stopped for manual handling. Sweet Scent/horde-specific setup must meet the GUI's existing preflight, including a usable appropriate party move and supported field state.

## ORAS wild

Start outside battle in an open walkable/surfing area with enough clear space for the selected pulse pattern. Alpha Sapphire testing used surfing. Have usable party Pokémon, eligible stocked balls and a safe return lane. The launch snapshot freezes targets, ball priorities/reserves/retries and movement settings. With Catch All off, rejected encounters Run; matched shiny/IV encounters follow the configured stop/catch policy. Auto Catch handles supported breakouts, registration, nickname refusal, fainted replacement and field return. Unknown menus remain stop conditions. Captures fill party slots, then use supported PC verification; the original saved roster is not the live roster.

## XY breeding RNG

Deposit both intended parents manually, with the required held items. Keep a party slot open for egg collection. Stand within the mapped Route 7 daycare lane: attendant XYZ `(10359, 2, 9171)`, facing LEFT `2`; the researched lane extends right by six tiles of approximately 18 units. This route is not valid at arbitrary coordinates/maps.

Start Shiny Egg RNG reads parents, languages, held items, Charm, trainer and seed. Existing waiting eggs are already determined. A timed final rejection acknowledgement prepares the **next** seed from adjacent Main MT outputs (low word first). Targeting and delay learning use the daycare-specific context, not starter delay constants. The existing sprint pulse cycle makes the prepared egg available and returns to the attendant. Success requires the collected PK6 to match the prediction. A non-shiny timing miss can retry through another availability cycle; an uncertain state stops.

Use the GUI's shiny and IV filters deliberately: a shiny plus six-perfect-IV requirement can be much rarer than shiny alone, especially when only one parent has six perfect IVs. Do not assume one search window guarantees a target.

## General operation

The first use of each mode on a new installation should be supervised. Stay out of the emulator's input while it runs. Press STOP before changing configuration or moving windows. Do not defeat profile, ownership, inventory or transition guards to keep a run going. Run evidence may contain trainer information and raw RAM: do not publish the generated captures folder.
