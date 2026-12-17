#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Pendrive Linux. Developed with AI assistance (Claude); see README.md.
#
# This file is part of PendriveLinux Image Writer.
# It is free software: you can redistribute it and/or modify it under the terms of the GNU General Public
# License as published by the Free Software Foundation, either version 2 of the License, or any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the
# implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License
# for more details. You should have received a copy of it along with this program (LICENSE); if not, see
# <https://www.gnu.org/licenses/>.
"""PendriveLinux Image Writer: select an image (.img/.iso, compressed or not), select the USB drive, write.
Windows, macOS and Linux.

  plx_installer                     the window
  plx_installer --list              the drives it would offer, as JSON
  plx_installer --info IMAGE        what it knows about an image, as JSON
  plx_installer --helper ...        the part that writes (see plxwriter.helper_main); needs administrator rights
"""
import glob
import json
import math
import os
import queue
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import plxwriter as W

HOME_URL = "https://pendrivelinux.com/os/"                  # PendriveLinux OS
PAGE_URL = "https://pendrivelinux.com/image-writer/"        # this program's own page: downloads, help, new versions


def resource(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets", name)


def self_command():
    """How to start this program again (frozen app, or python + this script)."""
    if getattr(sys, "frozen", False):
        return [os.path.abspath(sys.executable)]
    return [os.path.abspath(sys.executable), os.path.abspath(__file__)]


def is_admin():
    if W.IS_WIN:
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return os.geteuid() == 0


def applescript_admin(cmd):
    """An AppleScript line that runs CMD (a list) as root after macOS asks for the password."""
    sh = " ".join(shlex.quote(c) for c in cmd)
    esc = sh.replace("\\", "\\\\").replace('"', '\\"')
    return ('do shell script "%s" with prompt "%s needs your password to write to the USB drive." '
            'with administrator privileges' % (esc, W.APP))


# ---------------------------------------------------------------------------------------------- one write
class Job:
    """One write. Runs in this process when it already has administrator rights (Windows always: the program
    asks for them when it starts), otherwise through pkexec (Linux) or osascript (macOS). Everything it learns
    goes into the queue as tuples: ("stage", text), ("progress", phase, done, total), ("done", result),
    ("error", text), ("cancelled", text)."""

    def __init__(self, image, drive_id, verify, q, expect=None):
        self.expect = expect                 # (algo, hex) the user pasted, or None
        self.image, self.drive_id, self.verify, self.q = image, drive_id, verify, q
        self.tmp = tempfile.mkdtemp(prefix="plx-image-writer-")          # private (0700): progress and cancel files
        self.cancel_file = os.path.join(self.tmp, "cancel")
        self.progress_file = os.path.join(self.tmp, "progress")
        self.stop = False
        self.ended = False

    def helper_args(self, progress):
        return (["--helper", "--image", os.path.abspath(self.image), "--drive", self.drive_id,
                 "--progress", progress, "--cancel", self.cancel_file] + ([] if self.verify else ["--no-verify"])
                + (["--expect", "%s:%s" % self.expect] if self.expect else []))

    def start(self):
        if is_admin():
            target = self._in_process
        elif W.IS_LINUX:
            target = self._linux
        elif W.IS_MAC:
            target = self._mac
        else:
            self._end("error", "The installer needs administrator rights. Start it again with "
                               "right-click > Run as administrator.")
            return
        threading.Thread(target=target, daemon=True).start()

    def cancel(self):
        self.stop = True
        try:
            open(self.cancel_file, "w").close()
        except OSError:
            pass

    def _end(self, kind, value):
        if not self.ended:
            self.ended = True
            self.q.put((kind, value))
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _line(self, line):
        parts = line.rstrip("\n").split("\t")
        kind = parts[0]
        if kind == "progress" and len(parts) == 4:
            self.q.put(("progress", parts[1], int(parts[2]), int(parts[3])))
        elif kind == "stage" and len(parts) > 1:
            self.q.put(("stage", parts[1]))
        elif kind == "done":
            self._end("done", json.loads(parts[1]) if len(parts) > 1 else {})
        elif kind in ("error", "cancelled"):
            self._end(kind, parts[1] if len(parts) > 1 else "Something went wrong.")

    def _in_process(self):
        try:
            res = W.write_image(self.image, self.drive_id, self.verify, lambda *a: self.q.put(a), lambda: self.stop,
                                self.expect)
            self._end("done", res)
        except W.Cancelled as e:
            self._end("cancelled", str(e))
        except W.WriteError as e:
            self._end("error", str(e))
        except Exception as e:
            self._end("error", "Unexpected error: %s: %s" % (type(e).__name__, e))

    def _linux(self):
        pkexec = shutil.which("pkexec")
        if not pkexec:
            self._end("error", "This system has no password prompt for programs (pkexec). "
                               "Start the installer from a terminal with: sudo " + " ".join(map(shlex.quote, self_command())))
            return
        try:
            p = subprocess.Popen([pkexec] + self_command() + self.helper_args("-"), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        except OSError as e:
            self._end("error", "Couldn't start the writer: %s" % e)
            return
        for line in p.stdout:
            self._line(line)
        err = p.stderr.read()
        rc = p.wait()
        if rc in (126, 127) and not self.ended:
            self._end("error", "Nothing was written: the password wasn't given." if rc == 126 else
                               "Nothing was written: this account isn't allowed to (it needs to be an administrator).")
        self._end("error", "The writer stopped unexpectedly. %s" % err.strip()[-300:])

    def _mac(self):
        open(self.progress_file, "w").close()          # ours; root only appends to it
        script = applescript_admin(self_command() + self.helper_args(self.progress_file))
        done = threading.Event()
        result = {}

        def ask():
            r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
            result["rc"], result["err"] = r.returncode, r.stderr
            done.set()
        threading.Thread(target=ask, daemon=True).start()
        pos = 0
        while True:
            finished = done.wait(0.2)
            try:
                with open(self.progress_file, encoding="utf-8", errors="replace") as f:
                    f.seek(pos)
                    data = f.read()
                cut = data.rfind("\n") + 1                    # whole lines only
                for line in data[:cut].splitlines():
                    self._line(line)
                pos += len(data[:cut].encode("utf-8"))
            except OSError:
                pass
            if finished:
                break
        if "-128" in result.get("err", ""):
            self._end("error", "Nothing was written: the password wasn't given.")
        self._end("error", "The writer stopped unexpectedly. %s" % result.get("err", "").strip()[-300:])


# ---------------------------------------------------------------------------------------------- settings
# The breathing dot: the same "busy" dot as Universal USB Installer and YUMI. It grows and brightens, then shrinks
# and fades, on a sine wave. Drawn anti-aliased by hand (sub-pixel coverage), so it needs nothing but Tkinter.
BREATH_FRAMES = 30
_breath_cache = {}


def breath_frames(size, supersample=6, frames=BREATH_FRAMES, min_r=0.14, max_r=0.34):
    if size in _breath_cache:
        return _breath_cache[size]
    ss, total = size * supersample, supersample * supersample
    c = ss / 2
    dist2 = [(i, j, ((i + 0.5) - c) ** 2 + ((j + 0.5) - c) ** 2) for j in range(ss) for i in range(ss)]
    out = []
    for f in range(frames):
        t = (math.sin(2 * math.pi * f / frames) + 1) / 2
        r2 = (size * (min_r + (max_r - min_r) * t) * supersample) ** 2
        counts = {}
        for i, j, d2 in dist2:
            if d2 <= r2:
                k = (i // supersample, j // supersample)
                counts[k] = counts.get(k, 0) + 1
        cov = [[0.0] * size for _ in range(size)]
        for (x, y), n in counts.items():
            cov[y][x] = min(1.0, n / total * t)
        out.append(cov)
    _breath_cache[size] = out
    return out


def blend_rows(cov, fg, bg):
    """Coverage grid -> rows of #rrggbb, blending fg over bg."""
    f = [int(fg[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(bg[i:i + 2], 16) for i in (1, 3, 5)]
    return [" ".join("#%02x%02x%02x" % tuple(round(b[k] + (f[k] - b[k]) * t) for k in range(3)) for t in row)
            for row in cov]


def settings_path():
    """A tiny JSON file for "Don't show this again" and the theme; per user."""
    if W.IS_WIN:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "PendriveLinux Image Writer", "settings.json")
    if W.IS_MAC:
        return os.path.expanduser("~/Library/Application Support/PendriveLinux Image Writer/settings.json")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "pendrivelinux-image-writer", "settings.json")


def load_settings():
    try:
        with open(settings_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings(data):
    path = settings_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except OSError:
        pass                            # only a convenience: the disclaimer shows again, the theme resets


def pad_pct(n):
    """'7%' as '  7%' with figure spaces (as wide as a digit), so a growing percentage doesn't shift what follows it."""
    return str(int(n)).rjust(3, "\u2007") + "%"


def short_name(name, limit=46):
    """Long file names: keep the start and the end, which is where the version is."""
    return name if len(name) <= limit else name[: limit - 19] + "…" + name[-18:]


# ---------------------------------------------------------------------------------------------- the look
# Two palettes, the same on Windows, macOS and Linux. Light is the original look. Dark is the PendriveLinux
# site's: navy background, navy panels, pale text, gold accents. Every text colour is at least 4.5:1 against
# what it sits on (WCAG AA); disabled buttons are exempt but stay readable.
#   field      input boxes (drive list, paste box)    on_amber / on_danger   text on the gold / red buttons
#   danger*    the "Erase and Write" button           red                    error and warning text
#   card_muted small text inside the red "Erase this drive?" card
#   track      the progress bar's empty part          sel                    selected text, highlighted list row
LIGHT = {"bg": "#ffffff", "text": "#18181b", "muted": "#71717a", "line": "#e4e4e7", "soft": "#f4f4f5",
         "field": "#ffffff", "amber": "#fbb01a", "amber_hover": "#f5a10a", "amber_down": "#e69200",
         "on_amber": "#18181b", "amber_text": "#b45309", "off": "#eeeef0", "off_text": "#a1a1aa", "track": "#eeeef0",
         "danger": "#c62828", "danger_hover": "#a91f1f", "danger_down": "#8e1a1a", "on_danger": "#ffffff",
         "red": "#c62828", "red_soft": "#fdf2f2", "red_line": "#f5c2c2", "card_muted": "#52525b",
         "green": "#15803d", "link": "#2563eb", "focus": "#93c5fd", "sel": "#cfe3fa"}
DARK = {"bg": "#071d39", "text": "#e5edf6", "muted": "#9fb3c8", "line": "#24446c", "soft": "#102b4d",
        "field": "#102b4d", "amber": "#efbd39", "amber_hover": "#f6cc5c", "amber_down": "#dca52a",
        "on_amber": "#071d39", "amber_text": "#efbd39", "off": "#1a3556", "off_text": "#8197b3", "track": "#24446c",
        "danger": "#c62828", "danger_hover": "#a91f1f", "danger_down": "#8e1a1a", "on_danger": "#ffffff",
        "red": "#ff8a8a", "red_soft": "#3a1420", "red_line": "#a8404c", "card_muted": "#c3cfdc",
        "green": "#4ade80", "link": "#7cb7ff", "focus": "#5b9cf0", "sel": "#2a5788"}
PALETTES = {"light": LIGHT, "dark": DARK}
# Plain widgets are switched between themes by colour: each of these has its own value in each palette, so a
# colour on screen tells which one it is. The other keys belong to widgets that repaint themselves.
REMAP = ("bg", "text", "muted", "line", "soft", "amber_text", "off", "off_text", "red", "red_soft", "red_line",
         "card_muted", "green", "link", "focus", "sel")
THEMES = ("system", "light", "dark")           # the choice in the window; "system" follows the computer's setting
C = dict(LIGHT)                                # the palette in use (changed in place when the theme changes)


def _quiet(cmd):
    """Output of a small desktop command, or "" (missing, slow or failing). A PyInstaller build points
    LD_LIBRARY_PATH at its own libraries; the system's commands need the original."""
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if orig is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = orig
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=2, env=env,
                              stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""


def _kde_dark(path):
    """KDE: is the window background of the colour scheme in kdeglobals dark?"""
    try:
        section = None
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line.startswith("["):
                    section = line
                elif section == "[Colors:Window]" and line.startswith("BackgroundNormal="):
                    r, g, b = [int(x) for x in line.split("=", 1)[1].split(",")[:3]]
                    return (0.2126 * r + 0.7152 * g + 0.0722 * b) < 128
    except (OSError, ValueError):
        pass
    return None


def system_theme():
    """The computer's light/dark setting: "dark" or "light".
    Windows: Settings > Personalization > Colors > "Choose your app mode". macOS: Appearance.
    Linux: the desktop portal's color-scheme (GNOME 42+, KDE Plasma 5.24+, others), then GNOME's settings,
    then KDE's colour scheme, then a GTK theme named "...-dark"."""
    if W.IS_WIN:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
                return "light" if winreg.QueryValueEx(k, "AppsUseLightTheme")[0] else "dark"
        except (OSError, ImportError):
            return "light"
    if W.IS_MAC:
        return "dark" if _quiet(["defaults", "read", "-g", "AppleInterfaceStyle"]).lower() == "dark" else "light"
    out = _quiet(["gdbus", "call", "--session", "--timeout", "1", "--dest", "org.freedesktop.portal.Desktop",
                  "--object-path", "/org/freedesktop/portal/desktop", "--method",
                  "org.freedesktop.portal.Settings.Read", "org.freedesktop.appearance", "color-scheme"])
    if "uint32 1" in out:
        return "dark"
    if "uint32 2" in out:
        return "light"
    kde = _kde_dark(os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "kdeglobals"))
    if kde is not None and "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper():
        return "dark" if kde else "light"
    if ":dark" in os.environ.get("GTK_THEME", "").lower():
        return "dark"
    scheme = _quiet(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"])
    if "prefer-dark" in scheme:
        return "dark"
    if "prefer-light" in scheme:
        return "light"
    if scheme:                                   # GNOME-like, no preference: a GTK theme named "...-dark"?
        gtk = _quiet(["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"])
        return "dark" if "dark" in gtk.lower() else "light"
    if kde is not None:
        return "dark" if kde else "light"
    return "light"


def theme_choice(settings):
    t = settings.get("theme")
    return t if t in THEMES else "system"


def resolve_theme(choice, system=None):
    """The palette to use for a choice: light, dark, or (system) whatever the computer is set to."""
    if choice in PALETTES:
        return choice
    return system or system_theme()


# ---------------------------------------------------------------------------------------------- the window


def gui(selftest=False):
    import tkinter as tk
    import tkinter.font as tkfont
    import webbrowser
    from tkinter import filedialog, messagebox, ttk

    if W.IS_WIN:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)        # sharp text on high-DPI screens
        except Exception:
            pass
    root = tk.Tk(className="PendriveLinux-Image-Writer")
    root.title(W.APP)
    # The theme: Light, Dark, or System (follows the computer, also while running). Chosen in the footer.
    theme = {"choice": theme_choice(load_settings())}
    theme["name"] = resolve_theme(theme["choice"])
    C.clear()
    C.update(PALETTES[theme["name"]])
    root.configure(bg=C["bg"])
    root.resizable(False, False)

    base = tkfont.nametofont("TkDefaultFont")
    size = base.cget("size") if base.cget("size") > 0 else 10
    def font(scale=1.0, weight="normal", underline=False):
        f = base.copy()
        f.configure(size=max(8, round(size * scale)), weight=weight, underline=underline)
        return f
    F = {"title": font(1.45, "bold"), "head": font(1.1, "bold"), "body": font(), "small": font(0.92),
         "button": font(1.0, "bold"), "big": font(1.15, "bold"), "link": font(0.92, underline=True)}

    try:
        hi = not W.IS_MAC and root.winfo_fpixels("1i") >= 140   # high-DPI Windows/Linux: sharper pictures
    except Exception:
        hi = False

    def picture(name):
        for f in ((name + "@2x.png", name + ".png") if hi else (name + ".png",)):
            try:
                return tk.PhotoImage(file=resource(f))
            except tk.TclError:
                pass
        return None

    root._icon = picture("icon")
    if root._icon:
        root.iconphoto(True, root._icon)
    if W.IS_WIN:
        try:
            root.iconbitmap(default=resource("icon.ico"))       # the taskbar uses this one on Windows
        except tk.TclError:
            pass

    style = ttk.Style(root)
    if not W.IS_MAC and "clam" in style.theme_names():
        style.theme_use("clam")                                  # plain and flat on Windows and Linux
    style.configure("TCombobox", padding=6)
    # ttk parts: the drive list, the license's scroll bar, and (Linux) the message boxes and file dialog.
    # Light keeps ttk's own colours; dark sets these. What they were is kept so switching back restores them.
    ttk_dark = {
        ".": {"background": "bg", "foreground": "text", "fieldbackground": "field", "troughcolor": "bg",
              "bordercolor": "line", "lightcolor": "soft", "darkcolor": "soft", "selectbackground": "sel",
              "selectforeground": "text", "insertcolor": "text"},
        "TButton": {"background": "soft", "foreground": "text", "bordercolor": "line"},
        "TScrollbar": {"background": "soft", "troughcolor": "bg", "bordercolor": "line", "arrowcolor": "text",
                       "lightcolor": "soft", "darkcolor": "soft"},
        "TEntry": {"fieldbackground": "field", "foreground": "text"},
        "TCombobox": {"background": "soft", "foreground": "text", "arrowcolor": "text", "bordercolor": "line",
                      "lightcolor": "field", "darkcolor": "field"},
    }
    ttk_dark_map = {"TButton": {"background": [("pressed", "line"), ("active", "line")]},
                    "TScrollbar": {"background": [("pressed", "line"), ("active", "line")]},
                    "TCombobox": {"background": [("pressed", "line"), ("active", "line")]}}
    unset = {"arrowcolor": "#000000", "insertcolor": "#000000", "fieldbackground": "#ffffff"}   # clam's built-in
    ttk_light = {n: {o: style.lookup(n, o) or unset.get(o, "") for o in opts} for n, opts in ttk_dark.items()}
    ttk_light_map = {n: {o: style.map(n, query_opt=o) for o in opts} for n, opts in ttk_dark_map.items()}

    def style_ttk():
        if not W.IS_MAC:                   # macOS: Aqua draws these itself, light or dark (see titlebar)
            dark = theme["name"] == "dark"
            for n, opts in ttk_dark.items():
                style.configure(n, **{o: C[k] if dark else ttk_light[n][o] for o, k in opts.items() if dark or ttk_light[n][o]})
            for n, opts in ttk_dark_map.items():
                style.map(n, **{o: [(st, C[k]) for st, k in m] if dark else ttk_light_map[n][o] for o, m in opts.items()})
        # the drive list's own colours: the box, and the list that drops down
        style.map("TCombobox", fieldbackground=[("readonly", C["field"])], selectbackground=[("readonly", C["field"])],
                  selectforeground=[("readonly", C["text"])],
                  foreground=[("disabled", C["off_text"]), ("readonly", C["text"])])
        for o, k in (("background", "field"), ("foreground", "text"), ("selectBackground", "sel"),
                     ("selectForeground", "text")):
            root.option_add("*TCombobox*Listbox." + o, C[k])
    style_ttk()

    def titlebar(win):
        """The window's title bar in the theme: dark title bars on Windows 10/11, the Aqua appearance on macOS."""
        dark = theme["name"] == "dark"
        win.update_idletasks()                 # (Windows: the window exists only once shown)
        if W.IS_WIN:
            try:
                import ctypes
                hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
                on = ctypes.c_int(1 if dark else 0)
                for attr in (20, 19):          # DWMWA_USE_IMMERSIVE_DARK_MODE: 20, or 19 before Windows 10 20H1
                    if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), ctypes.sizeof(on)) == 0:
                        break
                ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x27)     # redraw the frame now
            except Exception:
                pass
        elif W.IS_MAC:
            try:
                root.tk.call("::tk::unsupported::MacWindowStyle", "appearance", win, "darkaqua" if dark else "aqua")
            except tk.TclError:
                pass

    # Switching themes while the window is open: each plain widget's colours are swapped for the same role's
    # colour in the new palette (see REMAP); widgets with a _theme dict name their roles; the drawn ones
    # (Button, Bar, Pulse) repaint themselves.
    COLOR_OPTIONS = ("background", "foreground", "highlightbackground", "highlightcolor", "activebackground",
                     "activeforeground", "selectcolor", "readonlybackground", "insertbackground", "selectbackground",
                     "selectforeground", "disabledforeground")

    def repaint(w, swap):
        roles = getattr(w, "_theme", {})
        for o in COLOR_OPTIONS:
            try:
                v = str(w.cget(o)).lower()
            except tk.TclError:
                continue
            new = C[roles[o]] if o in roles else swap.get(v)
            if new and new != v:
                w.configure(**{o: new})
        if hasattr(w, "retheme"):
            w.retheme()
        for child in w.winfo_children():
            repaint(child, swap)

    def apply_theme(name):
        if name == theme["name"] or name not in PALETTES:
            return
        old = dict(C)
        theme["name"] = name
        C.clear()
        C.update(PALETTES[name])
        style_ttk()
        repaint(root, {old[k].lower(): C[k] for k in REMAP})
        app = getattr(root, "app", None)
        if app:
            app.retheme()
        for w in [root] + [c for c in root.winfo_children() if isinstance(c, tk.Toplevel)]:
            titlebar(w)

    def choose_theme(choice):
        theme["choice"] = choice
        settings = load_settings()
        settings["theme"] = choice
        if not selftest:
            save_settings(settings)
        apply_theme(resolve_theme(choice, theme.get("system")))
        app = getattr(root, "app", None)
        if app:
            app.show_theme_choice()

    def watch_system():
        """While on System, look at the computer's setting every few seconds (in the background: on Linux it
        asks the desktop) and follow it."""
        found = theme.pop("found", None)
        if found:
            theme["system"] = found
            if theme["choice"] == "system":
                apply_theme(found)
        if theme["choice"] == "system" and not theme.get("asking"):
            theme["asking"] = True

            def ask():
                try:
                    theme["found"] = system_theme()
                finally:
                    theme["asking"] = False
            threading.Thread(target=ask, daemon=True).start()
        root.after(3000, watch_system)
    root.after(3000, watch_system)

    # ---------------------------------------------------------------- small building blocks
    class Button(tk.Label):
        """A flat button that looks the same everywhere (native buttons can't be coloured on macOS)."""
        KINDS = {"primary": ("amber", "amber_hover", "amber_down", "on_amber"),
                 "danger": ("danger", "danger_hover", "danger_down", "on_danger"),
                 "plain": ("soft", "line", "line", "text")}

        def __init__(self, parent, text, command, kind="plain", big=False):
            self.kind = kind
            self.colors = [C[k] for k in self.KINDS[kind]]
            self.command, self.enabled, self.inside = command, True, False
            tk.Label.__init__(self, parent, text=text, font=F["big"] if big else F["button"], bg=self.colors[0],
                              fg=self.colors[3], padx=22 if big else 14, pady=11 if big else 6, cursor="hand2",
                              takefocus=1, highlightthickness=2, highlightbackground=parent["bg"],
                              highlightcolor=C["focus"])
            self.bind("<Enter>", lambda e: self._hover(True))
            self.bind("<Leave>", lambda e: self._hover(False))
            self.bind("<ButtonPress-1>", lambda e: self.enabled and self.configure(bg=self.colors[2]))
            self.bind("<ButtonRelease-1>", self._release)
            for key in ("<Return>", "<KP_Enter>", "<space>"):
                self.bind(key, lambda e: self.invoke())

        def _hover(self, inside):
            self.inside = inside
            if self.enabled:
                self.configure(bg=self.colors[1] if inside else self.colors[0])

        def _release(self, e):
            if self.enabled:
                self.configure(bg=self.colors[1] if self.inside else self.colors[0])
                if self.inside:
                    self.invoke()

        def invoke(self):
            if self.enabled:
                self.command()

        def retheme(self):
            self.colors = [C[k] for k in self.KINDS[self.kind]]
            self.configure(highlightcolor=C["focus"])
            self.set(enabled=self.enabled)

        def set(self, enabled=None, text=None):
            if text is not None:
                self.configure(text=text)
            if enabled is not None:
                self.enabled = enabled
                self.configure(bg=self.colors[1 if self.inside else 0] if enabled else C["off"],
                               fg=self.colors[3] if enabled else C["off_text"],
                               cursor="hand2" if enabled else "arrow", takefocus=1 if enabled else 0)

    class Bar(tk.Canvas):
        """A thin amber progress bar."""
        def __init__(self, parent):
            tk.Canvas.__init__(self, parent, height=8, bg=C["bg"], highlightthickness=0, bd=0)
            self.frac = 0.0
            self.bind("<Configure>", lambda e: self.draw())

        def set(self, frac):
            self.frac = max(0.0, min(1.0, frac))
            self.draw()

        def retheme(self):
            self.draw()

        def draw(self):
            w = self.winfo_width()
            self.delete("all")
            self.create_rectangle(0, 0, w, 8, fill=C["track"], width=0)
            if self.frac > 0:
                self.create_rectangle(0, 0, max(4, w * self.frac), 8, fill=C["amber"], width=0)

    class Pulse(tk.Canvas):
        """The breathing dot. start()/stop(); blank and the same size when stopped, so nothing moves."""
        def __init__(self, parent, size=14):
            tk.Canvas.__init__(self, parent, width=size, height=size, bg=parent["bg"], highlightthickness=0, bd=0)
            self.size, self.job, self.i, self.item, self.frames = size, None, 0, None, None

        def start(self):
            if self.job:
                return
            if self.frames is None:
                self.frames = []
                for cov in breath_frames(self.size):
                    img = tk.PhotoImage(width=self.size, height=self.size)
                    img.put(" ".join("{%s}" % r for r in blend_rows(cov, C["amber"], C["bg"])))
                    self.frames.append(img)
            self.tick()

        def tick(self):
            if self.item is None:
                self.item = self.create_image(self.size / 2, self.size / 2, image=self.frames[0])
            self.itemconfigure(self.item, image=self.frames[self.i])
            self.i = (self.i + 1) % len(self.frames)
            self.job = self.after(35, self.tick)

        def stop(self):
            if self.job:
                self.after_cancel(self.job)
                self.job = None
            if self.item is not None:
                self.delete(self.item)
                self.item = None

        @property
        def running(self):
            return self.job is not None

        def retheme(self):                 # the frames are blended with the background: make them again
            self.frames = None
            if self.job:
                self.stop()
                self.start()

    def label(parent, text="", kind="body", color="text", **kw):
        return tk.Label(parent, text=text, font=F[kind], fg=C[color], bg=parent["bg"], anchor="w", justify="left", **kw)

    def link(parent, text, action):
        l = label(parent, text, "link", "link", cursor="hand2")
        l.bind("<Button-1>", lambda e: action())
        return l

    def show_license(parent):
        try:
            with open(resource("Copying.txt"), encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError as e:
            messagebox.showerror(W.APP, "Can't open the license: %s" % e, parent=parent)
            return
        win = tk.Toplevel(parent, bg=C["bg"])
        win.title("License")
        win.geometry("660x500")
        box = tk.Frame(win, bg=C["bg"])
        box.pack(fill="both", expand=True, padx=12, pady=(12, 0))
        bar = ttk.Scrollbar(box)
        bar.pack(side="right", fill="y")
        t = tk.Text(box, wrap="word", font=F["small"], fg=C["text"], bg=C["soft"], relief="flat", bd=0,
                    padx=12, pady=10, yscrollcommand=bar.set, insertbackground=C["text"],
                    selectbackground=C["sel"], selectforeground=C["text"], highlightthickness=0)
        t.insert("1.0", text)
        t.configure(state="disabled")
        t.pack(side="left", fill="both", expand=True)
        bar.configure(command=t.yview)
        Button(win, "Close", win.destroy).pack(pady=12)
        titlebar(win)
        win.transient(parent)
        win.grab_set()

    def center(win):
        titlebar(win)
        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        x = (win.winfo_screenwidth() - w) // 2
        y = max(20, (win.winfo_screenheight() - h) // 3)
        win.geometry("+%d+%d" % (x, y))

    # ---------------------------------------------------------------- 1. the disclaimer (like YUMI and UUI)
    def disclaimer(on_accept):
        settings = load_settings()
        if settings.get("disclaimer_dont_show_again") and not selftest:
            on_accept()
            return
        page = tk.Frame(root, bg=C["bg"], padx=28, pady=24)
        page.pack(fill="both", expand=True)
        label(page, "BEFORE YOU START", "small", "amber_text").pack(anchor="w")
        label(page, W.APP + " – Disclaimer", "title").pack(anchor="w", pady=(2, 12))
        label(page, "This tool is provided as-is, with no warranty of any kind. By continuing, you accept full "
                    "responsibility for any data loss or damage that may result from its use – including "
                    "accidentally wiping the wrong drive.\n\n"
                    "PendriveLinux Image Writer is free, open-source software under the GNU General Public "
                    "License (version 2 or later).", wraplength=430).pack(anchor="w")
        links = tk.Frame(page, bg=C["bg"])
        links.pack(anchor="w", pady=(10, 0))
        link(links, "View full license", lambda: show_license(root)).pack(side="left")
        label(links, "   \u00b7   Version %s   \u00b7   " % W.VERSION, "small", "muted").pack(side="left")
        link(links, "pendrivelinux.com/image-writer", lambda: webbrowser.open(PAGE_URL)).pack(side="left")
        dont = tk.BooleanVar(value=False)
        tk.Checkbutton(page, text="Don't show this again", variable=dont, font=F["small"], bg=C["bg"], fg=C["text"],
                       activebackground=C["bg"], activeforeground=C["text"], selectcolor=C["bg"], highlightthickness=0, bd=0,
                       anchor="w").pack(anchor="w", pady=(14, 0))
        row = tk.Frame(page, bg=C["bg"])
        row.pack(fill="x", pady=(22, 0))

        def accept():
            if dont.get() and not selftest:
                settings["disclaimer_dont_show_again"] = True
                save_settings(settings)
            page.destroy()
            on_accept()
        ok = Button(row, "Accept", accept, "primary")
        ok.pack(side="right")
        Button(row, "Cancel", root.destroy).pack(side="right", padx=(0, 8))
        ok.focus_set()
        root.bind("<Escape>", lambda e: root.destroy())
        center(root)
        if selftest:
            root.after(800, accept)

    # ---------------------------------------------------------------- 2. "Erase this drive?"
    def confirm_erase(d, image_name, warning=None):
        win = tk.Toplevel(root, bg=C["bg"], padx=26, pady=22)
        win.title("Erase this drive?")
        win.resizable(False, False)
        win.transient(root)
        answer = {"ok": False}
        label(win, "Everything on this drive will be erased", "head", "red").pack(anchor="w")
        card = tk.Frame(win, bg=C["red_soft"], highlightthickness=1, highlightbackground=C["red_line"], padx=14, pady=10)
        card.pack(fill="x", pady=(10, 12))
        label(card, d["name"], "big").pack(anchor="w")
        label(card, "%s  ·  %s" % (W.human(d["size"]), d["where"]), "small", "card_muted").pack(anchor="w", pady=(2, 0))
        if d.get("mounts") and ", ".join(d["mounts"]) != d["where"]:
            label(card, "In use as: " + ", ".join(d["mounts"][:3]), "small", "card_muted").pack(anchor="w")
        label(win, "Double-check that this is the right drive. Its files can't be recovered after writing.\n"
                   "Not sure? Unplug your other USB drives and try again.", wraplength=400).pack(anchor="w")
        if warning:
            label(win, warning, "body", "amber_text", wraplength=400).pack(anchor="w", pady=(8, 0))
        if d["size"] > 128e9:
            label(win, "This is a large drive (%s). Make sure it isn't a backup drive." % W.human(d["size"]),
                  "body", "amber_text", wraplength=400).pack(anchor="w", pady=(8, 0))
        sure = tk.BooleanVar(value=False)
        tk.Checkbutton(win, text="I've checked: erase this drive and write %s" % short_name(image_name, 34),
                       variable=sure, font=F["body"], bg=C["bg"], fg=C["text"], activebackground=C["bg"],
                       activeforeground=C["text"], selectcolor=C["bg"], highlightthickness=0, bd=0, anchor="w", wraplength=400, justify="left",
                       command=lambda: go.set(enabled=sure.get())).pack(anchor="w", pady=(14, 0))
        row = tk.Frame(win, bg=C["bg"])
        row.pack(fill="x", pady=(18, 0))

        def done(ok):
            answer["ok"] = ok
            win.grab_release()
            win.destroy()
        go = Button(row, "Erase and Write", lambda: done(True), "danger")
        go.set(enabled=False)
        go.pack(side="right")
        cancel = Button(row, "Cancel", lambda: done(False))
        cancel.pack(side="right", padx=(0, 8))
        win.bind("<Escape>", lambda e: done(False))
        win.protocol("WM_DELETE_WINDOW", lambda: done(False))
        titlebar(win)
        x = root.winfo_rootx() + (root.winfo_width() - win.winfo_reqwidth()) // 2
        y = root.winfo_rooty() + 40
        win.geometry("+%d+%d" % (max(0, x), max(0, y)))
        win.grab_set()
        cancel.focus_set()                   # the safe choice has the focus
        root.wait_window(win)
        return answer["ok"]

    # ---------------------------------------------------------------- the Checksum window
    class ChecksumWindow:
        """The image's checksums (with Copy), the published one if any, and a box to paste one from the
        download page. A pasted checksum is also checked again while writing."""
        def __init__(self, app):
            self.app = app
            app.sum_win = self
            w = self.win = tk.Toplevel(root, bg=C["bg"], padx=24, pady=20)
            w.title("Checksum")
            w.resizable(False, False)
            w.transient(root)
            label(w, "Checksum", "head").pack(anchor="w")
            label(w, short_name(app.info["name"], 60), "small", "muted").pack(anchor="w", pady=(2, 12))

            grid = tk.Frame(w, bg=C["bg"])
            grid.pack(fill="x")
            mono = tkfont.nametofont("TkFixedFont").copy()
            mono.configure(size=max(8, size - 1))
            self.vars = {}
            for r, algo in enumerate(W.ALGOS):
                label(grid, W.ALGO_NAMES[algo], "small", "muted").grid(row=r, column=0, sticky="w", padx=(0, 10), pady=2)
                v = tk.StringVar(value="")
                e = tk.Entry(grid, textvariable=v, font=mono, width=66, relief="flat", bd=0, readonlybackground=C["soft"],
                             fg=C["text"], state="readonly", highlightthickness=0, selectbackground=C["sel"],
                             selectforeground=C["text"])
                e.grid(row=r, column=1, sticky="we", ipady=3)
                Button(grid, "Copy", lambda v=v: self.copy(v.get())).grid(row=r, column=2, padx=(8, 0), pady=2)
                self.vars[algo] = v

            self.progress = tk.Frame(w, bg=C["bg"])
            self.progress.pack(anchor="w", pady=(8, 0))
            self.pulse = Pulse(self.progress, 12)
            self.pulse.pack(side="left", padx=(0, 6))
            self.progress_text = label(self.progress, "", "small", "muted")
            self.progress_text.pack(side="left")

            self.published = label(w, "", "body", wraplength=520)
            self.published.pack(anchor="w", pady=(10, 0))

            label(w, "Compare with a checksum from the download page (paste it here):", "body").pack(anchor="w", pady=(14, 4))
            self.paste = tk.StringVar(value=("%s" % app.expect[1]) if app.expect else "")
            entry = tk.Entry(w, textvariable=self.paste, font=mono, relief="flat", bd=4, fg=C["text"], bg=C["field"],
                             highlightthickness=1, highlightcolor=C["focus"], highlightbackground=C["line"],
                             insertbackground=C["text"], selectbackground=C["sel"], selectforeground=C["text"])
            entry._theme = {"background": "field"}
            entry.pack(fill="x", ipady=5)
            self.result = label(w, "", "body", wraplength=520)
            self.result.pack(anchor="w", pady=(6, 0))
            label(w, "SHA-256, SHA-512, SHA-1 or MD5: the length tells which. A pasted checksum is also checked "
                     "again while the image is written.", "small", "muted", wraplength=520).pack(anchor="w", pady=(6, 0))
            row = tk.Frame(w, bg=C["bg"])
            row.pack(fill="x", pady=(16, 0))
            Button(row, "Done", self.close, "primary").pack(side="right")
            self.paste.trace_add("write", lambda *a: self.refresh())
            w.bind("<Escape>", lambda e: self.close())
            w.protocol("WM_DELETE_WINDOW", self.close)
            app.start_hashing()
            self.refresh()
            titlebar(w)
            x = root.winfo_rootx() + (root.winfo_width() - w.winfo_reqwidth()) // 2
            w.geometry("+%d+%d" % (max(0, x), max(0, root.winfo_rooty() + 30)))
            w.grab_set()
            entry.focus_set()

        def copy(self, text):
            if text and not text.startswith("\u2026"):
                root.clipboard_clear()
                root.clipboard_append(text)

        def refresh(self):
            app = self.app
            got = app.cached()
            for algo, v in self.vars.items():
                if v.get() != (got[algo] if got else "\u2026"):     # unchanged on progress ticks: leave it alone
                    v.set(got[algo] if got else "\u2026")
            h = app.hashing
            if got:
                self.pulse.stop()
                self.progress.pack_forget()
            else:
                pct = " " + pad_pct(h["done"] * 100 // h["total"]) if h and h["total"] else ""
                if self.progress_text["text"] != "Calculating\u2026%s" % pct:
                    self.progress_text.configure(text="Calculating\u2026%s" % pct)
                if not self.pulse.running:
                    self.pulse.start()
            algo, want, src = app.published
            if want:
                name = os.path.basename(src)
                if not got:
                    self.published.configure(text="Published in %s (%s): checking\u2026" % (name, W.ALGO_NAMES[algo]), fg=C["muted"])
                elif got[algo] == want:
                    self.published.configure(text="\u2713 Matches the %s published in %s." % (W.ALGO_NAMES[algo], name), fg=C["green"])
                else:
                    self.published.configure(text="\u2717 Doesn't match the %s published in %s. Download the image again."
                                             % (W.ALGO_NAMES[algo], name), fg=C["red"])
            else:
                self.published.configure(text="No checksum file (like SHA256SUMS) was found next to the image.", fg=C["muted"])
            text = self.paste.get().strip()
            parsed = W.parse_checksum(text)
            if not text:
                self.result.configure(text="")
            elif not parsed:
                self.result.configure(text="That doesn't look like a checksum.", fg=C["amber_text"])
            elif not got:
                self.result.configure(text="%s entered: it's compared as soon as calculating finishes." % W.ALGO_NAMES[parsed[0]],
                                      fg=C["muted"])
            elif got[parsed[0]] == parsed[1]:
                self.result.configure(text="\u2713 Matches (%s). The file is exactly what was published." % W.ALGO_NAMES[parsed[0]],
                                      fg=C["green"])
            else:
                self.result.configure(text="\u2717 Doesn't match (%s). The file is damaged or not the one you meant: download "
                                           "it again. Writing stays blocked until it matches or you clear this box."
                                           % W.ALGO_NAMES[parsed[0]], fg=C["red"])

        def close(self):
            self.app.expect = W.parse_checksum(self.paste.get())
            self.pulse.stop()
            self.app.sum_win = None
            self.win.grab_release()
            self.win.destroy()
            self.app.update_state()

    # ---------------------------------------------------------------- 3. the main window
    class App:
        def __init__(self):
            self.image = self.info = self.job = self.speed = self.last = None
            self.drives, self.listing, self.closing, self.written = [], False, False, False
            self.q = queue.Queue()
            self.expect = None               # (algo, hex) pasted in the Checksum window
            self.published = (None, None, None)   # (algo, hex, file) found next to the image
            self.hashes = {}                 # (path, size, mtime) -> {algo: hex}: each file is read once
            self.hashing = None              # {"path", "stop", "done", "total"} while a check runs
            self.sum_win = None              # the Checksum window, when open
            self.badges = {k + t: picture(k + t) for t in ("", "-dark")
                           for k in ["badge-done"] + ["badge%d%s" % (n, s) for n in (1, 2, 3) for s in ("", "-dim")]}
            self.badge_step = 1

            page = tk.Frame(root, bg=C["bg"], padx=26, pady=22)
            page.pack(fill="both", expand=True)
            page.columnconfigure(1, weight=1)

            head = tk.Frame(page, bg=C["bg"])
            head.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 18))
            logo = picture("icon48")
            if logo:
                self.logo = logo
                tk.Label(head, image=logo, bg=C["bg"]).pack(side="left", padx=(0, 12))
            words = tk.Frame(head, bg=C["bg"])
            words.pack(side="left")
            label(words, W.APP, "title").pack(anchor="w")
            motto = tk.Frame(words, bg=C["bg"])
            motto.pack(anchor="w")
            label(motto, "Easy as ", "body", "muted").pack(side="left")
            label(motto, "1, 2, 3", "button", "amber_text").pack(side="left")

            self.badge_labels = []
            def step(n, title, row):
                b = tk.Label(page, bg=C["bg"])
                if not self.badges.get("badge%d" % n):
                    b.configure(text=str(n), font=F["head"], fg=C["amber_text"])      # pictures missing
                b.grid(row=row, column=0, sticky="nw", padx=(0, 14), pady=(1, 0))
                self.badge_labels.append(b)
                box = tk.Frame(page, bg=C["bg"])
                box.grid(row=row, column=1, sticky="we", pady=(0, 18))
                box.columnconfigure(0, weight=1)
                label(box, title, "head").grid(row=0, column=0, columnspan=2, sticky="w", pady=(4, 6))
                return box

            # 1 Image
            s1 = step(1, "Image", 1)
            self.img_name = label(s1, "No image selected", "body", "muted")
            self.img_name.grid(row=1, column=0, sticky="w")
            self.img_btn = Button(s1, "Select…", self.pick_image)
            self.img_btn.grid(row=1, column=1, sticky="e", padx=(10, 0))
            self.img_note = tk.Frame(s1, bg=C["bg"])
            self.img_note.grid(row=2, column=0, columnspan=2, sticky="w", pady=(3, 0))
            self.img_detail = label(self.img_note, "", "small", "muted")
            self.img_detail.pack(side="left")
            self.download = link(self.img_note, "Get PendriveLinux OS", lambda: webbrowser.open(HOME_URL))
            self.sum_row = tk.Frame(s1, bg=C["bg"])
            self.sum_row.grid(row=3, column=0, columnspan=2, sticky="w", pady=(3, 0))
            self.sum_pulse = Pulse(self.sum_row, 12)
            self.sum_text = label(self.sum_row, "", "small", "muted")
            self.sum_link = link(self.sum_row, "Checksum\u2026", self.open_checksum)

            # 2 Drive
            s2 = step(2, "USB drive", 2)
            self.drive_var = tk.StringVar()
            self.drive_box = ttk.Combobox(s2, textvariable=self.drive_var, state="readonly", font=F["body"],
                                          postcommand=lambda: self.refresh_drives(show=True))
            self.drive_box.grid(row=1, column=0, columnspan=2, sticky="we")
            self.drive_box.bind("<<ComboboxSelected>>", lambda e: (setattr(self, "written", False), self.update_state()))
            self.drive_fixed = label(s2, "", "body")       # shown instead of the list while writing
            note = tk.Frame(s2, bg=C["bg"])
            note.grid(row=2, column=0, columnspan=2, sticky="w", pady=(3, 0))
            self.pulse = Pulse(note)
            self.drive_note = label(note, "", "small", "muted")
            self.drive_note.pack(side="left")
            self.scanning = True                         # the first scan is running

            # 3 Write
            s3 = step(3, "Write", 3)
            self.go = Button(s3, "Write", self.on_go, "primary", big=True)
            self.go.grid(row=1, column=0, columnspan=2, sticky="we")
            self.bar = Bar(s3)
            self.status = label(s3, "", "small", "muted", wraplength=380)
            self.status.grid(row=3, column=0, sticky="w", pady=(6, 0))
            self.stop = Button(s3, "Stop", self.on_stop)

            # footer: version and the program's own page
            foot = tk.Frame(page, bg=C["bg"])
            foot.grid(row=4, column=0, columnspan=2, sticky="we", pady=(4, 0))
            tk.Frame(foot, bg=C["line"], height=1).pack(fill="x", pady=(0, 10))
            label(foot, "Version %s" % W.VERSION, "small", "muted").pack(side="left")
            link(foot, "pendrivelinux.com/image-writer", lambda: webbrowser.open(PAGE_URL)).pack(side="right", padx=(18, 0))
            look = tk.Frame(foot, bg=C["bg"])
            look.pack(side="left", padx=(18, 0))
            label(look, "Theme:", "small", "muted").pack(side="left", padx=(0, 4))
            self.theme_links = {}
            for i, (t, name) in enumerate((("system", "System"), ("light", "Light"), ("dark", "Dark"))):
                if i:
                    label(look, "\u00b7", "small", "muted").pack(side="left", padx=3)
                self.theme_links[t] = link(look, name, lambda t=t: theme["choice"] != t and choose_theme(t))
                self.theme_links[t].pack(side="left")
            self.show_theme_choice()

            root.protocol("WM_DELETE_WINDOW", self.on_close)
            self.update_state()
            self.refresh_drives(show=True)
            root.after(100, self.poll)
            root.after(3000, self.auto_refresh)
            center(root)

        # ---- the step badges: done (check), the step you're on (amber), not reached yet (grey)
        def show_badges(self, current):
            self.badge_step = current
            for n, b in enumerate(self.badge_labels, 1):
                name = "badge-done" if n < current else "badge%d" % n if n == current else "badge%d-dim" % n
                pic = (theme["name"] == "dark" and self.badges.get(name + "-dark")) or self.badges.get(name)
                if pic:
                    b.configure(image=pic)

        # ---- the theme: System / Light / Dark in the footer, the chosen one in plain text
        def show_theme_choice(self):
            for t, l in self.theme_links.items():
                if t == theme["choice"]:
                    l.configure(font=F["small"], fg=C["text"], cursor="arrow")
                else:
                    l.configure(font=F["link"], fg=C["link"], cursor="hand2")

        def retheme(self):
            self.show_badges(self.badge_step)
            self.show_theme_choice()
            if not self.job:
                self.update_state()
            try:                                         # the drive list's drop-down, if it was opened already
                pop = str(root.tk.call("ttk::combobox::PopdownWindow", str(self.drive_box)))
                root.tk.call(pop + ".f.l", "configure", "-background", C["field"], "-foreground", C["text"],
                             "-selectbackground", C["sel"], "-selectforeground", C["text"])
            except tk.TclError:
                pass

        # ---- image
        def pick_image(self):
            start = os.path.dirname(self.image) if self.image else os.path.expanduser("~/Downloads")
            p = filedialog.askopenfilename(
                parent=root, title="Select an image to write",
                initialdir=start if os.path.isdir(start) else None,
                filetypes=[("Disk images", "*.img *.iso *.raw *.bin *.xz *.gz *.bz2 *.zst *.zip"), ("All files", "*")])
            if p:
                self.set_image(p)

        # ---- checksums
        def key(self, path):
            try:
                st = os.stat(path)
                return (os.path.abspath(path), st.st_size, int(st.st_mtime))
            except OSError:
                return None

        def cached(self):
            return self.hashes.get(self.key(self.image)) if self.image else None

        def start_hashing(self):
            """Read the image once in the background for all its checksums (SHA-256, SHA-512, SHA-1, MD5)."""
            if not self.image or self.job or self.cached() or (self.hashing and self.hashing["path"] == self.image):
                return
            self.stop_hashing()
            job = {"path": self.image, "stop": False, "done": 0, "total": 0, "key": self.key(self.image)}
            self.hashing = job

            def work():
                try:
                    res = W.file_hashes(job["path"], W.ALGOS,
                                        lambda _k, _p, done, total: self.q.put(("hashprog", job, done, total)),
                                        lambda: job["stop"])
                    if res is not None:
                        self.q.put(("hashed", job, res))
                except OSError as e:
                    self.q.put(("hasherr", job, e.strerror or str(e)))
            threading.Thread(target=work, daemon=True).start()
            self.update_state()

        def stop_hashing(self):
            if self.hashing:
                self.hashing["stop"] = True
                self.hashing = None

        def sum_status(self):
            """(state, text) for step 1: None, checking, match or mismatch."""
            want = self.expect or (self.published[:2] if self.published[1] else None)
            if not self.image or not want:
                return None, ""
            src = ("the checksum you entered (%s)" % W.ALGO_NAMES[want[0]] if self.expect
                   else "its published checksum (%s)" % os.path.basename(self.published[2]))
            got = self.cached()
            if not got:
                h = self.hashing
                pct = " " + pad_pct(h["done"] * 100 // h["total"]) if h and h["total"] else ""
                return "checking", "Checking against %s\u2026%s" % (src.replace("its ", "the ").replace("the checksum you entered", "your checksum"), pct)
            if got[want[0]] == want[1]:
                return "match", "\u2713 Matches " + src
            return "mismatch", "\u2717 Doesn't match %s. The file is damaged or not the one you meant: download it again." % src

        def set_image(self, path, quiet=False):
            try:
                self.info = W.image_info(path)
                self.image = path
            except W.WriteError as e:
                self.image = self.info = None
                if not quiet:
                    messagebox.showerror(W.APP, str(e), parent=root)
            self.stop_hashing()
            self.expect = None
            self.published = W.expected_checksum(path) if self.image else (None, None, None)
            if self.published[1]:
                self.start_hashing()                     # a SHA256SUMS (or similar) is next to it: check right away
            self.written = False
            self.status.configure(text="")
            self.update_state()

        # ---- drives
        def refresh_drives(self, show=False):
            if show and not self.job:
                self.scanning = True                     # opening the list or starting: show we're looking
                self.update_state()
            if self.listing or self.job:
                return
            self.listing = True

            def work():
                try:
                    self.q.put(("drives", W.list_drives(), None))
                except Exception as e:
                    self.q.put(("drives", [], str(e)))
            threading.Thread(target=work, daemon=True).start()

        def auto_refresh(self):
            self.refresh_drives()
            root.after(3000, self.auto_refresh)

        def label_of(self, d):
            return "%s  –  %s  (%s)" % (d["name"], W.human(d["size"]), d["where"])

        def selected_drive(self):
            v = self.drive_var.get()
            for d in self.drives:
                if self.label_of(d) == v:
                    return d
            return None

        def show_drives(self, drives, err):
            keep = self.selected_drive()
            self.drives = drives
            labels = [self.label_of(d) for d in drives]
            self.drive_box["values"] = labels
            if keep and any(d["id"] == keep["id"] for d in drives):     # still there: keep it
                self.drive_var.set(self.label_of([d for d in drives if d["id"] == keep["id"]][0]))
            else:                                                       # never chosen for you, even if it's the only one
                self.drive_var.set("")
            self.drive_error = err
            self.scanning = False
            self.update_state()

        # ---- what's ready
        def update_sum(self):
            """The checksum row under step 1. Only re-lays it out when what's shown changes (the dot, the text,
            the link), not on every progress tick: re-packing several times a second made it flicker."""
            state, text = self.sum_status()
            colors = {"match": C["green"], "mismatch": C["red"]}
            layout = (bool(self.image), state == "checking", bool(text))
            if layout != getattr(self, "sum_layout", None):
                self.sum_layout = layout
                for w_ in (self.sum_pulse, self.sum_text, self.sum_link):
                    w_.pack_forget()
                if self.image:
                    if state == "checking":
                        self.sum_pulse.pack(side="left", padx=(0, 6))
                    if text:
                        self.sum_text.pack(side="left")
                    self.sum_link.pack(side="left", padx=(8 if text else 0, 0))
                    self.sum_row.grid()
                else:
                    self.sum_row.grid_remove()
            if self.image and (self.sum_text["text"], self.sum_text["fg"]) != (text, colors.get(state, C["muted"])):
                self.sum_text.configure(text=text, fg=colors.get(state, C["muted"]), wraplength=330)
            if state == "checking" and not self.sum_pulse.running:
                self.sum_pulse.start()
            elif state != "checking" and self.sum_pulse.running:
                self.sum_pulse.stop()
            self.sum_state = state
            return state

        def update_state(self):
            # step 1
            if self.info:
                self.img_name.configure(text=short_name(self.info["name"]), fg=C["text"])
                d = self.info["data_size"]
                if self.info.get("warning"):
                    self.img_detail.configure(text=self.info["warning"], fg=C["amber_text"], wraplength=360)
                else:
                    kind = "ISO" if self.info.get("iso") else "image"
                    self.img_detail.configure(fg=C["muted"], text="%s %s%s" % (
                        W.human(self.info["file_size"]), kind,
                        "  \u00b7  %s on the drive" % W.human(d) if d and d != self.info["file_size"] else ""))
                self.img_btn.set(text="Change\u2026")
                self.download.pack_forget()
            else:
                self.img_name.configure(text="No image selected", fg=C["muted"])
                self.img_detail.configure(text=".img or .iso, also compressed (.xz .gz .zip \u2026)  \u00b7 ", fg=C["muted"])
                self.img_btn.set(text="Select\u2026")
                self.download.pack(side="left", padx=(2, 0))
            state = self.update_sum()
            # step 2
            d = self.selected_drive()
            need = self.info and self.info["data_size"]
            small = bool(d and need and need > d["size"])
            err = getattr(self, "drive_error", None)
            busy = False
            if self.job:
                pass
            elif self.scanning:
                self.drive_note.configure(text="Detecting drives\u2026", fg=C["muted"])
                busy = True
            elif err:
                self.drive_note.configure(text=err[:140], fg=C["red"])
            elif small:
                self.drive_note.configure(text="Too small: this image needs %s." % W.human(need), fg=C["red"])
            elif not self.drives:
                self.drive_note.configure(text="Waiting for a USB drive\u2026 plug one in.", fg=C["muted"])
                busy = True
            elif not d:
                n = len(self.drives)
                self.drive_note.configure(text="%d USB drive%s found. Choose the one to write to." % (n, "" if n == 1 else "s"),
                                          fg=C["muted"])
            else:
                self.drive_note.configure(text="Everything on it will be erased.", fg=C["muted"])
            if busy and not self.pulse.running:
                self.pulse.pack(side="left", padx=(0, 6), before=self.drive_note)
                self.pulse.start()
            elif not busy and self.pulse.running:
                self.pulse.stop()
                self.pulse.pack_forget()
            # step 3
            if self.job:
                return
            ok = bool(self.image and d and not small and state != "mismatch")
            self.go.set(enabled=ok, text=("Write to %s (%s)" % (d["name"], d["where"]) if ok else "Write"))
            self.show_badges(4 if self.written and ok else 3 if ok else 2 if self.image and state != "mismatch" else 1)

        # ---- writing
        def on_go(self):
            d = self.selected_drive()
            if self.job or not (self.image and d):
                return
            if not confirm_erase(d, self.info["name"], self.info.get("warning")):
                return
            self.stop_hashing()
            self.job = Job(self.image, d["id"], True, self.q, self.expect)
            self.last = self.speed = None
            self.written = False
            self.show_badges(3)
            self.go.grid_remove()
            self.bar.set(0)
            self.bar.grid(row=1, column=0, sticky="we", pady=(8, 0))
            self.stop.grid(row=1, column=1, rowspan=3, sticky="ne", padx=(12, 0))
            self.status.configure(text="Waiting for your password…" if not is_admin() else "Starting…", fg=C["muted"])
            self.img_btn.set(enabled=False)
            self.drive_box.grid_remove()                 # the drive can't change now: show it as plain text
            self.drive_fixed.configure(text=self.label_of(d))
            self.drive_fixed.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 7))
            self.drive_note.configure(text="Being erased and written. Don't unplug it.", fg=C["muted"])
            self.job.start()

        def on_stop(self):
            if self.job and messagebox.askyesno(W.APP, "Stop writing?\n\nThe drive will be unusable until you write it again.",
                                                icon="warning", default="no", parent=root):
                self.job.cancel()
                self.stop.set(enabled=False)
                self.status.configure(text="Stopping…")

        def show_progress(self, phase, done, total):
            frac = done / total if total else 0
            if phase == "check":                        # checking a .zip download before writing
                self.bar.set(frac)
                self.status.configure(text="Checking the download\u2026 %d%%" % (frac * 100))
                return
            self.bar.set(frac * 0.8 if phase == "write" else 0.8 + frac * 0.2)
            now = time.monotonic()
            if self.last and self.last[0] == phase and now - self.last[1] >= 1:
                rate = (done - self.last[2]) / (now - self.last[1])
                self.speed = rate if self.speed is None else self.speed * 0.7 + rate * 0.3
                self.last = (phase, now, done)
            elif not self.last or self.last[0] != phase:
                self.last, self.speed = (phase, now, done), None
            text = "%s… %d%%" % ("Writing" if phase == "write" else "Checking the drive", frac * 100)
            if self.speed and self.speed > 0:
                left = (total - done) / self.speed
                text += "  ·  %s/s  ·  about %s left" % (
                    W.human(self.speed), "%d min" % (left // 60 + 1) if left > 60 else "%d s" % max(1, left))
            self.status.configure(text=text)

        def finished(self, kind, value):
            self.job = None
            self.bar.grid_remove()
            self.stop.grid_remove()
            self.stop.set(enabled=True)
            self.go.grid()
            self.img_btn.set(enabled=True)
            self.drive_fixed.grid_remove()
            self.drive_box.grid()
            if kind == "done":
                self.written = True
                text = "Done! Remove the drive and start a computer from it."
                extra = "\n\nChoose the drive in the computer's boot menu (often F12, F11, F9 or Esc at power on)."
                if value.get("verified"):
                    extra += "\nThe drive was checked: everything was written correctly."
                if value.get("checksum") == "matched":
                    extra += "\nThe image matched its checksum."
                if W.IS_WIN:
                    extra += "\n\nIf Windows offers to format the drive, click Cancel: Windows can't read Linux drives."
                elif W.IS_MAC:
                    extra += "\n\nIf macOS says the disk isn't readable, click Eject: macOS can't read Linux drives."
                self.status.configure(text="✓ " + text, fg=C["green"])
                self.update_state()
                messagebox.showinfo(W.APP, text + extra, parent=root)
            elif kind == "cancelled":
                self.status.configure(text=value, fg=C["muted"])
                self.update_state()
            else:
                self.status.configure(text="Not finished: " + value, fg=C["red"])
                self.update_state()
                messagebox.showerror(W.APP, value, parent=root)
            self.refresh_drives()
            if self.closing:
                root.destroy()

        def on_hash(self, kind, job, rest):
            if kind == "hashprog":
                job["done"], job["total"] = rest
            elif kind == "hashed":
                if job["key"]:
                    self.hashes[job["key"]] = rest[0]
                if self.hashing is job:
                    self.hashing = None
            else:
                if self.hashing is job:
                    self.hashing = None
                if job["path"] == self.image:
                    messagebox.showerror(W.APP, "Can't read the image: %s" % rest[0], parent=self.sum_win or root)
            if job["path"] == self.image:
                if kind == "hashprog":
                    self.update_sum()                    # a progress tick: only the percentage changes
                else:
                    self.update_state()                  # done or failed: the badges and Write button may change
                if self.sum_win:
                    self.sum_win.refresh()

        def open_checksum(self):
            if self.image and not self.job:
                ChecksumWindow(self)

        def poll(self):
            try:
                while True:
                    item = self.q.get_nowait()
                    kind = item[0]
                    if kind in ("hashprog", "hashed", "hasherr"):
                        self.on_hash(kind, item[1], item[2:])
                        continue
                    if kind == "drives":
                        self.listing = False
                        if not self.job:
                            self.show_drives(item[1], item[2])
                    elif kind == "stage":
                        self.status.configure(text=item[1])
                    elif kind == "progress":
                        self.show_progress(item[1], item[2], item[3])
                    elif kind in ("done", "error", "cancelled"):
                        self.finished(kind, item[1])
            except queue.Empty:
                pass
            root.after(100, self.poll)

        def on_close(self):
            if self.job:
                if messagebox.askyesno(W.APP, "Writing isn't finished. Stop and close?\n\nThe drive will be unusable "
                                              "until you write it again.", icon="warning", default="no", parent=root):
                    self.closing = True
                    self.job.cancel()
                    self.status.configure(text="Stopping…")
                return
            root.destroy()

    root.unbind("<Escape>")
    disclaimer(lambda: (root.unbind("<Escape>"), setattr(root, "app", App())))
    if selftest:                       # CI: open the real window (disclaimer, then the main window), then close it
        root.after(3000, root.destroy)
    root.mainloop()


def main(argv):
    if sys.stdout is None:             # the windowed Windows build has no console
        sys.stdout = sys.stderr = open(os.devnull, "w")
    if "--helper" in argv:
        return W.helper_main(argv)
    if argv[:1] == ["--list"]:
        print(json.dumps(W.list_drives(), indent=2))
        return 0
    if argv[:1] == ["--info"] and len(argv) == 2:
        info = W.image_info(argv[1])
        algo, h, src = W.expected_checksum(argv[1])
        info["published_checksum"] = {"algo": algo, "hash": h, "file": src} if h else None
        print(json.dumps(info, indent=2))
        return 0
    if argv[:1] == ["--checksum"] and len(argv) in (2, 3):
        hashes = W.file_hashes(argv[1])
        if len(argv) == 3:                         # --checksum IMAGE EXPECTED: exit 0 if it matches, 1 if not
            want = W.parse_checksum(argv[2])
            if not want:
                print("That doesn't look like a checksum.")
                return 2
            ok = hashes[want[0]] == want[1]
            print("%s %s" % (W.ALGO_NAMES[want[0]], "matches" if ok else "DOES NOT match"))
            return 0 if ok else 1
        for a in W.ALGOS:
            print("%-8s %s" % (W.ALGO_NAMES[a], hashes[a]))
        return 0
    if argv[:1] in (["--version"], ["-V"]):
        print("%s %s" % (W.APP, W.VERSION))
        return 0
    if argv[:1] == ["--selftest"]:
        gui(selftest=True)
        return 0
    if W.IS_WIN and not is_admin():
        # running from source: ask Windows for administrator rights (the built .exe asks by itself)
        import ctypes
        cmd = self_command()
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", cmd[0], subprocess.list2cmdline(cmd[1:] + argv), None, 1)
        return 0 if rc > 32 else 1
    gui()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
