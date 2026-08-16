# Compatibility

What this project actually depends on, separated into **hard requirements**, **per-feature
requirements**, and **things it does not care about**. Claims marked *verified* were tested on this
machine; claims marked *inferred* are read from the code but not exercised.

Reference platform (where everything is verified): CachyOS · KDE Plasma 6.7.3 · Wayland ·
PipeWire 1.6.8 · Python 3.14.6 · PySide6/Qt 6.11.1.

---

## Does not matter

| | |
|---|---|
| **Shell (fish / bash / zsh)** | **No dependency at all.** Nothing in the app shells out through a user shell — `subprocess` calls exec binaries directly with argument lists, never a shell string. `bin/soundboard` is deliberately `#!/bin/sh` POSIX, not bash or fish, so it does not care what your login shell is. *Verified:* launched from a non-project directory. Only the commands **you** type are fish. |
| **Display server (Wayland / X11)** | Both work. *Verified:* the app runs under `wayland` and under `xcb`, with Breeze styling and device enumeration in both. Wayland is the reference; X11 was exercised via XWayland. |
| **CPU / GPU** | Nothing GPU-specific. The waveform is drawn with QPainter on the CPU (5.7 ms full repaint). |
| **Distro** | Only package *names* differ. Nothing depends on pacman, Arch paths, or `/usr` layout — all user files go through XDG variables. |

---

## Hard requirements

Without these the app does not work at all.

| Requirement | Why | If missing |
|---|---|---|
| **Linux** | evdev, PipeWire, XDG portals, `/dev/input` | no |
| **PipeWire** (with `pw-dump`, `pw-loopback`) | The virtual microphone is two `pw-loopback` children; devices are enumerated from `pw-dump` | No devices listed; virtual mic reports an error. **PulseAudio-only systems are not supported** — there is no fallback path |
| **GStreamer + `gst-plugin-pipewire`** | `pipewiresrc` / `pipewiresink` are the only way to get per-stream `target-object` and monitor capture | Playback and recording both fail |
| **Python 3.10+** *(inferred; verified only on 3.14)* | `Path.is_relative_to` needs 3.9; union annotations need 3.10 where lazy annotations are absent | ImportError |
| **PySide6 / Qt 6** | `QUndoStack` is in `QtGui` (Qt 6 layout); Qt 6.6+ for `QPalette.Accent` | ImportError |
| **numpy** | The entire mixer and editor | ImportError |
| **ffmpeg + ffprobe** | Universal import decoding, duration probing, AAC export | Imports fail; durations show `—` |

`gst-plugins-good` is **not** required — the design deliberately routes decoding through
ffmpeg/libsndfile rather than `decodebin`, precisely so a missing `wavparse` cannot break imports.

---

## Per-feature requirements

Each of these degrades to a *specific* missing feature, not a broken app.

### Global hotkeys, keys consumed (the default backend)
Needs **`org.freedesktop.portal.GlobalShortcuts`**, which is a freedesktop standard, not a KDE API.

* *Verified on KDE Plasma 6.7*: all 24 shortcuts bind, and a pressed key does **not** reach the
  focused application — which is what makes it work in a fullscreen game.
* Other desktops: portal support varies by `xdg-desktop-portal-*` backend and version. **Unverified.**
  If the interface is absent, `start()` fails with a message and the evdev backend remains available.
* Needs a `.desktop` file — the portal rejects an empty app id. `--install` writes it; the app also
  writes a minimal one on first run.

### Global hotkeys, keys pass through (secondary backend)
Needs readable `/dev/input/event*`, i.e. **membership of the `input` group**. Works on any desktop and
any display server, because it bypasses the compositor entirely. The trade-off is inherent: it
**cannot consume** a key, so F1 fires the pad *and* opens Help in the focused app.

### On-screen overlay (the in-game HUD)
Needs **Wayland**, a compositor implementing **`zwlr_layer_shell_v1`**, and
**`layer-shell-qt`**.

* *Verified on KDE Plasma 6.7 / KWin 6.7.4*: KWin advertises `zwlr_layer_shell_v1`
  **version 5**, `layer-shell-qt` 6.7.4 is part of Plasma, and the HUD renders in all
  four corners. Screenshot-confirmed drawing above a normal window.
* **X11 sessions get nothing** — layer-shell is a Wayland protocol with no X11
  equivalent. A plain always-on-top window is not a substitute: KWin stacks
  fullscreen windows *above* the "keep above" layer, so it would vanish behind
  the very thing the overlay exists for.
* Other Wayland compositors: wlroots-based ones (Sway, Hyprland) implement the same
  protocol, so it should work. **Unverified.**
* If the library is missing, the HUD process exits immediately and the app reports
  why and un-ticks the button. Nothing else is affected.

### Pitch-preserved speed change
Needs the `pitch` element from **`gst-plugins-bad`**. Optional — the default speed mode is a plain
resample (the tape/chipmunk effect) which needs nothing extra.

### MP3 export
Needs **libsndfile built with LAME**. *Verified present here.* Without it, MP3 disappears from the
format list; WAV/FLAC/OGG are unaffected.

### Screen-lock privacy gate (evdev backend only)
Watches `org.freedesktop.ScreenSaver` (freedesktop) with `org.kde.screensaver` as a fallback, to close
every `/dev/input` fd while the session is locked. On a desktop exposing neither, the gate never fires
and the process keeps its input fds open while locked — **the one place where a non-KDE, non-standard
desktop is a genuine privacy regression**, and a reason to prefer the portal backend there.

---

## KDE-specific code: almost none

Despite being developed on Plasma, only two references are KDE-specific, and both are optional:

| Reference | Where | Optional? |
|---|---|---|
| `kbuildsycoca6` | `install.py`, refreshing the menu cache | Yes — guarded by `shutil.which`, purely cosmetic |
| `org.kde.screensaver` | evdev lock gate | Yes — a *fallback* after the freedesktop interface |

Everything else uses freedesktop standards: the GlobalShortcuts portal, `org.freedesktop.ScreenSaver`,
XDG base directories, and the desktop-entry / icon-theme specs.

**Breeze is cosmetic.** The app never calls `setStyle()` or `setStyleSheet()`, so it inherits whatever
Qt platform theme is present. On a non-KDE desktop it will simply look like a plain Qt app. The icon
loader appends `breeze` and `hicolor` to the search chain, so icons resolve even without a KDE theme
installed.

---

## Installing the dependencies

Arch / CachyOS (the reference platform):

```fish
sudo pacman -Syu
sudo pacman -S --needed pyside6 python-soundfile python-numpy python-evdev \
                        python-gobject gstreamer gst-plugin-pipewire gst-plugins-base \
                        gst-plugins-bad ffmpeg pipewire pipewire-pulse
```

Debian / Ubuntu equivalents *(inferred, untested)*:

```sh
sudo apt install python3-pyside6.qtwidgets python3-soundfile python3-numpy \
                 python3-evdev python3-gi gstreamer1.0-pipewire \
                 gstreamer1.0-plugins-base gstreamer1.0-plugins-bad \
                 ffmpeg pipewire pipewire-pulse
```

Then:

```fish
python3 -m soundboard --install    # menu entry + icon
python3 -m soundboard              # or launch from the menu
```

---

## Known non-portable assumptions

* **`priority.session` / `priority.driver`** on the bus node are PipeWire property names. On a
  different audio stack they would be meaningless — but so would the rest of the routing.
* **`Ctrl+Alt+F1…F12` is hard-blocked** as a shortcut because those are Linux VT switches. Harmless
  elsewhere, but Linux-specific reasoning.
* **evdev keycodes** in `hotkeys/triggers.py` are the Linux input event codes, and the table is
  restricted to keys where the evdev code and the xkb keysym agree on a pt_BR layout — F-keys,
  letters, digits and a fixed named-key list. Punctuation is deliberately excluded because it
  diverges by layout.
