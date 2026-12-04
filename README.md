# ETS2 Radio Rich Presence

Shows the track that is playing on the **in-game radio** of Euro Truck Simulator 2
(and American Truck Simulator) as your **Discord status**: title, artist, album cover
and a countdown to the end of the track. Runs as a small app in the Windows system tray.

> The in-game radio is not exposed by the official telemetry SDK, so this tool works
> from the outside: the game keeps the mp3 it is playing open, the app notices which
> file that is, reads its tags and sends them to the local Discord client.
> It does not touch the game's memory or files.

<img width="215" height="464" alt="image" src="https://github.com/user-attachments/assets/cf94bd47-71cc-4b87-b8b7-dfb06a2edbfa" />

## Requirements

* Windows 10 / 11
* Discord **desktop** app running (the web version does not support Rich Presence)
* Euro Truck Simulator 2 or American Truck Simulator, playing local mp3 files on the in-game radio

## Install

1. Download `ets2-radio-rpc.exe` from the [latest release](../../releases/latest).
2. Run it. A note icon appears in the system tray (it may be hidden under the `^` arrow;
   drag it onto the taskbar to keep it visible).
   <img width="45" height="42" alt="image" src="https://github.com/user-attachments/assets/a9a09e31-5e28-459c-a1e9-1d196af17412" />
3. Start the game and play your local music. The track shows up in your Discord status.

Windows SmartScreen or your antivirus may warn about an unsigned `.exe`. Each release also
contains a SHA-256 checksum (`ets2-radio-rpc.exe.sha256`) so you can verify the download,
and you can build the exe yourself (see below).

## Using it

Right-click the tray icon:

| Item | What it does |
| --- | --- |
| Current track | Shows what is detected right now (read-only) |
| **Pause** | Clears the Discord status until you unpause |
| **Start with Windows** | Adds or removes the app from your startup programs |
| **Open settings folder** | Opens `%APPDATA%\ETS2RadioRPC` |
| **Quit** | Clears the status and closes the app |

The app does nothing while the game is not running (it only checks for the game process
every few seconds).

To stop it, use **Quit** in the tray menu. If it ever hangs, end `ets2-radio-rpc.exe`
in Task Manager.

## Settings

Edit `%APPDATA%\ETS2RadioRPC\config.json` (tray menu -> Open settings folder),
then quit and start the app again.

| Key | Default | Meaning |
| --- | --- | --- |
| `client_id` | built-in | Discord application ID. Use your own from the [Developer Portal](https://discord.com/developers/applications) to change the name and icon. |
| `display_name` | `"ETS2 Radio"` | Text on the top line ("Playing ..."). Empty = the name registered in the portal. |
| `games` | ETS2 + ATS | Process names to watch. |
| `extensions` | `[".mp3"]` | Music file types the game plays. |
| `poll_seconds` | `2` | How often to check the game's open files (minimum 1). |
| `cover_lookup` | `true` | Look up the album cover on Deezer. |
| `show_remaining_time` | `true` | Countdown to the end of the track. |

Logs are in `%APPDATA%\ETS2RadioRPC\log.txt`.

## Privacy and network use

* Rich Presence talks to your local Discord client; this part uses no internet from the app.
* With `cover_lookup` on, the artist and title of each new track are sent to the public
  Deezer search API (one small request per track, results are cached in memory).
  Discord itself downloads the cover image. Set `cover_lookup` to `false` to disable this.
* Nothing else is collected or sent anywhere.

## Build from source

Requires Python 3.10+.

```powershell
pip install -r requirements.txt
python ets2_radio_rpc.py
```

To build the exe yourself:

```powershell
pip install pyinstaller
pyinstaller --onefile --noconsole --name ets2-radio-rpc --add-data "assets/icon.png;assets" ets2_radio_rpc.py
```

The exe appears in `dist/`.

### Custom tray icon

The tray icon is `assets/icon.png`. Replace it with your own image (square, transparent
background, simple shape; it is shown very small) and rebuild. If the file is missing,
the app falls back to a built-in drawn icon; in that case remove `--add-data` from the
build command.

## Releases

Releases are built by GitHub Actions. Pushing a version tag builds the exe on a Windows
runner and attaches it, together with its checksum, to a new release:

```powershell
git tag v0.1.0
git push origin v0.1.0
```

Keep `__version__` in `ets2_radio_rpc.py` in sync with the tag.

## Troubleshooting

* **Nothing shows up**: the Discord desktop app must be running and activity sharing must be
  enabled in Discord's privacy settings. Check `log.txt`.
* **No cover**: Deezer has no match for that track; the status still works.
* **Old name still shown**: fully quit Discord (from its tray icon) and start it again.
* **`unexpected keyword argument 'name'` in the log**: update the library with
  `pip install -U pypresence`, or set `display_name` to `""`.
* **Tray icon is missing**: look under the `^` arrow in the taskbar.

## How it works

The game keeps the mp3 file it is playing open. Every `poll_seconds` the app lists the open
files of the game process (`psutil`), picks the music file, reads title, artist and length
from its tags (`mutagen`, with a fallback to `Artist - Title` in the file name), optionally
looks up a cover, and sends the result to Discord through the local IPC pipe (`pypresence`).

## License

Add a `LICENSE` file to the repository. Note that `mutagen` is GPL-licensed, so if you
distribute the built exe, a GPL-compatible license is the simplest option.
