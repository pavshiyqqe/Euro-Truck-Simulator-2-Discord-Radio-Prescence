# **************************************************************************** #
#                                                                              #
#                                                         :::      ::::::::    #
#    ets2_radio_rpc.py                                  :+:      :+:    :+:    #
#                                                     +:+ +:+         +:+      #
#    By: yyaniv <yyaniv@student.42.fr>              +#+  +:+       +#+         #
#                                                 +#+#+#+#+#+   +#+            #
#    Created: 2026/12/01 23:58:10 by yyaniv            #+#    #+#              #
#    Updated: 2026/12/04 12:47:29 by yyaniv           ###   ########.fr        #
#                                                                              #
# **************************************************************************** #

import ctypes
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from logging.handlers import RotatingFileHandler

import psutil
from mutagen import File as MutagenFile
from pypresence import Presence

__version__ = "0.1.0"

APP_ID_NAME = "ETS2RadioRPC"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP_ID_NAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

DEFAULT_CONFIG = {
    # Discord application ID (create your own at discord.com/developers/applications)
    "client_id": "1578364127213129758",
    # Text shown on the top line of the status ("Playing <display_name>").
    # Leave empty to use the application name registered in the Discord portal.
    "display_name": "ETS2 Radio",
    # Game processes to watch
    "games": ["eurotrucks2.exe", "amtrucks.exe"],
    # File extensions of the music files the game plays
    "extensions": [".mp3"],
    # How often (seconds) to check which file the game has open
    "poll_seconds": 2,
    # Look up the album cover on Deezer (sends artist and title to api.deezer.com)
    "cover_lookup": True,
    # Show a countdown to the end of the track
    "show_remaining_time": True,
}

log = logging.getLogger(APP_ID_NAME)


# ----------------------------------------------------------------- helpers --

def setup_logging():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    handler = RotatingFileHandler(
        os.path.join(CONFIG_DIR, "log.txt"), maxBytes=200_000, backupCount=1, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def load_config():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8-sig") as f:
                cfg.update(json.load(f))
        except Exception as e:
            log.error("Could not read config, using defaults: %s", e)
    else:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2, ensure_ascii=False)
    try:
        cfg["poll_seconds"] = max(1.0, float(cfg["poll_seconds"]))
    except (TypeError, ValueError):
        cfg["poll_seconds"] = DEFAULT_CONFIG["poll_seconds"]
    return cfg


def clip(text):
    """Discord wants 2-128 characters for text fields."""
    text = (text or "").strip()[:128]
    return text.ljust(2)


def find_game(names):
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() in names:
            return p
    return None


def current_track(proc, last, exts):
    """Path of the music file the game currently has open (or `last` on a transient error)."""
    try:
        paths = [f.path for f in proc.open_files() if f.path.lower().endswith(exts)]
    except psutil.Error:
        return last
    if not paths:
        return None
    if len(paths) > 1 and last in paths:
        # two files can be open at a track transition: pick the new one
        paths = [p for p in paths if p != last]
    return paths[0]


def track_info(path):
    title = artist = length = None
    try:
        f = MutagenFile(path, easy=True)
        if f is not None:
            title = (f.get("title") or [None])[0]
            artist = (f.get("artist") or [None])[0]
            length = f.info.length
    except Exception:
        pass
    if not title:
        # fallback: parse "Artist - Title" from the file name
        name = os.path.splitext(os.path.basename(path))[0]
        parts = re.split(r"\s[\u2013\u2014-]\s", name, maxsplit=1)
        if len(parts) == 2:
            artist = artist or parts[0]
            title = parts[1]
        else:
            title = name
    return title, artist, length


def find_cover(artist, title, cache):
    """Album cover URL from the public Deezer search API (cached per track)."""
    key = (artist or "", title)
    if key in cache:
        return cache[key]
    clean = lambda s: (s or "").replace('"', "")
    queries = []
    if artist:
        queries.append('artist:"%s" track:"%s"' % (clean(artist), clean(title)))
    queries.append(("%s %s" % (artist or "", title)).strip())
    cover = None
    for q in queries:
        try:
            req = urllib.request.Request(
                "https://api.deezer.com/search?limit=1&q=" + urllib.parse.quote(q),
                headers={"User-Agent": "ets2-radio-rpc/" + __version__},
            )
            with urllib.request.urlopen(req, timeout=4) as r:
                data = json.load(r).get("data") or []
            if data:
                cover = (data[0].get("album") or {}).get("cover_big")
                if cover:
                    break
        except Exception as e:
            log.info("Cover lookup failed: %s", e)
    if len(cache) > 500:
        cache.clear()
    cache[key] = cover
    return cover

# track_info fix

def fix_encoding(text):
    if not text:
        return text
    if all(ord(c) < 256 for c in text):
        raw = text.encode("latin1")
        for enc in ("utf-8", "cp1251"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                pass
    return text


def track_info(path):
    title = artist = length = None
    try:
        f = MutagenFile(path, easy=True)
        if f is not None:
            title = fix_encoding((f.get("title") or [None])[0])
            artist = fix_encoding((f.get("artist") or [None])[0])
            length = f.info.length
    except Exception:
        pass
    if not title:
        name = os.path.splitext(os.path.basename(path))[0]
        parts = re.split(r"\s[\u2013\u2014-]\s", name, maxsplit=1)
        if len(parts) == 2:
            artist = artist or parts[0]
            title = parts[1]
        else:
            title = name
    return title, artist, length







# ------------------------------------------------------------------ worker --

class Worker(threading.Thread):
    def __init__(self, cfg, on_change=None):
        super().__init__(daemon=True, name="radio-worker")
        self.cfg = cfg
        self.on_change = on_change
        self.stop_event = threading.Event()
        self.paused = threading.Event()
        self.now_playing = "Waiting for the game..."
        self.rpc = None
        self._covers = {}
        self._last_error = None

    def set_status(self, text):
        self.now_playing = text
        if self.on_change:
            try:
                self.on_change(text)
            except Exception:
                pass

    def _connect(self):
        if self.rpc is None:
            rpc = Presence(self.cfg["client_id"])
            rpc.connect()
            self.rpc = rpc
            self._last_error = None
            log.info("Connected to Discord")

    def _drop(self):
        if self.rpc is not None:
            try:
                self.rpc.close()
            except Exception:
                pass
            self.rpc = None

    def _update(self, data):
        name = self.cfg.get("display_name")
        if name:
            try:
                self.rpc.update(name=name, **data)
                return
            except TypeError:
                log.warning(
                    "This pypresence version does not support 'name'. "
                    "Run: pip install -U pypresence (or leave display_name empty)."
                )
                self.cfg["display_name"] = ""
        self.rpc.update(**data)

    def _show(self, path):
        title, artist, length = track_info(path)
        now = int(time.time())
        data = {
            "details": clip(title),
            "state": clip(artist or "ETS2 Radio"),
            "start": now,
        }
        if length and self.cfg.get("show_remaining_time"):
            data["end"] = now + int(length)
        label = (artist + " - " + title) if artist else title
        if self.cfg.get("cover_lookup"):
            cover = find_cover(artist, title, self._covers)
            if cover:
                data["large_image"] = cover
                data["large_text"] = clip(label)
        self._connect()
        self._update(data)
        log.info("Now playing: %s", label)
        self.set_status(label)

    def _clear(self):
        if self.rpc is not None:
            try:
                self.rpc.clear()
            except Exception:
                self._drop()

    def run(self):
        proc = None
        last = None
        exts = tuple(e.lower() for e in self.cfg["extensions"])
        games = {g.lower() for g in self.cfg["games"]}
        while not self.stop_event.is_set():
            wait = self.cfg["poll_seconds"]
            try:
                if self.paused.is_set():
                    if last is not None:
                        last = None
                        self._clear()
                    self.set_status("Paused")
                    self.stop_event.wait(1)
                    continue

                if proc is None or not proc.is_running():
                    proc = find_game(games)
                    if proc is None:
                        wait = 5  # game not running: check rarely
                path = current_track(proc, last, exts) if proc else None

                if path != last:
                    last = path
                    if path:
                        self._show(path)
                    else:
                        self._clear()
                        self.set_status("Nothing playing" if proc else "Waiting for the game...")
            except Exception as e:
                msg = str(e)
                if msg != self._last_error:
                    log.warning("Error: %s", msg)
                    self._last_error = msg
                self._drop()
                last = None  # retry on the next loop
                wait = 5
            self.stop_event.wait(wait)

        self._clear()
        self._drop()


# ----------------------------------------------------------- windows bits --

def already_running():
    """Single-instance guard (named mutex)."""
    global _MUTEX
    kernel32 = ctypes.windll.kernel32
    _MUTEX = kernel32.CreateMutexW(None, False, "Local\\" + APP_ID_NAME)
    return kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS


def autostart_command():
    if getattr(sys, "frozen", False):
        return '"' + sys.executable + '"'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return '"' + pyw + '" "' + os.path.abspath(__file__) + '"'


def autostart_enabled():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, APP_ID_NAME)
            return True
    except OSError:
        return False


def resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)

def set_autostart(enabled):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, APP_ID_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(key, APP_ID_NAME)
            except FileNotFoundError:
                pass


# -------------------------------------------------------------------- main --

def main():
    if sys.platform != "win32":
        print("ets2-radio-rpc supports Windows only.")
        return 1
    if already_running():
        return 0

    setup_logging()
    cfg = load_config()
    log.info("Starting v%s", __version__)

    import pystray
    from PIL import Image, ImageDraw

    def make_icon_image():
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((2, 2, 62, 62), fill=(88, 101, 242, 255))
        d.ellipse((17, 38, 33, 52), fill="white")      # note head
        d.rectangle((30, 14, 34, 45), fill="white")    # stem
        d.polygon([(34, 14), (48, 20), (48, 28), (34, 22)], fill="white")  # flag
        return img

    icon = None

    def on_change(text):
        if icon is not None:
            icon.title = ("ETS2 Radio RPC - " + text)[:120]
            icon.update_menu()

    worker = Worker(cfg, on_change)

    def toggle_pause(_icon, _item):
        if worker.paused.is_set():
            worker.paused.clear()
        else:
            worker.paused.set()
        _icon.update_menu()

    def toggle_autostart(_icon, _item):
        try:
            set_autostart(not autostart_enabled())
        except OSError as e:
            log.warning("Could not change autostart: %s", e)

    def open_folder(_icon, _item):
        os.startfile(CONFIG_DIR)

    def quit_app(_icon, _item):
        worker.stop_event.set()
        worker.join(timeout=3)
        _icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("ETS2 Radio RPC v" + __version__, None, enabled=False),
        pystray.MenuItem(lambda item: worker.now_playing, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Pause", toggle_pause, checked=lambda item: worker.paused.is_set()),
        pystray.MenuItem("Start with Windows", toggle_autostart, checked=lambda item: autostart_enabled()),
        pystray.MenuItem("Open settings folder", open_folder),
        pystray.MenuItem("Quit", quit_app),
    )
    try:
        tray_image = Image.open(resource_path(os.path.join("assets", "icon.png")))
    except Exception:
        tray_image = make_icon_image()
    icon = pystray.Icon(APP_ID_NAME, tray_image, "ETS2 Radio RPC", menu)

    worker.start()
    icon.run()

    
    return 0


if __name__ == "__main__":
    sys.exit(main())
