# Installation and Azahar setup

## Platform

The working host is Steam Deck Desktop Mode (KDE Plasma/KWin, Linux x86-64). Python 3.13 and Azahar 2126.1.1 were used in development. Other Azahar versions and window systems are not certified. Windows support is planned, not included.

Download/extract the beta ZIP to a writable directory, or clone the repository. Do not run from a read-only system directory: the toolkit stores its own settings and run evidence next to its modules.

```bash
git clone https://github.com/hgknapper/Pok-mon-3DS-RNG-Shiny-Hunting-Toolkit.git
cd Pok-mon-3DS-RNG-Shiny-Hunting-Toolkit
./install.sh
./launch.sh
# Optional application-menu shortcut:
python3 install-desktop.py
```

Python 3.10+ is required. The installer uses `.venv` with access to system packages for KDE DBus/GLib bindings; it does not change system Python, disable SteamOS read-only mode, install emulator files or modify emulator settings. Python tkinter, dbus-python and PyGObject/GLib must already be available from the host. Native evdev may require distribution build headers if no system installation exists. On other Linux distributions install these with your package manager; there is no portable SteamOS package command supplied.

The requirements pin RapidOCR 1.2.3, the version used by the working installation (later 1.4 releases exclude Python 3.13). This OCR is only for host speed status; Pokémon and battle decisions use RAM.

## Input access

The existing controller uses Linux `/dev/uinput` via evdev. The logged-in desktop user needs permission to create a virtual keyboard. Check `test -w /dev/uinput`. If unavailable, configure your distribution's uinput module and a narrowly scoped local-user udev rule. Do not run the toolkit as root or grant world-writable access. The installer intentionally makes no privileged system changes.

## Emulator settings (configure manually)

| Setting | Required working value |
|---|---|
| GDB stub | Enabled |
| GDB host/port | `127.0.0.1:24689` |
| Window layout | Single window; title and status bar visible |
| Normal/global speed | 100% |
| Per-title starting speed | Use global speed (`frame_limit\\use_global=true`) |
| Toggle Per-Application Speed | Ctrl+Z |
| Toggle Turbo Mode | Unbound |
| Restart Emulation | F6 |
| Optional save-state action | Ctrl+C — Save to Oldest Non-Quicksave Slot (optional, explicitly validated) |

The working INI also contains a legacy Toggle Alternate Speed binding; the toolkit validates **Toggle Per-Application Speed** by name. Do not substitute Turbo. The observed alternate limit is 500% and turbo limit 995%; those values are not instructions to start at those speeds. Start at global 100%. Automated modes switch speed only through their verified path and restore it on exit.

Do not assume settings in another Azahar installation are being read. Current discovery uses `~/.config/azahar-emu/qt-config.ini` and `~/.local/share/azahar-emu`; custom SD/NAND directories are obtained from that configuration. Flatpak/portable layouts may need a portability contribution.

| In-game control | Host keyboard |
|---|---|
| A / confirm | X |
| B / cancel / run | Z |
| X | D |
| Y | S |
| Directional pad | Arrow keys |
| Start | Enter |
| Select | Backspace |

Choose the correct Azahar input profile and leave it unchanged during a run. Controller-profile preflight is authoritative.

## Window and connection requirements

Keep one supported Pokémon game open in Azahar. The toolkit must identify the title and installed update before exposing its game-specific controls. Keep Azahar focused while a hunt runs; do not click another window or use the keyboard. STOP releases held keys. A changed focus/profile or uncertain game state stops automation.

Use one GDB owner. Close external debuggers and other toolkit instances before starting. If connection is refused, verify the stub and port and check whether a previous worker is still running; do not launch competing readers.

No ROM, save, executable, encryption key, emulator configuration or personal calibration file is distributed. Supply your own game installation. Back up important saves before a first supervised test. Automatic reset modes discard unsaved progress by design.
