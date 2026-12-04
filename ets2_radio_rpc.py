# **************************************************************************** #
#                                                                              #
#                                                         :::      ::::::::    #
#    ets2_radio_rpc.py                                  :+:      :+:    :+:    #
#                                                     +:+ +:+         +:+      #
#    By: yyaniv <yyaniv@student.42.fr>              +#+  +:+       +#+         #
#                                                 +#+#+#+#+#+   +#+            #
#    Created: 2026/12/01 23:58:10 by yyaniv            #+#    #+#              #
#    Updated: 2026/12/04 13:30:00 by yyaniv           ###   ########.fr        #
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
from ctypes import wintypes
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


def resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


# -------------------------------------------------------- native WinAPI tray --

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32
kernel32 = ctypes.windll.kernel32

# 64-bit safe argtypes / restypes
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.LoadImageW.restype = wintypes.HANDLE
user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
user32.LoadIconW.restype = wintypes.HICON
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT, wintypes.LPCWSTR]
user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.RegisterClassW.argtypes = [ctypes.c_void_p]
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
shell32.ExtractIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT]
shell32.ExtractIconW.restype = wintypes.HICON

WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20
WM_COMMAND = 0x0111
WM_DESTROY = 0x0002
WM_RBUTTONUP = 0x0205
WM_LBUTTONDBLCLK = 0x0203

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

MF_STRING = 0x00000000
MF_CHECKED = 0x00000008
MF_GRAYED = 0x00000001
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
IDI_APPLICATION = ctypes.cast(32512, wintypes.LPCWSTR)

ID_PAUSE = 1001
ID_AUTOSTART = 1002
ID_FOLDER = 1003
ID_QUIT = 1004


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeout", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HICON),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class NativeTray:
    def __init__(self, app_name, tooltip, worker):
        self.app_name = app_name
        self.worker = worker
        self.hinst = kernel32.GetModuleHandleW(None)
        self.hicon = self._load_icon()
        self._wndproc_ref = WNDPROC(self._wndproc)

        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = self.hinst
        wc.lpszClassName = app_name + "TrayClass"
        user32.RegisterClassW(ctypes.byref(wc))

        self.hwnd = user32.CreateWindowExW(
            0, wc.lpszClassName, app_name, 0,
            0, 0, 0, 0, None, None, self.hinst, None
        )

        self.nid = NOTIFYICONDATAW()
        self.nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        self.nid.hWnd = self.hwnd
        self.nid.uID = 1
        self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self.nid.uCallbackMessage = WM_TRAYICON
        self.nid.hIcon = self.hicon
        self.nid.szTip = tooltip[:127]
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self.nid))

    def _load_icon(self):
        # 1. If compiled with --icon, extract icon directly from the .exe
        if getattr(sys, "frozen", False):
            hicon = shell32.ExtractIconW(self.hinst, sys.executable, 0)
            if hicon and hicon != 1:
                return hicon
        # 2. Fallback to assets/icon.ico if present
        ico_path = resource_path(os.path.join("assets", "icon.ico"))
        if os.path.exists(ico_path):
            hicon = user32.LoadImageW(None, ico_path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if hicon:
                return hicon
        # 3. Default Windows app icon
        return user32.LoadIconW(None, IDI_APPLICATION)

    def update_tooltip(self, text):
        self.nid.uFlags = NIF_TIP
        self.nid.szTip = text[:127]
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self.nid))

    def _show_menu(self):
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, "ETS2 Radio RPC v" + __version__)
        user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, self.worker.now_playing[:64])
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)

        pause_flags = MF_STRING | (MF_CHECKED if self.worker.paused.is_set() else 0)
        user32.AppendMenuW(menu, pause_flags, ID_PAUSE, "Pause")

        auto_flags = MF_STRING | (MF_CHECKED if autostart_enabled() else 0)
        user32.AppendMenuW(menu, auto_flags, ID_AUTOSTART, "Start with Windows")

        user32.AppendMenuW(menu, MF_STRING, ID_FOLDER, "Open settings folder")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "Quit")

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON, pt.x, pt.y, 0, self.hwnd, None)
        user32.DestroyMenu(menu)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAYICON:
            event = lparam & 0xFFFF
            if event == WM_RBUTTONUP:
                self._show_menu()
            elif event == WM_LBUTTONDBLCLK:
                os.startfile(CONFIG_DIR)
            return 0
        elif msg == WM_COMMAND:
            cmd = wparam & 0xFFFF
            if cmd == ID_PAUSE:
                if self.worker.paused.is_set():
                    self.worker.paused.clear()
                else:
                    self.worker.paused.set()
            elif cmd == ID_AUTOSTART:
                try:
                    set_autostart(not autostart_enabled())
                except OSError as e:
                    log.warning("Could not change autostart: %s", e)
            elif cmd == ID_FOLDER:
                os.startfile(CONFIG_DIR)
            elif cmd == ID_QUIT:
                self.stop()
            return 0
        elif msg == WM_DESTROY:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self.nid))
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def stop(self):
        self.worker.stop_event.set()
        self.worker.join(timeout=3)
        user32.DestroyWindow(self.hwnd)

    def run(self):
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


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

    tray = None

    def on_change(text):
        if tray is not None:
            tray.update_tooltip("ETS2 Radio RPC - " + text)

    worker = Worker(cfg, on_change)
    tray = NativeTray(APP_ID_NAME, "ETS2 Radio RPC", worker)

    worker.start()
    tray.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())