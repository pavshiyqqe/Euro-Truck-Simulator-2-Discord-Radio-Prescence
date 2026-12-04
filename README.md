# ETS2 Radio Rich Presence

Shows the track that is playing on the **in-game radio** of Euro Truck Simulator 2
(and American Truck Simulator) as your **Discord status**: title, artist, album cover
and a countdown to the end of the track. Runs as a small tray app.

> The in-game radio is not exposed by the official telemetry SDK, so this tool works
> from the outside: the game keeps the mp3 it is playing open, the app notices which
> file that is, reads its tags and sends them to the local Discord client.
> It does not touch the game's memory or files.

## Install

1. Download `ets2-radio-rpc.exe` from the [latest release](../../releases/latest).
2. Run it. A note icon appears in the system tray (it may be under the `^` arrow;
   drag it onto the taskbar to keep it visible).
3. Start the game and play your local music. The Discord desktop app must be running.

Tray menu: current track, **Pause**, **Start with Windows**, **Open settings folder**, **Quit**.

Windows SmartScreen / antivirus may warn about an unsigned `.exe`. The release also
contains a SHA-256 checksum, and you can build the exe yourself (see below).

## Settings

Edit `%APPDATA%\ETS2RadioRPC\config.json` (tray menu -> Open settings folder),
then quit and start the app again.

| Key | Default | Meaning |
| --- | --- | --- |
| `client_id` | built-in | Discord application ID. Use your own from the [Developer Portal](https://discord.com/developers/applications) to change the name/icon. |
| `display_name` | `"ETS2 Radio"` | Text on the top line ("Playing ..."). Empty = name registered in the portal. |
| `games` | ETS2 + ATS | Process names to watch. |
| `extensions` | `[".mp3"]` | Music file types the game plays. |
| `poll_seconds` | `2` | How often to check the game's open files. |
| `cover_lookup` | `true` | Look up the cover on Deezer. |
| `show_remaining_time` | `true` | Countdown to the end of the track. |

Logs are in `%APPDATA%\ETS2RadioRPC\log.txt`.

## Privacy and network use

* Rich Presence talks to your local Discord client; this part uses no internet from the app.
* With `cover_lookup` on, the artist and title of each new track are sent to the public
  Deezer search API (one small request per track, results are cached). Discord itself
  downloads the cover image. Set `cover_lookup` to `false` to disable this.

## Build from source

```powershell
pip install -r requirements.txt pyinstaller
pyinstaller --onefile --noconsole --name ets2-radio-rpc ets2_radio_rpc.py
```

Or run without building: `python ets2_radio_rpc.py`.

Releases are built by GitHub Actions: push a tag such as `v0.1.0` and the workflow
attaches the exe and its checksum to a new release.

## Troubleshooting

* **Nothing shows up**: Discord desktop must be running, and activity sharing must be enabled
  in Discord's privacy settings. Check `log.txt`.
* **No cover**: Deezer has no match for that track; the status still works.
* **Old name still shown**: restart Discord completely (quit it from its tray icon).
* `unexpected keyword argument 'name'` in the log: run `pip install -U pypresence` or set `display_name` to `""`.

## License

Choose a license for your repository. Note that `mutagen` is GPL-licensed, so if you
distribute the built exe, a GPL-compatible license is the simplest option.
