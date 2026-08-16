# Soundboard

A Linux soundboard that plays sounds **as if they were your microphone**, so people in Discord, games
and browsers hear them. Built for PipeWire, with global hotkeys that work while another application
has focus.

Think Windows' Soundpad, for Linux.

---

## What it does

- **Play any sound as your microphone.** Creates a virtual microphone that other applications select
  as their input. Your real mic is mixed in, so you can still talk.
- **Play locally too**, so you hear what you are sending (toggleable).
- **Global hotkeys.** `F1`–`F12` fire pads and `Ctrl+Alt+1`–`8` change speed, from inside a fullscreen
  game. On KDE the key is *consumed*, so `F1` does not also open Help in whatever is focused.
- **Record your microphone**, or **record whatever your speakers are playing**.
- **Edit recordings** in a built-in waveform editor: cut an interval out, crop to an interval, gain,
  fade in/out, audition a selection, undo/redo, save as WAV / FLAC / OGG / MP3.
- **Organise sounds into groups**, with a library that persists across restarts.
- **Sort the list** by hotkey, name, duration or date added — click a column
  header (again to reverse), or right-click for “Sort by”.
- **On-screen overlay.** `Ctrl+Alt+O` puts the current group's hotkeys on top of a
  fullscreen game — `F1  - boom`, one line per pad. It ignores clicks, so it never
  gets in the way. Corner and opacity are settable from the Overlay button.
- **Playback speed** `0.25×` … `2×`.

---

## Requirements

**PipeWire is mandatory** — the virtual microphone is built from `pw-loopback`, and there is no
PulseAudio fallback. Beyond that: Linux, Python 3.10+, PySide6 (Qt 6), numpy, GStreamer with the
PipeWire plugin, and ffmpeg.

Global hotkeys that *consume* the key need the `org.freedesktop.portal.GlobalShortcuts` portal
(verified on KDE Plasma 6.7; other desktops depend on their portal backend). A second backend reads
`/dev/input` directly and works anywhere, but cannot consume keys.

**It does not care about your shell** (fish, bash, zsh — nothing runs through a user shell) and works
on both **Wayland and X11**.

Full detail, including what degrades versus what breaks: [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md).

---

## Install

### Arch / CachyOS

```fish
sudo pacman -Syu
sudo pacman -S --needed pyside6 python-numpy python-soundfile python-evdev \
                        python-gobject gstreamer gst-plugin-pipewire \
                        gst-plugins-base gst-plugins-bad ffmpeg \
                        pipewire pipewire-pulse layer-shell-qt
```

> `layer-shell-qt` is only needed for the on-screen overlay, and ships with Plasma
> already. Everything else works without it.

> Run the full `-Syu` first. `pyside6` is ABI-locked to `qt6-base`, and a partial upgrade breaks it
> immediately.

### Debian / Ubuntu

*(untested — package names inferred)*

```sh
sudo apt install python3-pyside6.qtwidgets python3-numpy python3-soundfile \
                 python3-evdev python3-gi gstreamer1.0-pipewire \
                 gstreamer1.0-plugins-base gstreamer1.0-plugins-bad \
                 ffmpeg pipewire pipewire-pulse
```

### Then

```fish
git clone https://github.com/Merligus/soundboard.git
cd soundboard
python3 -m soundboard --install    # adds the menu entry and icon
python3 -m soundboard              # or launch it from your application menu
```

`--install` writes a `.desktop` entry and icon into `~/.local/share/`, so Soundboard appears in your
application menu and can be pinned to favourites. `--uninstall` reverses it. Nothing is installed
system-wide and no root is needed.

---

## Using it

1. **Enable Virtual Mic** in the toolbar.
2. In Discord (or your game), pick **“Soundboard Virtual Microphone”** as the input device.
   Turn **off** noise suppression / Krisp there, or it will filter your sounds out.
3. **Import Sounds…** (`Ctrl+I`), then right-click a sound → **Assign Hotkey…** to bind it to `F1`–`F12`.
4. **Enable Hotkeys** and approve the one-time permission dialog.

Press `Ctrl+?` at any time for the full shortcut list — it reads your live bindings, so it stays
correct even if you rebind things in System Settings.

> **Do not select “Soundboard Bus” as an output device.** It is internal routing, not your speakers.
> Selecting it sends that application's audio into the soundboard, so you stop hearing it. The app
> warns you if it ever becomes your system output.

### Troubleshooting

| Symptom | Cause |
|---|---|
| People hear the soundboard but not your voice | Your microphone is muted — often a hardware button on the headset. The app tests the mic when you enable the virtual mic and warns if it is silent. |
| You cannot hear other people | Your output is set to “Soundboard Bus”. Change it back to your headset. |
| A hotkey shows as unassigned | Use **Fix Hotkeys…**, which opens KDE's shortcut editor. Re-registering cannot fix it; only the desktop can assign the key. |
| Leftover virtual mic after a crash | `python3 -m soundboard --cleanup` |

---

## Development

```fish
python3 tests/test_audio_core.py        # and the other test_*.py
```

712 headless tests, no audio hardware or display required (they run offscreen). The `spikes/`
directory holds standalone scripts that verify behaviour against the live system — monitor capture,
the output path, the hotkey portal handshake, and an end-to-end check that a sound really reaches the
virtual microphone.

### Documentation

| File | What it is |
|---|---|
| [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md) | What is required, what degrades, what is irrelevant |
| [`docs/SPIKE_RESULTS.md`](docs/SPIKE_RESULTS.md) | **Authoritative.** Measured behaviour of PipeWire, the portal and Qt on real hardware, including a dozen documented claims that turned out to be false |
| [`docs/DESIGN.md`](docs/DESIGN.md) | The pre-implementation architecture. Historical — superseded by SPIKE_RESULTS wherever they disagree |
| [`docs/TODO.md`](docs/TODO.md) | Follow-ups and the bugs found in real use |

If you are changing the audio routing or hotkeys, read `SPIKE_RESULTS.md` first. The failure modes in
this stack are mostly **silent**: a wrong PipeWire target records the default device and reports
success, `BindShortcuts` returns success while binding nothing, and an unconstrained caps negotiation
drops a channel upstream of any converter.

---

## Licence

MIT. See [`LICENSE`](LICENSE).
