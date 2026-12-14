# Pokémon 3DS RNG & Shiny Hunting Toolkit

## Public beta installation

This repository now packages the existing Linux/Steam Deck toolkit. See [supported revisions and live-validation scope](docs/SUPPORT.md) before running a mode.

```bash
./install.sh
./launch.sh
# Optional application-menu shortcut:
python3 install-desktop.py
```

Read [Azahar settings and dependencies](docs/INSTALL.md), [starting positions and mode instructions](docs/MODES.md), [technical research](docs/TECHNICAL_RESEARCH.md), [test results](docs/TEST_RESULTS.md), [third-party notices](THIRD_PARTY_NOTICES.md), and [contributing](CONTRIBUTING.md). ROMs, saves, RAM dumps, personal settings and emulator files are not included.


Pokémon 3DS RNG & Shiny Hunting Toolkit

About the Project

The Pokémon 3DS RNG & Shiny Hunting Toolkit is an automated Pokémon hunting, catching, breeding and RNG manipulation tool designed to work with the Azahar Nintendo 3DS emulator.

The project is primarily being developed and tested on the Steam Deck using SteamOS Desktop Mode.

The toolkit uses live RAM reading, RNG prediction and automated controller inputs to encounter, identify, predict and capture Pokémon. Rather than modifying Pokémon data directly, the toolkit is designed to obtain Pokémon through normal in-game mechanics.

One of the main motivations behind this project is to help players complete their shiny collections and living Pokédexes before the eventual closure of Pokémon Bank.

The project is still under active development, and community contributions, research, testing and suggestions are welcome.

Supported Games and Development Progress

Feature	X/Y	ORAS	USUM
Game identification	✅	✅	✅
Live RAM reading	✅	✅	❌
Trainer identification	✅	✅	❌
Shiny detection	✅	✅	❌
Pokémon information	✅	✅	❌
Starter RNG	✅	❌	❌
Wild shiny hunting	✅	✅	❌
Automatic catching	✅	✅	❌
Horde hunting	✅	❌	N/A
Breeding RNG	✅	❌	❌
Stationary RNG	❌	❌	❌
Gift Pokémon RNG	❌	❌	❌
SOS hunting	N/A	N/A	Planned

✅ Working

❌ Outstanding development or validation

Note: Support is dependent on the game version and installed update. Alpha Sapphire is the documented live-tested ORAS implementation. Additional Omega Ruby and regional revision testing is welcome.

Current Features

Automatic Game Detection

The toolkit identifies the running Pokémon game and selects the appropriate game-specific profile.

* Game title identification.
* Game revision and update detection.
* Trainer ID and Secret ID detection.
* Trainer Shiny Value calculation.
* Game-specific memory addresses.
* Validation of supported game profiles.

Live Pokémon Information

The toolkit can read and decode Pokémon information directly from game memory.

Information includes:

* Species.
* Shiny status.
* Level.
* Nature.
* Ability.
* Gender.
* Individual Values (IVs).
* Personality Value (PID).
* Encryption Constant (EC).
* Trainer information.

Pokémon data is validated using checksum and identity verification.

Starter Pokémon RNG Manipulation

Automatically predicts and targets shiny starter Pokémon using the game’s live RNG state.

Features include:

* Live MT19937 RNG reading.
* Shiny frame calculation.
* Automatic timing calibration.
* Execution timing correction.
* Target frame selection.
* Verification of generated Pokémon against predicted results.

Successful shiny starter hunts have already been completed.

Automatic Wild Shiny Hunting

Automatically searches for shiny Pokémon through repeated wild encounters.

The toolkit can:

* Move the player to generate encounters.
* Detect the start of a battle.
* Read encountered Pokémon.
* Identify shiny Pokémon.
* Check IV requirements.
* Escape from unwanted encounters.
* Automatically catch eligible Pokémon.
* Resume hunting following verified capture completion.
* Stop when an unknown or unverified game state is encountered.

Horde Shiny Hunting

Supported in Pokémon X and Y.

The toolkit can:

* Detect horde encounters.
* Read all five encountered Pokémon.
* Independently check each Pokémon for shininess.
* Identify the shiny Pokémon within a horde.
* Escape from unwanted hordes.
* Stop when a target Pokémon is found.

Fully automated elimination of unwanted horde members and capture of a selected target is not currently confirmed.

Automatic Catching

Automatic catching is working in Pokémon X/Y and has been live-tested in Alpha Sapphire.

Features include:

* Automatic Poké Ball selection.
* User-defined Poké Ball priorities.
* Individual Poké Ball enable/disable settings.
* First-turn Quick Ball support.
* Master Ball protection.
* Live Poké Ball inventory detection.
* Shiny-only catching.
* IV-based catching.
* Catch Every Pokémon mode.
* Failed capture detection.
* Automatic capture retries.
* Pokédex registration handling.
* Nickname prompt handling.
* Level-up handling.
* Supported move-learning dialogue handling.
* Party and PC transfer verification.
* Automatic replacement of fainted Pokémon in supported scenarios.
* Resumption of hunting following successful capture.

The toolkit reads the available Poké Ball inventory and navigates according to the actual in-game Bag contents.

Automatic catching remains under ongoing reliability testing, particularly for unusual battle and post-capture scenarios.

IV Filtering

Users can configure catching criteria based on Pokémon IVs.

This allows the toolkit to search for:

* Shiny Pokémon.
* High-IV Pokémon.
* Pokémon meeting configured individual IV requirements.
* Pokémon meeting configured total IV requirements.

Breeding RNG Manipulation

Currently working in Pokémon X and Y.

The breeding toolkit uses live RNG information to predict and target shiny eggs.

Features include:

* Daycare parent detection.
* Parent Pokémon information.
* Parent language detection.
* Masuda Method detection.
* Shiny Charm detection.
* Held item detection.
* Destiny Knot inheritance calculations.
* Everstone support.
* Egg availability detection.
* Egg seed reading.
* Egg IV prediction.
* Egg nature prediction.
* Egg shiny prediction.
* Automatic RNG targeting.
* Automatic rejection of unwanted eggs.
* Automatic walking to generate new eggs.
* Automatic return to the Daycare attendant.
* Automatic collection of target eggs.
* Verification of collected eggs against predictions.

The project has successfully predicted, generated and collected shiny eggs with matching predicted attributes.

Hunting Statistics

The graphical interface includes hunting statistics and Pokémon history.

Features include:

* Total encounters.
* Pokémon seen per hour.
* Shiny Pokémon encountered.
* Shiny encounter rate.
* Matching Pokémon history.
* Hunting status.
* Error reporting.
* Encounter timing information.

Unthrottled Hunting

The toolkit supports both normal emulation speed and Unthrottled operation.

Unthrottled mode allows the emulator to run as quickly as the host hardware permits, potentially reducing the time required for shiny hunting.

RAM monitoring and automated inputs are designed to operate together without relying exclusively on fixed delays.

Actual performance will depend on the game, emulator and host hardware.

Future Development Roadmap

Pokémon X and Y

* [x]	Starter RNG.
* [x]	Wild shiny hunting.
* [x]	Automatic catching.
* [x]	Horde shiny hunting.
* [x]	Breeding RNG.
* [ ]	Stationary Pokémon RNG.
* [ ]	Gift Pokémon RNG.
* [ ]	Expanded game revision compatibility.
* [ ]	Further performance and reliability improvements.

Pokémon Omega Ruby and Alpha Sapphire

* [x]	Wild shiny hunting.
* [x]	Automatic catching.
* [ ]	Expanded RNG state reading.
* [ ]	Starter RNG.
* [ ]	Stationary Pokémon RNG.
* [ ]	Legendary Pokémon RNG.
* [ ]	Gift Pokémon RNG.
* [ ]	Horde shiny hunting.
* [ ]	Breeding RNG.
* [ ]	Additional Omega Ruby and Alpha Sapphire revision testing.

DexNav hunting is not currently planned.

Pokémon Ultra Sun and Ultra Moon

* [ ]	Live RAM research.
* [ ]	Pokémon and trainer information reading.
* [ ]	RNG state reading.
* [ ]	Shiny frame prediction.
* [ ]	Starter RNG for eligible encounters.
* [ ]	Wild shiny hunting.
* [ ]	Automatic catching.
* [ ]	Breeding RNG.
* [ ]	Stationary Pokémon RNG.
* [ ]	Gift Pokémon RNG.
* [ ]	Ultra Beast RNG.
* [ ]	Ultra Wormhole legendary RNG.
* [ ]	SOS shiny hunting.

General Future Improvements

* [ ]	Expanded automatic error recovery.
* [ ]	Automatic normal in-game saving.
* [ ]	Pokémon species targeting.
* [ ]	Species whitelist and blacklist.
* [ ]	Target Pokémon quantities.
* [ ]	Automated hunting queues.
* [ ]	Shiny living Pokédex tracking.
* [ ]	Improved party management.
* [ ]	Automatic healing where required.
* [ ]	Expanded Poké Ball management.
* [ ]	Additional language support.
* [ ]	Windows compatibility.
* [x]	Local virtual-environment installation and launch scripts.
* [ ]	Automatic game profile selection for additional revisions.

Shiny RNG functionality will respect the game’s shiny locks. Not every stationary, starter or gift Pokémon can legitimately be obtained as shiny.

System Requirements

Currently Tested Environment

* Steam Deck.
* SteamOS Desktop Mode.
* Azahar Nintendo 3DS Emulator.
* Azahar version 2126.1.1.
* Python 3.
* Linux keyboard input support.
* GDB memory reading support.

Other Linux systems may be compatible but require additional testing.

Windows support is planned but is not currently confirmed.

Required Azahar Configuration

Before running the toolkit, Azahar must be configured correctly.

Incorrect keyboard bindings, hotkeys or emulator speed settings may prevent the toolkit from functioning correctly.

General Emulator Settings

Setting	Required configuration
Single Window Mode	Enabled
Status Bar	Visible
Game Language	English recommended
GDB Stub	Enabled
GDB Port	24689
Global Emulation Speed	100%
Per-Game Starting Speed	Use global 100%; Ctrl+Z toggles Unthrottled during supported modes
Starting Emulation Speed	Normal / 100%

The GDB connection should remain local to the host computer and should not be exposed to the internet.

Do not connect another RAM-reading or debugging application while the toolkit is actively hunting.

Required Keyboard Controls

Open the Controls section of Azahar’s configuration and create or select a keyboard control profile.

The following controls must be configured exactly as shown.

Nintendo 3DS Button	Keyboard Key
A	X
B	Z
X	D
Y	S
D-Pad Up	Up Arrow
D-Pad Down	Down Arrow
D-Pad Left	Left Arrow
D-Pad Right	Right Arrow
Start	Enter
Select	Backspace

Ensure that the correct keyboard profile is active when using the toolkit.

Steam Deck users should configure these keyboard bindings even if they normally play using the Steam Deck’s physical controls.

Required Hotkeys

Open the Hotkeys section of Azahar’s configuration.

Hotkey Function	Keyboard Shortcut
Toggle Per-Application Speed	Ctrl + Z
Toggle Turbo Mode	Unbound
Increase Speed Limit	+
Decrease Speed Limit	-

The working Restart Emulation shortcut is **F6**. See [the complete release setup instructions](docs/INSTALL.md) for the distinct speed controls and keyboard bindings.

Configuring Unthrottled Mode

Correct configuration of Unthrottled mode is important.

1. Set Azahar’s global emulation speed limit to 100%.
2. Open the individual Pokémon game’s properties.
3. Ensure a per-game configuration exists and starts using the global 100% limit (`frame_limit\use_global=true`). The working configuration contains no separate numerical per-game limit; do not start the game already unthrottled.
4. Configure Toggle Per-Application Speed to Ctrl + Z.
5. Remove the Toggle Turbo Mode hotkey.
6. Ensure the emulator is running at normal 100% speed before starting the toolkit.

The toolkit uses Ctrl + Z to switch between normal and Unthrottled emulation speed.

Do not manually toggle emulation speed while the toolkit is operating.

Unthrottled mode is not the same as Turbo Mode. Do not substitute a fixed speed such as 995% or 1000%.

Normal emulation speed is recommended for initial testing and RNG calibration.

Getting Started

1. Install Azahar.
2. Install the appropriate game and supported game update.
3. Configure Azahar using the settings listed above.
4. Back up your existing Pokémon save file.
5. Launch the Pokémon game.
6. Launch the toolkit.
7. Confirm that the correct game and revision have been detected.
8. Select the desired hunting method.
9. Configure Poké Ball priorities and IV filters where applicable.
10. Select normal or Unthrottled hunting mode where supported.
11. Start the hunt.

Supervise the first few encounters to confirm everything is functioning correctly.

Do not manually interact with the emulator while automated inputs are being issued. Stop the toolkit before taking manual control.

Remember to save your game normally after obtaining valuable Pokémon.

Development Philosophy

The toolkit is designed around live game-state verification rather than relying entirely on timed button macros.

The project aims to:

* Avoid direct modification of Pokémon data.
* Preserve normal Pokémon generation mechanics.
* Verify Pokémon identity before consequential actions.
* Detect actual game states through RAM.
* Minimise unnecessary delays.
* Improve hunting efficiency.
* Prevent accidental loss of shiny Pokémon.
* Stop safely when unknown game states occur.
* Reuse common functionality across supported Pokémon games.
* Maintain separate memory profiles for different games and revisions.

Community Contributions

Contributions are highly encouraged.

The eventual closure of Pokémon Bank provides additional motivation to complete support for the Nintendo 3DS Pokémon games while transfer services remain available.

Assistance would be particularly appreciated in the following areas:

* Pokémon RNG research.
* Reverse engineering game mechanics.
* RAM address research.
* Game state and dialogue detection.
* Stationary Pokémon RNG.
* Gift Pokémon RNG.
* ORAS breeding RNG.
* Ultra Sun and Ultra Moon development.
* Python development.
* Linux and Windows compatibility.
* Testing different regional releases.
* Testing different game updates.
* Bug reporting.
* GUI improvements.
* Performance optimisation.
* Documentation.

If you have experience with 3DSRNGTool, PokéCalcNTR, PKHeX, Azahar, Pokémon RNG manipulation or Nintendo 3DS reverse engineering, your assistance would be particularly valuable.

Please use GitHub Issues for bug reports, feature requests and research findings, or submit a Pull Request if you would like to contribute code.

Reporting Bugs

Please include the following information where possible:

* Pokémon game.
* Game version and region.
* Installed game update.
* Azahar version.
* Operating system.
* Toolkit version.
* Hunting method.
* Emulation speed.
* Error message.
* Description of what happened.
* Relevant sanitised logs or screenshots.

Do not upload ROMs, save files, raw memory dumps or personal information.

Project Status

Active Development — Beta

Several major features are already working, but additional development and testing are required.

The immediate priorities are:

1. Complete XY stationary and gift RNG.
2. Expand RNG manipulation support to ORAS.
3. Port breeding and horde hunting to ORAS.
4. Develop comprehensive Ultra Sun and Ultra Moon support.
5. Improve overall reliability and accessibility.

The long-term goal is to create a comprehensive Pokémon 3DS automation and RNG toolkit capable of assisting players with completing shiny living Pokédexes across Generations 6 and 7.

Disclaimer

This is an unofficial, independently developed fan project.

It is not affiliated with Nintendo, Game Freak, The Pokémon Company or the Azahar development team.

No Pokémon ROMs, copyrighted game files or save files are distributed with this project.

Users are responsible for supplying their own legally obtained games, backing up their saves and complying with the applicable service rules.

The toolkit is provided without any guarantee of flawless operation or acceptance of obtained Pokémon by Pokémon HOME.

Always back up your save files before using experimental automation.

## Licence and development workflow

Distributed under [GPL-3.0](LICENSE), with [upstream notices](THIRD_PARTY_NOTICES.md) retained. See [AGENTS.md](AGENTS.md) for the permanent tested-change publication and versioned-release workflow.
