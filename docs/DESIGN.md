# Soundboard — Final Technical Design

> **Historical document.** This is the architecture written *before* implementation, from research
> rather than from running code. Roughly a dozen of its claims turned out to be wrong when tested on
> real hardware — including its virtual-microphone recipe, which segfaults PipeWire.
> **`SPIKE_RESULTS.md` supersedes this file wherever the two disagree.** Kept because the reasoning
> and the trade-off analysis are still useful.



**Target:** CachyOS / Plasma 6.7.3 Wayland / PipeWire 1.6.8 / Python 3.14.6 / fish
**App ID (frozen forever):** `soundboard` · **Display name:** Soundboard · **Python package:** `soundboard`

Every fact below was verified on this machine. Where an earlier proposal conflicted with verification, the verified behaviour is what is written here.

---

## 1. Stack decision

### Recommended stack

| Layer | Choice |
|---|---|
| Language | **Python 3.14.6, system interpreter.** No venv, no pip, no `--break-system-packages`. |
| GUI | **PySide6 6.11.1, Qt Widgets** (not QML). Breeze comes free via `KDEPlasmaPlatformTheme6.so`. |
| PipeWire I/O | **GStreamer 1.28.5 via PyGObject — at the PipeWire boundary only.** `pipewiresrc` / `pipewiresink` / `appsrc` / `appsink`. Nothing else. |
| File decode | **ffprobe + ffmpeg** (universal) and **libsndfile via `python-soundfile`** (fast path). **Never `decodebin`.** |
| DSP / mixing / editing | **numpy 2.5.1**, float32, in-process. |
| Virtual mic | **Two `pw-loopback` child processes** under a pre-fork supervisor. No daemon modules, no config drop-in. |
| Global hotkeys | **`org.freedesktop.portal.GlobalShortcuts` v2** primary (consumes the key), **python-evdev** secondary (does not). |

**Why GStreamer only at the boundary:** GStreamer on this machine **cannot open a WAV file**. `gst-plugins-good` is absent, so `wavparse`, `wavenc`, `flacparse`, `mpegaudioparse`, `aacparse`, `id3demux`, `qtdemux`, `matroskademux`, `scaletempo`, `level` and `interleave` are all missing — there is no WAV demuxer at all (`avmux_wav` from gst-libav can only *mux*). Routing import through `decodebin` would fail on the first file the user drags in. But `pipewiresrc`/`pipewiresink` are thin wrappers over real `pw_stream` and are the *only* way to get per-stream `target-object` plus arbitrary `stream-properties` — which is what makes "record what the speakers are playing" and "one process, two different sinks" possible at all. So: GStreamer for the two things only it can do, ffmpeg/libsndfile/numpy for everything else. This makes `gst-plugins-good` genuinely optional rather than required.

**Why not QtMultimedia:** Qt 6.11 *does* ship a real PipeWire backend (`QtPipeWire::QPipewireAudioSink/Source`, selectable with `QT_AUDIO_BACKEND=PipeWire`) and it *can* target a specific node in both directions. It still cannot satisfy requirement #2. A sink monitor is not a separate PipeWire node — it is the monitor *ports* of the sink node — and the string `stream.capture.sink` does not appear anywhere in `libQt6Multimedia.so.6.11.1`. Qt therefore has no way to ask for monitor ports, so no monitor will ever appear in `audioInputs()`. (Qt's other backend, PulseAudio, is the default and explicitly filters `.monitor` sources.)

### Honest comparison — what each option is good at

| Option | Good at | Weak at | Verdict here |
|---|---|---|---|
| **Python + PySide6 Qt Widgets** *(chosen)* | Inheriting Breeze, kdeglobals palette, icon theme, HiDPI and light/dark for free. Dense tree/table screens, in-place rename, multi-select. `QUndoStack` gives undo/redo + menu actions + enabled-state for free. Fastest iteration; the audio core is ~200 lines of numpy. One pacman package. | Not a realtime language — needs deliberate discipline on the feeder threads (measured: fine, §5.2). Depends entirely on the distro build (no cp314 wheels exist upstream). | **Recommended.** |
| Python + PySide6 **QML/Kirigami** | Looking beautiful with zero styling work. `Kirigami.Icon` recolours correctly by itself, killing ~340 LOC of icon plumbing. Animations and touch-friendly layouts. | Dense tables: you rebuild `TableView`, in-place rename, multi-select and drag-drop by hand. `QUndoStack` must be exposed as a context property. Waveform becomes a `QQuickPaintedItem`. | Prettier default, ~20 % more code for the screens this app is mostly made of. |
| **C++ Qt6 + KDE Frameworks 6** | Identical native look, plus `KIconLoader`, `KMessageWidget`, `KPageWidget`, `KKeySequenceWidget`, `KHamburgerMenu` — about 700 LOC you would otherwise hand-roll. Best realtime control. | **cmake is not installed**, and no KF6 dev packages are present. Edit-compile-link loop for an app whose DSP is trivial. 3–5× the code. | Rejected on tooling, not on merit. |
| **Rust + egui/eframe** | Self-contained binaries, zero runtime deps, genuinely excellent immediate-mode waveform rendering (no pixmap cache needed). The cargo cache here is already warm with eframe/cpal/rodio/symphonia. | Draws its own widgets — will never match Breeze. No system icon theme, no native file dialog, no tree widget, weak text input/IME. Re-renders continuously. `cpal` reaches PipeWire through ALSA compat, where per-stream targeting is the *process-global* `PIPEWIRE_NODE` env var — fatal, since one sound must reach two sinks from one process. | Rejected: the routing model can't express this app. |
| **Rust + Slint** | Small runtime, good for embedded/kiosk, nicer default look than egui. | Second language (the `.slint` DSL), Qt backend unmaintained, still hand-building tree view + undo + dialogs. | Rejected. |
| **GTK4 / libadwaita** | Looking exactly right on GNOME. Good list/row abstractions. | Looks foreign on Breeze — wrong titlebar, wrong colours, wrong file dialogs. No first-class raw audio sink/source, so it drags in GStreamer, which is the broken part of this machine. | Rejected. |
| **Electron / Tauri** | Web-tech velocity, easy theming. | **No node, no npm, no cmake.** Shipping a browser to play a 200 ms WAV with a latency budget. | Rejected. |

### Install

```fish
# ALWAYS a full upgrade. Never `pacman -Sy` followed by an install —
# pyside6 is ABI-locked to qt6-base and a partial upgrade breaks it instantly.
# (local sync DBs are dated Jul 26-27; today is Aug 13, so they are ~2.5 weeks stale)
sudo pacman -Syu

sudo pacman -S --needed pyside6 python-soundfile
```

That is the complete required list. `pyside6 6.11.1-4` pulls `shiboken6` and installs `cpython-314` `.so`s matching this interpreter; `python-soundfile 0.14.0` is `any`-arch, uses cffi ABI mode (`_ffi.dlopen`) so there is no cp314 concern, and every dependency (`libsndfile 1.2.2`, `python-cffi 2.1.0`, `python-numpy 2.5.1`) is already installed.

Optional safety net (not required by this design; restores `scaletempo`, `wavparse`, `wavenc`, `flacenc`, `level`, `qtdemux`, `matroskademux`, `id3demux`, `audioparsers`, `interleave` — 2.78 MiB):

```fish
sudo pacman -S gst-plugins-good
```

Already installed, no action: `python-numpy`, `python-evdev` 1.9.3, `python-gobject` 3.56.3, `gstreamer` + `-base` + `-bad` + `-ugly` + `gst-libav`, `gst-plugin-pipewire`, `ffmpeg` 8.1.2 (`+libsoxr +librubberband +libmp3lame`), `libsndfile` 1.2.2, `qt6-base/-wayland/-svg/-multimedia`, `breeze`, `breeze-icons`, `pipewire` + tools.

**Do not install `gst-python`** — verified unnecessary. `buf.map(Gst.MapFlags.READ).data` returns `bytes` and `Gst.Buffer.new_wrapped(bytes)` works with no `gi/overrides/Gst.py` present.

Post-install verification (fish):

```fish
python3 -c 'from PySide6 import QtCore, QtGui, QtWidgets, QtSvg, QtSvgWidgets, QtDBus; import soundfile, numpy, gi, evdev; print("ok")'
```

> **Do not import `PySide6.QtStateMachine`.** The binding `.so` ships, but it links `libQt6StateMachine.so.6`, provided by `qt6-scxml`, which is **not installed**. The design uses no state machines.

---

## 2. Architecture

### File layout

```
soundboard/
  __main__.py                  entry point; forks the supervisor before anything else
  app.py                       QApplication bootstrap: locale, desktop file name, single instance
  paths.py                     XDG dirs, atomic JSON read/write helpers
  config.py                    Settings dataclass <-> settings.json, live change signals
  probe.py                     startup capability probe (GStreamer elements, portals, /dev/input)

  audio/
    format.py                  AudioBuffer dataclass; to_bytes/from_bytes; channel helpers
    devices.py                 pw-dump -> DeviceInfo list; default sink/source resolution
    decode.py                  ffprobe + (soundfile | ffmpeg) -> AudioBuffer; on-disk decode cache
    encode.py                  soundfile export (incl. MP3 via libsndfile+LAME); ffmpeg for m4a
    dsp.py                     gain / fade / crossfade_join / cut / crop / normalize / peaks / rms
    speed.py                   offline speed render (naive resample or SoundTouch pitch) + cache
    mixer.py                   MixerCore + VoiceSpec — pure numpy, lock-free, headless-testable
    output_bus.py              OutputBus: appsrc -> pipewiresink + SCHED_RR feeder thread
    recorder.py                Recorder: pipewiresrc -> ... -> appsink + puller thread + meters
    gstbus.py                  QTimer-driven GStreamer bus poller (no GLib.MainLoop)
    engine.py                  AudioEngine facade — the ONLY audio symbol the UI imports

  routing/
    protocol.py                newline-JSON messages between GUI and supervisor
    supervisor.py              pre-fork child; owns the pw-loopback processes
    plan.py                    Settings -> exact pw-loopback argv (pure function, unit-testable)
    health.py                  pw-dump/pw-link based health check for soundboard_bus/_mic

  hotkeys/
    base.py                    SlotId enum, ShortcutSpec, HotkeyBackend ABC
    glibbus.py                 private Gio.DBusConnection on its own GLib MainContext thread
    portal.py                  Registry.Register + GlobalShortcuts session lifecycle
    evdev_backend.py           multi-device reader, dedup, modifier state, hotplug
    lockgate.py                closes every /dev/input fd while the screen is locked
    triggers.py                Qt <-> shortcuts-spec strings <-> evdev keycodes
    conflicts.py               read-only KGlobalAccel isGlobalShortcutAvailable probe
    manager.py                 backend selection, arm state, slot -> sound dispatch

  library/
    model.py                   Sound / Group dataclasses; SoundListModel; GroupModel
    store.py                   library.json load/save, migration, missing-file reconciliation
    importer.py                file/URL import, copy-vs-reference, duplicate detection

  ui/
    metrics.py                 grid unit, spacing, typography, animation-duration factor
    icons.py                   Breeze recolouring icon loader (MANDATORY — see §6.1)
    icons_builtin.py           ~30 inline Breeze SVGs as a last-resort fallback
    widgets/                   inline_message, status_pill, level_meter, volume_slider,
                               speed_selector, record_button, elided_label, hotkey_edit
    main_window.py             QMainWindow, two toolbars, menus, QStackedWidget
    soundboard_page.py         splitter + group header + empty state
    group_sidebar.py           group tree + delegate + footer bar
    sound_list.py              sound table model/proxy/delegates + drag-drop import
    transport_bar.py           transport, speed, now-playing, mixer strip
    record_bar.py              record buttons, device combos, meters, virtual-mic pill
    settings_page.py           hand-rolled KPageWidget (list nav + stacked pages)
    settings_pages/*.py        7 pages
    editor/
      editor_window.py         QDialog shell, toolbar, transport, save row, guards
      waveform_view.py         QAbstractScrollArea, pixmap cache, selection, playhead
      peaks.py                 numpy peak pyramid — pure, headless-testable
      document.py              EditDocument (owns the buffer, emits region/replace signals)
      commands.py              6 QUndoCommand subclasses + memmap spill
      gain_popup.py            QWidgetAction popup (avoids a third window)

data/
  soundboard.desktop
  soundboard.svg
```

≈ 28 modules, **~9,000 LOC of Python** plus the desktop entry and docs. That is higher than the initial proposals because it budgets for the icon recolouring loader, the portal Registry handshake, the trigger tables, the privacy gate, the supervisor protocol and two distinct hotkey binding UIs — all of which are real work.

### Data flow

```
                       ┌──────────────────────── GUI process ────────────────────────┐
                       │                                                             │
  /dev/input/event*    │  hotkeys/evdev_backend ─┐                                    │
  (secondary backend)  │                          │                                   │
                       │  hotkeys/portal ─────────┤                                   │
  D-Bus Activated ─────┼──► (private Gio conn)    │                                   │
                       │                          ▼                                   │
                       │                    hotkeys/manager ──► engine.fire(sound,dst) │
                       │                                             │                │
  Qt GUI thread ───────┼──► ui/* ──────────────────────────────────► │                │
                       │                                             ▼                │
                       │                          ┌──── deque.append (lock-free) ────┐ │
                       │                          ▼                                  ▼ │
                       │                  MixerCore(local)                  MixerCore(mic)
                       │                          │                                  │ │
                       │              feeder thread (SCHED_RR 10)      feeder thread (SCHED_RR 10)
                       │                          │ render(480) -> push-buffer        │ │
                       │                          ▼                                  ▼ │
                       │                appsrc -> pipewiresink          appsrc -> pipewiresink
                       │                (target-object = NULL)          (target-object=soundboard_bus)
                       └──────────────────────────┼──────────────────────────────────┼─┘
                                                  │                                  │
                              PipeWire graph      ▼                                  ▼
                                          default Audio/Sink                  soundboard_bus (Audio/Sink)
                                          (USB headset)                              │  pw-loopback #1
                                                  ▲                                  ▼
                                                  │                          soundboard_mic (Audio/Source/Virtual)
                                                  │                                  │
                                                  │                                  └──► Discord / browser / OBS
                                                  │                                  ▲
                          real mic (mono) ────────┼──── pw-loopback #2 ──────────────┘
                                                  │
  RECORD:  pipewiresrc(target-object=<sink node.name>, stream.capture.sink="true")  ──► appsink ──► numpy blocks
           pipewiresrc(target-object=<source node.name>)                            ──► appsink ──► numpy blocks
                                                                                              │
  IMPORT:  file ─► ffprobe ─► (soundfile | ffmpeg f32le pipe) ─► AudioBuffer ─► ~/.cache/.../decoded/*.f32
                                                                                              ▼
                                                                                    EditDocument ─► EditorWindow
```

**Invariant:** no Python code ever runs on a PipeWire realtime thread. GStreamer's C threads own the pw_streams; our feeder threads sit *behind* a blocking `appsrc`, which is paced by the sink's consumption of the graph clock. The GIL is never on the audio path.

---

## 3. PipeWire routing design

### 3.1 Node graph

```
  soundboard_out_local  (Stream/Output/Audio, 2ch)  ──►  <default Audio/Sink>       ← "hear it myself"
                                                          alsa_output.usb-...analog-stereo

  soundboard_out_bus    (Stream/Output/Audio, 2ch)  ──►  soundboard_bus             ← "play as my mic"
                                                          (Audio/Sink, 2ch [FL,FR])
                                                                │  pw-loopback #1 (bridge)
                                                                ▼
                                                          soundboard_mic
                                                          (Audio/Source/Virtual, 2ch [FL,FR])
                                                                │
                                                                ▼
                                                          Discord / Chromium / OBS

  alsa_input.usb-...mono-fallback (1ch MONO) ──► pw-loopback #2 (mic mix) ──► soundboard_bus

  soundboard_rec_mic  (Stream/Input/Audio) ──► target-object = <source node.name>
  soundboard_rec_out  (Stream/Input/Audio) ──► target-object = <SINK node.name>, stream.capture.sink="true"
```

**Everything is matched by `node.name`.** On this machine the USB sink is node **id 34** with **object.serial 58** — both change across USB re-enumeration and suspend, and WirePlumber resolves a *numeric* `target.object` against `object.serial`. Storing an id or a serial in config guarantees breakage on the first replug.

### 3.2 The two `pw-loopback` invocations

Both are launched by the supervisor (§3.4), never by `pactl load-module` or `pw-cli load-module` (daemon modules outlive a crash and leave a phantom microphone in Discord forever), and never as a `pipewire.conf.d` drop-in (that requires a PipeWire restart, which drops audio in every running app, and leaves permanent state).

**#1 — the bridge (runs whenever the virtual mic is enabled):**

```fish
pw-loopback \
  --name soundboard-bridge \
  --channels 2 --channel-map '[FL,FR]' \
  --capture-props='{ media.class=Audio/Sink node.name=soundboard_bus node.description="Soundboard Bus" media.role=Production }' \
  --playback-props='{ media.class=Audio/Source/Virtual node.name=soundboard_mic node.description="Soundboard Virtual Microphone" media.role=Production }'
```

The **global** `--channels 2 --channel-map '[FL,FR]'` is load-bearing. `libpipewire-module-loopback` copies channels **in order, index-for-index**, and does *not* mix — "the remaining streams are ignored (when capture has more channels) or filled with silence (when playback has more channels)". Setting the layout globally makes both ends convert to and from a common layout. With bus and mic both stereo FL/FR this is an exact zero-conversion copy.

For the **Mono virtual microphone** option, keep the global layout at `2 / [FL,FR]` and add to the *playback* props only: `audio.channels=1 audio.position=[MONO]`. The playback side then downmixes FL/FR → MONO through SPA channelmix.

**#2 — mic mix (only when "Mix my microphone into the virtual mic" is on):**

```fish
pw-loopback \
  --name soundboard-micmix \
  --channels 2 --channel-map '[FL,FR]' \
  --capture  alsa_input.usb-YOUR_HEADSET.mono-fallback \
  --playback soundboard_bus \
  --capture-props='{ node.name=soundboard_micmix_in node.description="Soundboard Mic Mix" }' \
  --playback-props='{ node.name=soundboard_micmix_out }'
```

The real mic is **1 ch MONO s24le**. The global `2 / [FL,FR]` makes the capture stream negotiate stereo against the mono device, and SPA's channelmix does MONO → FL+FR at **unity gain per channel** (`channelmix-ops.c`: `_MATRIX(FL,MONO) += 1.0f; _MATRIX(FR,MONO) += 1.0f;`). `channelmix.normalize` defaults to `false` and would not bite anyway, since each row sums to exactly 1.0.

> **Never set `stream.dont-remix`** on either loopback. The man page's virtual-source example uses it precisely to *defeat* remixing, which is the opposite of what is needed here. That single property is the most likely cause of "audio in one ear only" or "silence".

### 3.3 Playback and capture stream properties

Build every `stream-properties` structure with `Gst.Structure.new_empty("props")` + `set_value`, **never** `Gst.Structure.new_from_string`, and pass **every value as a Python `str`**.

```python
st = Gst.Structure.new_empty("props")
st.set_value("media.class", "Stream/Output/Audio")
st.set_value("node.name",   "soundboard_out_local")
st.set_value("media.name",  "Soundboard (Local Monitor)")
st.set_value("media.role",  "Production")
sink.set_property("stream-properties", st)

cp = Gst.Structure.new_empty("props")
cp.set_value("application.name", "Soundboard")
cp.set_value("application.id",   "soundboard")
sink.set_property("client-properties", cp)
```

Two verified traps this avoids:

* `Gst.Structure.new_from_string("props,node.latency=1024/48000")` parses the value as a **GstFraction and reduces it to `8/375`** — PipeWire would read a quantum of 8 frames at 375 Hz. If you ever set `node.latency`, set it as the string `"512/48000"`.
* `Gst.Structure.new_from_string("props,media.name=Soundboard Local")` returns `NULL` (`TypeError: constructor returned NULL`) because of the unquoted space.

And the one that silently breaks monitor capture: **`stream.capture.sink` must be the string `"true"`.** `gstpipewirestream.c` transforms every GValue to a string with `g_value_transform`, and GLib's boolean→string transform emits `"TRUE"` (uppercase, verified). SPA's own `spa_atob()` is `strcmp`-based and would reject that; it only works today because WirePlumber's Lua `parseBool` lowercases. In `gst-launch` syntax the type tag is mandatory: `stream-properties="p,stream.capture.sink=(string)true"` — a bare `=true` becomes a boolean.

### 3.4 Record-output: targeting the monitor

```python
src.set_property("target-object", sink_node_name)   # e.g. alsa_output.usb-...analog-stereo
p = Gst.Structure.new_empty("props")
p.set_value("media.class",         "Stream/Input/Audio")
p.set_value("node.name",           "soundboard_rec_out")
p.set_value("stream.capture.sink", "true")
src.set_property("stream-properties", p)
```

**Target the bare sink `node.name`. Never append `.monitor`.** `pactl` shows Source #58 as `alsa_output.usb-...analog-stereo.monitor`, but that name exists only in the PulseAudio compat layer — its PipeWire `node.name` is the bare sink name, and `pw-dump` shows only three audio device nodes, none with `.monitor` in the name. This is the single most likely first-run failure.

Mechanism, confirmed in the installed tree: `/usr/include/pipewire-0.3/pipewire/keys.h:339` defines `PW_KEY_STREAM_CAPTURE_SINK` as *"Try to capture the sink output instead of source output"*; WirePlumber's `common-utils.lua:36-46` `getTargetDirection()` returns `"input"` for a capture stream **only** when `stream.capture.sink` parses true, and `find-defined-target.lua` requires that direction to match — so **without** the property an `Audio/Sink` target is silently skipped and you get the default source (the mic) instead. This is exactly the path `pipewire-pulse` itself takes when an app records a `.monitor` source.

**Per-application capture** (bonus, low cost): set `target-object` to a `Stream/Output/Audio` node's `node.name` (e.g. `"Firefox"`, live here as node 81 / serial 1025) and **omit `stream.capture.sink` entirely**. The two modes are mutually exclusive — with the property set, `getTargetDirection()` returns `"input"` and the app-stream target is rejected, silently falling back to the mic. Build the property dict per-mode, never union them. App-stream `node.name` is unstable and non-unique (several Chromium tabs all present as one name), so re-resolve from `pw-dump` at arm time and expect the target to vanish mid-capture. **Do not set `node.dont-fallback`** — `find-defined-target.lua` responds to a missing target by calling `node:request_destroy()`, killing your capture node instead of degrading.

Ship this as a third, clearly-labelled entry in the "Output to capture" combo: *"Only this application (best-effort)"*.

### 3.5 Feedback: how record-output avoids capturing the soundboard

The mic bus is a **different node** from the hardware sink, so recording the hardware sink's monitor never picks up the `soundboard_out_bus` branch. The only leak is `soundboard_out_local`, which by design plays into the same sink you are recording.

Handling, in order:

1. While an output recording is armed **and** its target sink is the one the local bus is currently attached to, ramp `bus_local.master` to 0 over 10 ms and show a "local playback muted" chip. Setting: *"Mute local playback while recording output"*, **default ON**.
2. If any voice is active at record start, show an inline warning before arming.
3. Exclude `soundboard_bus` from the "Output to capture" list by default (it appears as an `Audio/Sink`); show it only behind an "Advanced" checkbox, labelled *"Soundboard Bus — this is your own soundboard output"*.

### 3.6 Lifecycle, crash safety, cleanup

```
main() first statement, BEFORE importing PySide6 or gi:
  ├─ sp = socket.socketpair()
  ├─ pid = os.fork()
  │    child  -> routing/supervisor.main(sp[1]); never returns
  │    parent -> close sp[1]; keep sp[0]; continue into the GUI
```

Forking first means the **supervisor is single-threaded forever**, which is what makes `subprocess.Popen(preexec_fn=...)` safe (it is not safe once Qt/GStreamer have started threads).

Supervisor responsibilities:

* `prctl(PR_SET_PDEATHSIG, SIGKILL)` on itself, **and** `select()` on the socketpair — GUI death produces EOF. Both layers, because `PR_SET_PDEATHSIG` fires when the *forking thread* exits, not necessarily the process.
* Spawns each `pw-loopback` with `preexec_fn=lambda: prctl(PR_SET_PDEATHSIG, SIGKILL)` and `start_new_session=False`.
* `SIGTERM` → `SIGKILL` after 500 ms on every child, on any exit path (`atexit`, `SIGTERM`, `SIGINT`, EOF).
* Restarts a dead child with exponential backoff (250 ms → 5 s), reports state up the pipe.
* Protocol: newline-delimited JSON both ways (`{"cmd":"apply","plan":[...]}`, `{"ev":"state","bridge":"running","micmix":"stopped"}`).

Startup reconciliation and manual cleanup:

* On start, `pw-dump` for nodes named `soundboard_bus` / `soundboard_mic`. If present and not ours, offer *"A previous Soundboard session left a virtual microphone behind. Remove it?"* → the supervisor `pkill -f 'pw-loopback.*soundboard-bridge'`.
* `soundboard --cleanup` does the same headlessly and exits.

UI must surface health prominently: a `StatusPill` in the record bar reading **Virtual mic: Active / Starting… / Failed**, because a `pipewiresink` whose `target-object` names a nonexistent node happily consumes buffers and sends them nowhere, silently. `routing/health.py` confirms via `pw-dump` that `soundboard_bus` exists **and has links**.

### 3.7 Clocks and driver groups

The two output pipelines are **not** in the same driver group. `pw-dump` shows the graph already partitioned: the ALSA sinks (ids 34, 57) and source (46) are drivers, alongside `Dummy-Driver` (29) and `Freewheel-Driver` (30). The local bus lands under the USB card's clock; the mic-bus chain has no hardware at its far end, so it is driven by the timer-based `Dummy-Driver`. PipeWire adaptively resamples between them.

That is fine — `Dummy-Driver` is quantum-accurate, and nobody listens to both buses at once (one goes to your ears, the other to Discord). Three consequences to encode:

* Each pipeline is self-clocked by its own blocking `appsrc`; they may drift by well under one block relative to each other and it does not matter.
* Set `slave-method=none` explicitly on both `pipewiresink`s (it is the default) to document the intent.
* **`pipewiresink` has no `provide-clock` property.** Setting it is a hard error: `gst_parse_error: no property "provide-clock" in element "pipewiresink"`. The element already carries `GST_ELEMENT_FLAG_PROVIDE_CLOCK` and `GstBin` picks it automatically. (`pipewiresrc` *does* have `provide-clock`; that is where the confusion comes from.)

Verify with `pw-top` for 10 seconds — it groups nodes under their driver and prints per-node quantum/rate and ERR (xrun) counts. Expect two groups.

**Do not set `node.latency` by default.** PipeWire takes the *minimum* requested latency across all linked nodes as the graph quantum, and our buses run permanently — requesting 512 would drag the whole system, including a running game, from 1024 to 512 forever. Control latency with `appsrc max-time` instead, which is process-local.

Latency budget (Normal preset): appsrc queue 40.0 ms + graph quantum 21.3 ms (1024 @ 48 kHz, untouched) + sink hw ~5–10 ms ≈ **66–71 ms hotkey→audible**. Presets: Low 20 ms (~46 ms), Normal 40 ms (default), Safe 80 ms.

---

## 4. Global hotkey design

### 4.1 Backend choice, and the key-consumption fact

**Primary: `org.freedesktop.portal.GlobalShortcuts` v2** (verified exported: `CreateSession a{sv}→o`, `BindShortcuts oa(sa{sv})sa{sv}→o`, `ListShortcuts oa{sv}→o`, `ConfigureShortcuts osa{sv}`, signals `Activated/Deactivated osta{sv}`, `ShortcutsChanged oa(sa{sv})`, `version u 2`).

**Secondary, user-selectable: python-evdev.**

The difference that decides it:

| | Portal | evdev |
|---|---|---|
| F5 in a game | sound plays, **game sees nothing** | sound plays **and the game quick-saves** |
| F1 in Firefox | nothing opens | sound plays **and Help opens** |
| Needs `.desktop` + one-time dialog | yes | no |
| Needs `input` group | no | yes (satisfied) |
| Latency | ~0.3–1 ms (3 one-way D-Bus hops; KWin→KGlobalAccel is an **in-process call** — `kglobalacceld` ships no daemon binary, only `libKGlobalAccelD.so`, linked into `kwin_wayland`) | ~0 ms |

Since the app's premise is "bare F-keys while a game is focused", a leaking key is the single most user-visible defect. Choose the portal. Ship evdev for the two cases where it is genuinely better: users who *want* the key to leak, and any portal denial/regression.

`org.freedesktop.portal.InputCapture` v2 and `libei` 1.6.0 are present but categorically wrong — barrier/zone-driven all-or-nothing input leasing with no per-key subscription. `org.kde.KGlobalAccel` is used **read-only** for conflict pre-checks and nothing else.

### 4.2 Portal implementation — exact sequence

**D-Bus plumbing: GDBus via `gi.repository.Gio`, on a private connection.** `GLib.Variant("(oa(sa{sv})sa{sv})", …)` marshals `BindShortcuts`' array-of-struct-of-vardict exactly; PySide6's `QDBusArgument` needs manual `beginStructure()/endStructure()` and is the most common place Python portal clients break.

```python
# hotkeys/glibbus.py — dedicated thread, its own MainContext, PRIVATE connection
ctx = GLib.MainContext.new(); ctx.push_thread_default()
loop = GLib.MainLoop.new(ctx, False)
bus = Gio.DBusConnection.new_for_address_sync(
        Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None),
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
        | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
self._bus = bus      # STRONG reference — GC would close it and silently drop every grab
loop.run()
```

A private connection removes the `Register`-ordering hazard completely, and the portal treats it as a distinct peer (registration is keyed by D-Bus sender). The corollary is absolute: **all** portal traffic for this app must stay on this one connection — `Register` first, `handle_token`/`session_handle_token` derived from *its* `get_unique_name()`, and `Request::Response` / `Activated` / `Deactivated` subscribed on *it*. Those signals are emitted directed to the requesting sender and will not appear on the shared session bus. Unique names are per-run (`:1.186`, `:1.194`, …) — never hardcode.

**Step 0 — the `.desktop` file (required).** `xdg-desktop-portal` 1.22.1 hard-rejects an empty app id: the literal `An app id is required` is present in `/usr/lib/xdg-desktop-portal`. Written at first run to `~/.local/share/applications/soundboard.desktop`:

```ini
[Desktop Entry]
Type=Application
Name=Soundboard
GenericName=Soundboard
Comment=Play sounds into your microphone
Exec=/usr/bin/python3 -m soundboard
Icon=soundboard
Terminal=false
Categories=AudioVideo;Audio;
StartupWMClass=soundboard
X-KDE-StartupNotify=true
```

and `QGuiApplication.setDesktopFileName("soundboard")` before creating any window. A missing `.desktop` is a first-run blocker with a one-click **Install desktop entry** button.

**Step 1 — Register.** Destination `org.freedesktop.portal.Desktop`, path `/org/freedesktop/portal/desktop`, interface `org.freedesktop.host.portal.Registry` (there is no separate bus name), method `Register("soundboard", {})`. Must be the first portal call on this connection and may be called once. Tolerate `UnknownMethod`; treat `Registered too late` and `Connection already associated with an application ID` as non-fatal but log them. Subscribe to `NameOwnerChanged` for `org.freedesktop.portal.Desktop` and, on a new owner, **tear down and rebuild the whole connection** and redo steps 1–3.

> `Register` is **mandatory**, not optional. Skipping it leaves `m_appId` empty and `componentName()` becomes `token_<random>` — a fresh garbage KGlobalAccel component every launch with zero persistence.

**Step 2 — CreateSession.** Subscribe to the Request path *before* issuing the call; the Response can race the method reply.

```python
sender   = bus.get_unique_name()[1:].replace(".", "_")     # ":1.194" -> "1_194"
req_tok  = "sb_" + secrets.token_hex(8)
sess_tok = "sb_" + secrets.token_hex(8)
req_path = f"/org/freedesktop/portal/desktop/request/{sender}/{req_tok}"
bus.signal_subscribe("org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request",
                     "Response", req_path, None, Gio.DBusSignalFlags.NONE, on_response)
handle = bus.call_sync(..., "CreateSession",
    GLib.Variant("(a{sv})", ({"handle_token": GLib.Variant("s", req_tok),
                              "session_handle_token": GLib.Variant("s", sess_tok)},)),
    GLib.VariantType("(o)"), ...)
# if handle != req_path, re-subscribe on `handle` (the portal docs say to do this)
```

`results["session_handle"]` is typed **`s`, not `o`** — a documented permanent upstream erratum. Read it as a string; pass it back as an object path in `BindShortcuts`.

**Step 3 — BindShortcuts, once, with the whole set.** "An application can only attempt bind shortcuts of a session once."

```python
shortcuts = [(spec.slot.value,
              {"description": GLib.Variant("s", spec.description),
               **({"preferred_trigger": GLib.Variant("s", spec.preferred_trigger)}
                  if spec.preferred_trigger else {})})
             for spec in specs]
bus.call_sync(..., "BindShortcuts",
    GLib.Variant("(oa(sa{sv})sa{sv})",
                 (session_handle, shortcuts, "", {"handle_token": GLib.Variant("s", tok)})),
    GLib.VariantType("(o)"), ...)
```

`parent_window=""` is safe: `Utils::setParentWindow` is a pure prefix dispatcher on `x11:` / `wayland:` and an empty string is a silent no-op (the dialog is simply unparented).

**Response handling.** `results["shortcuts"]` is `a(sa{sv})` with `description` and `trigger_description`. Two rules:

* A shortcut whose `trigger_description` is the **empty string** was denied. Since Plasma 6.6 (MR !449) denied shortcuts are *remembered and registered with no key*, so they will never re-prompt and will simply never fire. Render an empty `trigger_description` as an explicit **"Not assigned — click to configure"** chip that calls `ConfigureShortcuts`, or users will conclude the app is broken.
* Anything absent from the returned list was rejected outright: red chip + Retry (close the session, recreate).

**Step 4 — subscribe to `Activated` / `Deactivated` / `ShortcutsChanged`,** filtered on `params[0] == session_handle`.

### 4.3 One session. Exactly one.

**Do not open a second portal session for the arm/disarm toggle.** The KGlobalAccel *component* is per app-id, not per session, and `GlobalShortcutsSession`'s dispatch filter is only `componentUnique != componentName()` — it never checks that the shortcut id belongs to this session. Two sessions from one app therefore each receive `Activated` for **every** shortcut of the app (double audio), and session 2's `loadActions()` re-registers session 1's names as its own `QAction`s, so closing session 2 sends `SetInactive` for names session 1 still owns and silently kills the pads.

Put every slot — pads, record, stop, toggle — in one `BindShortcuts` array and dispatch on `shortcut_id`.

### 4.4 Trigger strings

freedesktop Shortcuts-Spec format. Modifier tokens are matched against an **uppercase** hash: `SHIFT, CAPS, CTRL, ALT, NUM, LOGO`. The Meta/Super key is spelled **`LOGO`** — `META+x` and `SUPER+x` do not parse. The key name is resolved with `xkb_keysym_from_name(..., XKB_KEYSYM_CASE_INSENSITIVE)`, so `SHIFT+r` and `SHIFT+R` are identical; emit lowercase.

Canonical emission order: `LOGO+CTRL+ALT+SHIFT+<key>`. Restrict the recorder to F-keys, letters, digits, and a fixed named-key list (`Escape`, `Return`, `KP_Enter`, `space`, `Tab`, `Insert`, `Delete`, `Home`, `End`, `Prior`, `Next`, `Pause`, `Scroll_Lock`, `Print`, `Left/Right/Up/Down`) — evdev keycodes are positional and xkb keysyms are layout-dependent; on this pt_BR layout they agree for those but diverge on punctuation.

Traps: `Prior`/`Next`, not `Page_Up`/`Page_Down`; `space` lowercase.

### 4.5 Conflict pre-check (read-only, verified)

```python
free = bus.call_sync("org.kde.kglobalaccel", "/kglobalaccel", "org.kde.KGlobalAccel",
    "isGlobalShortcutAvailable",
    GLib.Variant("(is)", (qt_key_int, "soundboard")),
    GLib.VariantType("(b)"), Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
```

The second argument is the **componentName**, which equals the string passed to `Register` **with no `.desktop` appended** (`GlobalShortcutsSession::componentName()` returns `m_appId` verbatim). Object path is `/component/soundboard`.

This pre-check is not cosmetic. In `GlobalShortcutsDialog.qml` the OK button is bound to `!(hasGlobalConflict || hasInternalConflict)` — **one bad trigger disables OK for the entire dialog and the user loses all twelve pads**. So: screen every `preferred_trigger` with `isGlobalShortcutAvailable` before sending, and guarantee no two entries in one `BindShortcuts` array share a trigger.

`KStandardShortcut::find()` is computed separately and rendered as a warning icon only — bare F1 shows "conflicts with the standard Help shortcut" but OK stays enabled.

Live probe results on this machine (`true` = free):

```
F1..F12 bare .................... ALL FREE      Ctrl+Shift+F1..F12 ....... ALL FREE
Shift+R (33554514) .............. FREE          Shift+P (33554512) ....... FREE
Ctrl+Alt+S (201326675) .......... FREE          Pause / Scroll_Lock ...... FREE
Meta+F5 ......................... TAKEN         Meta+Shift+S ............. TAKEN
```

`~/.config/kglobalshortcutsrc` (275 lines) has **no** bare F-key and **no** bare Shift+letter binding. But 13 lines do use F-keys with modifiers: `Ctrl+F1..F4` (desktops), `Ctrl+F7/F9/F10` and `Meta+F7/F9/F10` (Expose), `Meta+F5/F6`, `Alt+F1/F3/F4`, `Ctrl+F12`. So only **bare F1–F12** and **Ctrl+Shift+F1–F12** are clear.

Hard blocklist, checked before the probe: **`Ctrl+Alt+F1..F12`** — these are kernel/logind VT switches, `isGlobalShortcutAvailable` cannot see them and reports them free, and pressing one drops the user to a text console.

### 4.6 The F1–F12 collision problem, stated honestly

With the portal backend, an armed bare F1 means **F1 does nothing in Firefox, Dolphin, or any text editor.** That is correct behaviour for a soundboard and unacceptable as a permanent state, which is why arming is a first-class feature rather than a nicety.

And a point that must reach the user before they pick bindings: **`Shift+R` and `Shift+P` are text-producing chords.** Under the portal they are consumed system-wide, so while armed you cannot type a capital R or P anywhere. The user's own suggested bindings are actively harmful in portal mode.

Shipped defaults, portal backend:

| Slot | Default | Note |
|---|---|---|
| pad-01 … pad-12 | `F1` … `F12` | non-printing; safe to consume |
| record-mic | **`CTRL+ALT+r`** | probed at first run |
| record-output | **`CTRL+ALT+p`** | probed at first run |
| stop-all | `CTRL+ALT+x` | |
| toggle-armed | `CTRL+ALT+s` | probed free |

`Shift+R` / `Shift+P` remain selectable with an explicit warning — they probe as free, so the app must not refuse them, only explain. And the first-run wizard states plainly: *if you want Shift+R, choose the evdev backend, where it still types.*

One-click alternate preset: **Ctrl+Shift+F1…F12** (all twelve probed free) for anyone who needs F-keys to keep working in their game.

**Arm / disarm**, two modes (Settings radio pair):

* **Mute (default).** Session stays alive, pad events are dropped. 0 ms. Keys are **still consumed**. The global toggle key works.
* **Release.** `org.freedesktop.portal.Session.Close()`. This genuinely works: closing the session destroys the `QAction`s, kglobalaccel's `destroyed` handler calls `remove(action, SetInactive)`, and `GlobalShortcutsRegistry::processKey` returns `false` for an inactive shortcut, so KWin forwards the key to the focused window. F1 goes back to Firefox. Re-arming is `CreateSession` + `BindShortcuts` — **dialog-free** (the dialog is constructed only when `newShortcutInfos` is non-empty) and ~1–3 ms, so show no spinner.

  Because there is only one session, Release also releases the toggle key. When Release mode is selected the app starts a **minimal evdev watcher bound solely to the toggle chord** (~30 LOC reusing the evdev backend with an interest set of one keycode); if `/dev/input` is unreadable, re-arming is UI-only and the settings page says so.

  Do **not** try to "clean up" by deleting the `kglobalshortcutsrc` section — that is exactly what makes the next rebind pop the dialog again. Entries stay visible but greyed in System Settings while disarmed; that is cosmetic, document it.

Plus: a coloured pill in the main window (`HOTKEYS ARMED — F1…F12 captured` / `HOTKEYS RELEASED`), and an auto-suppress rule — when our own window has focus and a `QLineEdit`/`QTextEdit`/`QPlainTextEdit` has focus, pad firing is suppressed on both backends, so renaming a group does not type a sound into your mic.

**Push-to-play is not offered.** `Deactivated` is best-effort only: `GlobalShortcutsRegistry::processKey` tracks releases through a single `m_lastShortcut` pointer that is cleared on the first release seen, so overlapping presses lose releases and autorepeat is not distinguished.

### 4.7 evdev backend (secondary)

This machine has **four** `/dev/input/event*` nodes exposing F1–F12, across **two** physical keyboards:

```
event3   Compx Nearlink Mouse Dongle            373b:10c9   has SHIFT/CTRL/ALT/META + r + F1..F12
event6   Compx Nearlink Mouse Dongle Keyboard   373b:10c9   has r + F1..F12, NO modifiers
event9   Compx 2.4G Wireless Receiver           3554:fa09   has SHIFT/CTRL/ALT/META + r + F1..F12
event13  Compx 2.4G Wireless Receiver Keyboard  3554:fa09   has r + F1..F12, NO modifiers
```

Consequences the implementation must handle:

* **Duplicate delivery.** One F1 press can surface on both nodes of a device. Dedup on `(info.vendor, info.product, keycode)` within **20 ms**.
* **Split modifier state.** `event6`/`event13` carry `KEY_R` and the F-keys but **no modifiers at all**. Track modifier state **per `(vendor, product)` pair, unioned across that pair's nodes** — per-fd tracking silently breaks Shift+R.
* Match devices by `device.name` / `device.phys`, never by path — event numbers are not stable across replug.

Single reader thread with `selectors` (never one thread per device). Autorepeat (`value == 2`) ignored. `SYN_DROPPED` → resync with `dev.active_keys()`, else one kernel queue overflow leaves a phantom stuck Shift. Hotplug via `Gio.File.new_for_path("/dev/input").monitor_directory(...)` with a 250 ms debounce (both dongles are wireless and *will* disappear).

Privacy, non-optional:

```python
def _handle(self, dev, ev):
    if ev.type != ecodes.EV_KEY:  return
    if ev.value == 2:             return
    if ev.code in MODIFIER_CODES:  ...; return
    if ev.code not in self._interest:  return    # discarded before any name lookup or format
```

`self._interest` is a `frozenset[int]` of exactly the bound keycodes. Nothing is buffered; there is no debug path that prints an `InputEvent`; `sys.excepthook` strips `_mods`/`_interest`/any `InputEvent` before a traceback reaches a log.

**Lock gate** (`hotkeys/lockgate.py`), also non-optional — without it this process sees the login password. On `org.kde.screensaver` `AboutToLock`, or logind `Lock`, or `LockedHint → true`: `sel.unregister()` + `dev.close()` on every device, so the process holds **zero** input fds. Reopen on `Unlock` / `LockedHint → false`. Poll `org.freedesktop.ScreenSaver.GetActive()` once at startup so a locked-at-launch session never opens fds. Prove it in the acceptance test with `ls -l /proc/(pgrep -f soundboard)/fd | grep /dev/input`.

**Never `EVIOCGRAB`.** It is the only way to make evdev consume keys and it grabs the *entire* keyboard exclusively — KWin stops seeing Alt+Tab and the lock screen stops receiving the password. Say so in the README so nobody "fixes" the leak this way.

Key recording for evdev bindings uses Qt's own `keyPressEvent` on the focused settings window and stores `ev.nativeScanCode() - 8` (qtwayland's `keyboard_key` does `code = key + 8`). Guard it: `sc = ev.nativeScanCode(); code = sc - 8 if sc >= 9 else None` — synthetic events report 0, and `0 - 8` as a `quint32` is 4294967288.

### 4.8 Latency and threading

Fire the audio engine **directly on the callback thread** (`MixerCore.post()` is a `collections.deque.append`, atomic under the GIL, no lock). Post only UI updates through `QMetaObject.invokeMethod(..., Qt.QueuedConnection)`. Round-tripping the trigger itself through the Qt event loop would add tens of ms whenever the waveform repaints.

Two `HotkeyBackend`s must never run at once (`manager.py` enforces it, not convention) — the sole exception is the one-key toggle watcher in Release mode. A `QLocalServer` single-instance lock is mandatory *before* any hotkey registration.

**Raising the editor after a hotkey recording**: `Activated`'s `options` may carry `activation_token`.

```python
tok = options.get("activation_token")
if tok: os.environ["XDG_ACTIVATION_TOKEN"] = tok
editor.show(); editor.windowHandle().requestActivate()
os.environ.pop("XDG_ACTIVATION_TOKEN", None)
```

Verified present in the installed `libxdg-shell.so` (6.11.1). Qt consumes and unsets the variable, so re-set it on every activation; the compositor may still reject a stale token, so treat raise-on-hotkey as best-effort.

---

## 5. Audio engine

### 5.1 Canonical buffer

```python
@dataclass
class AudioBuffer:
    data: np.ndarray      # dtype float32, shape (frames, channels), C-CONTIGUOUS
    rate: int = 48000     # ALWAYS 48000
```

* **float32** — PipeWire's internal format, GStreamer's `F32LE`, libsndfile's `dtype='float32'`, numpy's fast path. Zero conversions anywhere.
* **(frames, channels), C-contiguous** — this layout *is* interleaved in memory, so `data.tobytes()` is byte-identical to `audio/x-raw,format=F32LE,layout=interleaved`. No transpose, no reshape at the push site. Simultaneously `a[s:e]` slices time and `a[:, 0]` picks a channel, which is what the editor wants.
* **Always 48 kHz** — the graph is hard-locked (`clock.allowed-rates = [48000]`). Normalising at import means `audioresample` is a passthrough no-op in every live pipeline and "play selection" is exact integer arithmetic.
* **Channels are not normalised to stereo.** A mono mic recording stays `(N, 1)` — honest, half the memory, and the mixer upmixes for free at unity per channel. Imports with >2 channels are downmixed to 2 by ffmpeg's `-ac 2`.
* **Never clamped during editing.** float32 has ample headroom; clipping/limiting happens only at export. This is what makes `GainCommand` exactly invertible.

Memory: 48 kHz float32 stereo = **384 KB/s = 23 MB/min**; mono = 11.5 MB/min. Show it in the recording UI.

### 5.2 Playback: a persistent two-bus software mixer

Rejected the obvious alternative (one GStreamer pipeline per fired sound) for four concrete reasons: only 2 `pw_stream`s ever exist, so Discord sees one steady stream rather than streams appearing and vanishing on every keypress; a master limiter becomes five lines instead of impossible; trigger latency is deterministic (no `pw_stream` connect + format negotiation, 10–50 ms with high variance, on the hotkey path); and the editor's "play selection" becomes a numpy slice instead of flushing seeks with `GST_SEEK_FLAG_ACCURATE`.

The standard objection — Python on the audio path — was measured, not assumed. 480-frame (10 ms) block, 8 voices:

```
mix work per block:                        p50 0.054 ms
feeder wake jitter, idle:                  p99 1.05 ms   max 2.6 ms
+1 python-hammer thread (switch 5 ms):     p99 4.08 ms   max 6.5 ms
+1 python-hammer thread (switch 0.5 ms):   p99 1.86 ms   max 3.6 ms
+2 python hammers  (switch 0.5 ms):        p99 4.79 ms   max 7.8 ms
+2 numpy hammers   (GIL released):         p99 2.32 ms   max 4.1 ms
```

With a 40 ms buffer that is 5× headroom. Two rules become code-review checklist items:

1. `sys.setswitchinterval(0.0005)` at startup — measurably halves worst-case jitter.
2. **Never run an unbounded pure-Python loop on any thread.** Two non-yielding `for i in range(200000)` loops produced a **1368 ms** feeder stall. All bulk work is numpy (which releases the GIL) or on a `QThreadPool`. A synchronous pure-Python waveform-peak computation is exactly this failure.

**Pipeline — two elements, per bus:**

```
appsrc name=src is-live=false format=time do-timestamp=false block=true
       max-time=40000000 max-buffers=0 max-bytes=<frames*ch*4*4>
       caps="audio/x-raw,format=F32LE,rate=48000,channels=2,layout=interleaved"
  ! pipewiresink name=out sync=true slave-method=none max-lateness=-1
```

No `volume` element (numpy does per-sample-ramped gain, which `volume` cannot do click-free). No `audioconvert`/`audioresample` (formats already match). No `tee` (see below).

`block=true` is the load-bearing decision: `push-buffer` blocks once the queue is full, so the feeder is paced by `pipewiresink`'s consumption of the real graph clock. No wall-clock timer, no `need-data` callbacks, no drift compensation. `gst_app_src_push_internal` gates blocking on `gst_queue_status_info_is_full(..., max_buffers, max_bytes, max_time)` — all three limits are honoured, despite the stale `block` property blurb mentioning only `max-bytes`. **But `queued_time` is accumulated from the pushed buffers' PTS/duration**, so a buffer with `GST_CLOCK_TIME_NONE` duration leaves it at 0 and `max-time` never fires. Set both on every buffer, and set `max-bytes` as belt-and-braces.

**Two independent buses, not a `tee`:**

| bus | `target-object` | `node.name` | purpose |
|---|---|---|---|
| `local` | `None` | `soundboard_out_local` | preview / hear-what-you-send |
| `mic` | `"soundboard_bus"` | `soundboard_out_bus` | into the virtual-mic loopback |

`target-object=None` on the local bus makes it **follow the default sink automatically** — headset unplug is handled by PipeWire for free, no code. The mic bus's target may not exist yet or may vanish, and an independent pipeline is created/destroyed/restarted without touching the other. No cross-branch stalling (a `tee` backpressures both branches unless you add `queue leaky=downstream`, which then silently drops audio). Cost: 2 × 0.054 ms per 10 ms ≈ **1 % of one core**.

A disabled bus goes to `Gst.State.NULL` (frees the `pw_stream`, lets the sink suspend) rather than being fed silence.

**MixerCore:**

```python
class MixerCore:
    def __init__(self, block=480):
        self._events  = collections.deque()   # deque.append/popleft atomic under GIL — NO LOCK
        self._voices  = {}                    # vid -> cursor
        self._specs   = {}
        self._release = {}                    # vid -> remaining fade-out frames
        self._scratch = np.zeros((block, 2), np.float32)
        self.master, self._master_cur, self._lim_g = 1.0, 1.0, 1.0

    def post(self, ev): self._events.append(ev)     # any thread, zero contention

    def render(self, n) -> np.ndarray:
        self._drain_events()
        out = self._scratch; out[:] = 0.0
        for vid in list(self._voices):
            spec, cur = self._specs[vid], self._voices[vid]
            m = min(n, len(spec.data) - cur)
            seg, g = spec.data[cur:cur+m], spec.gain
            if seg.shape[1] == 1:                   # mono -> stereo, UNITY both sides
                s = seg[:, 0]; out[:m, 0] += s * g; out[:m, 1] += s * g
            else:
                out[:m] += seg * g
            self._apply_envelopes(out, vid, cur, m) # fade-in / release ramp, in place
            self._voices[vid] = cur + m
            if cur + m >= len(spec.data): self._retire(vid)
        self._apply_master_ramp(out)                # per-sample linear ramp, click-free
        self._limit(out)                            # one-pole safety limiter
        return out
```

Every voice gets a **2 ms fade-in and a 5 ms fade-out, unconditionally** — "play selection" starts at an arbitrary sample and clicks audibly without it. Same for retrigger-stop, voice stealing and stop-all.

**Feeder thread:**

```python
def _feed(self):
    try: os.sched_setscheduler(0, os.SCHED_RR, os.sched_param(10))
    except OSError: pass
    dur, pts = self.block * Gst.SECOND // 48000, 0
    while not self._stop.is_set():
        arr  = self._mixer.render(self.block)
        gbuf = Gst.Buffer.new_wrapped(arr.tobytes())
        gbuf.pts, gbuf.duration = pts, dur; pts += dur
        if self._appsrc.emit("push-buffer", gbuf) != Gst.FlowReturn.OK: break
```

`SCHED_RR` is grantable without root here — `RLIMIT_RTPRIO == (99, 99)` via `@audio - rtprio 99` and the user is in `audio`. Priority 10 is far below PipeWire's rt.prio 88, and with 4 cores the classic GIL priority inversion cannot deadlock. `os.sched_setscheduler(0, ...)` affects the **calling thread** on Linux, so it must be called *inside* the feeder. Wrap in `try/except OSError` and expose a "Realtime audio thread" setting (default ON, auto-disables on failure). Never hold a lock across `push-buffer`.

**Retrigger / overlap / stop-all.** Per-sound `RetriggerMode`:

* **`RESTART`** (app default) — posts `StopKey(key)` (5 ms release) then `Start`. Mashing always restarts from the top; this is Soundpad's feel.
* **`OVERLAP`** — N presses = N voices. Right for short percussive clips.
* **`TOGGLE`** — second press releases. Right for long loops.

`max_voices = 24`; overflow steals the oldest non-editor voice through its 5 ms release (never a hard cut). `stop_all()` is an *event*, so every live voice fades over 5 ms and retires while the pipelines stay up — the next sound still fires with normal latency. Editor previews use the reserved key `"__editor__"` with `RESTART`.

**Destinations:** `Dest.LOCAL` for preview and editor audition; `Dest.MIC | Dest.LOCAL` for "Play as Mic" when *Hear what I send* is on (**default ON**), else `Dest.MIC`.

### 5.3 Recording

```
pipewiresrc name=src
  ! audioconvert ! audioresample quality=6
  ! audio/x-raw,format=F32LE,rate=48000
  ! appsink name=sink sync=false max-buffers=120 drop=false emit-signals=false
```

The capsfilter comes **after** the converters and deliberately **does not constrain `channels`** — that is how the 1 ch mono mic and a 2 ch sink monitor both work through one pipeline. Read the real channel count from the first sample's caps (`sample.get_caps().get_structure(0).get_value("channels")`). Both converters are passthrough no-ops for the real devices here.

`max-buffers=120, drop=false` gives ~2.5 s of slack; if Python is starved past that, backpressure reaches `pipewiresrc` and PipeWire drops capture buffers — a visible gap, never a silent loss. `drop=true` would lose audio invisibly.

Puller thread:

```python
sample = appsink.emit("try-pull-sample", 100 * Gst.MSECOND)
buf = sample.get_buffer(); ok, mi = buf.map(Gst.MapFlags.READ)
a = np.frombuffer(mi.data, np.float32).reshape(-1, ch).copy(); buf.unmap(mi)
blocks.append(a)
meter.publish(float(np.abs(a).max()), float(np.sqrt(np.mean(a*a))))   # `level` is MISSING; numpy ~10 us
```

Length safety: `max_record_seconds` default 600, live elapsed + MB in the UI. In parallel, append every pulled block to a crash-recovery file via `sf.SoundFile(tmp, 'w', samplerate=48000, channels=ch, subtype='FLOAT')` — that file is what a "restore last recording" feature reads.

### 5.4 Import / decode

**Probe:** `ffprobe -v error -print_format json -show_streams -show_format <file>` (also feeds library metadata).

**Path A — libsndfile fast path**, when the container is one of the 26 majors libsndfile has here *and* the rate is already 48000:

```python
data, sr = soundfile.read(path, dtype='float32', always_2d=True)   # -> (N, C) f32
```

Covers WAV / WAVEX / RF64 / W64 / AIFF / AU / CAF / FLAC / OGG-Vorbis / OGG-Opus / MP3. ~2 ms for a 5 s clip, no process spawn.

**Path B — ffmpeg universal decoder** for everything else (m4a, mp4, mkv, webm, wma, anything off 48 kHz):

```fish
ffmpeg -v error -nostdin -i <file> -map 0:a:0 \
  -af aresample=resampler=soxr:precision=28:out_sample_rate=48000 \
  -ac <1 if mono else 2> -f f32le -acodec pcm_f32le -
```

Verified byte-exact (71042 frames mono → 568336 bytes stereo f32). `libsoxr` is linked into this ffmpeg build.

**On-disk decode cache:** `~/.cache/soundboard/decoded/<sha1(realpath+mtime_ns+size)>.f32` (raw interleaved float32) plus a `.json` sidecar (`{frames, channels, rate}`), loaded with `np.memmap(..., np.float32, 'r').reshape(-1, ch)`. Raw + memmap beats a normalised WAV: genuinely zero-copy, OS page cache does LRU for free, no header to parse. Capped at 2 GB with atime eviction; "clear cache" is one `shutil.rmtree`.

**Residency rule** — `render()` must never touch anything but an already-resident array:

* All hotkey-bound sounds are forced resident (`np.array(memmap)`) at startup.
* The selected group is preloaded on a `QThreadPool` within a RAM budget (default 512 MB, LRU).
* `fire()` materialises a non-resident sound **on the calling thread** (a few ms from page cache) and *then* posts the `VoiceSpec`. The audio path is never on the wrong side of a page fault.

### 5.5 Speed

**Naive resample (tape / chipmunk) is the DEFAULT; pitch preservation is a per-sound opt-in.** Three reasons: it is the effect soundboard users actually reach for at 2× and 0.5×; it is exact and artifact-free (a proper polyphase SRC, versus SoundTouch audibly smearing transients on short percussive clips); and it needs no extra element or algorithmic latency.

**Both are rendered offline and cached**, so neither costs anything at trigger time and neither ever appears in the live pipeline.

Naive — the verified caps-rate trick:

```
appsrc caps="audio/x-raw,format=F32LE,rate=<int(48000*factor)>,channels=C,layout=interleaved"
  ! audioconvert ! audioresample quality=10
  ! audio/x-raw,format=F32LE,rate=48000,channels=C ! appsink sync=false
```

Measured exact: 24000 / 72000 / 96000 Hz input caps → 95999 / 32000 / 24000 output frames from 48000. `quality=10` is a proper anti-aliased sinc; a hand-rolled numpy linear interp aliases badly at 2× *and* is slower (17–68 ms per 5 s clip).

Pitch-preserving — `pitch` from `gst-plugins-bad` (installed; `scaletempo` is missing and is not needed):

```
appsrc ! audioconvert ! pitch tempo=<factor> ! audioconvert ! audioresample
       ! audio/x-raw,format=F32LE,rate=48000,channels=C ! appsink sync=false
```

Measured exact: `tempo` 0.5 / 1.5 / 2.0 → 96000 / 32000 / 24000 frames from 48000.

Cached in the `Sound` object keyed `(factor, preserve_pitch)`; rendering is kicked off on a `QThreadPool` when the speed selector changes so the variant is warm before the first press. **If a variant is not ready when a hotkey lands, fire the 1.0× buffer immediately** — never block a hotkey on a render.

### 5.6 Volume

Three multiplicative stages, all numpy, all per-sample-ramped:

1. **Per-sound gain** — `VoiceSpec.gain`, baked in at fire time.
2. **Per-bus master** — ramped over 10 ms; independent for local and mic ("what I hear" and "what Discord hears" are genuinely different settings).
3. **Safety limiter** — per-block `abs().max()`, fast attack (0.5) / slow release (0.005), then `np.clip`. A safety net against four overlapping loud clips, not a mastering tool.

UI mapping is the cubic curve Plasma/PulseAudio use: `gain = (percent/100)**3`; tooltip shows dB. The GStreamer `volume` element is never used — it cannot ramp and would click on every slider drag.

### 5.7 Export

`python-soundfile` handles everything including MP3 — libsndfile 1.2.2 here **is** built with LAME (`ldd` shows `libmp3lame.so.0`; `sf_format_check` on `{48000, 2ch, 0x230082}` returns 1):

| Format | subtype | note |
|---|---|---|
| WAV | `PCM_16` | **default** |
| WAV | `PCM_24` / `FLOAT` | hardware match / lossless round-trip |
| FLAC | `PCM_16` / `PCM_24` | |
| OGG | `VORBIS` | |
| MP3 | `MPEG_LAYER_III` | `soundfile.write(p, d, 48000, format='MP3', subtype='MPEG_LAYER_III')` |

Only M4A/AAC goes through ffmpeg (`-c:a aac -b:a 192k`).

### 5.8 Threads, and the GStreamer bus

| thread | priority | job |
|---|---|---|
| Qt GUI | normal | UI, bus polling, meters, playhead |
| `feeder-local` / `feeder-mic` | SCHED_RR 10 | render + push |
| `recorder-pull` | normal | pull appsink samples (only while recording) |
| `QThreadPool` | normal | decode, speed pre-render, peak pyramids, cache eviction |
| hotkey callback | normal | `engine.fire()` → `deque.append` |
| `glibbus` | normal | private Gio D-Bus connection + GLib MainContext |

**`bus.add_signal_watch()` requires a GLib main loop, which PySide6 does not provide.** Do not start a second `GLib.MainLoop` for GStreamer. Poll from a 20 Hz `QTimer`:

```python
msg = bus.timed_pop_filtered(0, Gst.MessageType.ERROR | Gst.MessageType.EOS
                              | Gst.MessageType.WARNING | Gst.MessageType.STATE_CHANGED)
```

(The `glibbus` thread's MainContext exists solely for D-Bus and never touches GStreamer.)

On `GST_MESSAGE_ERROR`: set NULL, wait 250 ms, rebuild with exponential backoff to 5 s, surface a status chip. The local bus with `target-object=None` follows the default sink for free, so a headset unplug usually needs no intervention.

Startup order: `sys.setswitchinterval(0.0005)` then `Gst.init(None)`.

### 5.9 Device enumeration

`pw-dump` parsed as JSON (~15 ms, no state change) at startup, when Settings opens, on a 2 s timer while Settings is open, and after any pipeline error.

```python
for o in json.loads(out):
    if o.get("type") != "PipeWire:Interface:Node":  continue
    props = ((o.get("info") or {}).get("props") or {})     # <- the `or {}` matters
    ...
```

The `or {}` (not a `.get(k, {})` default) is required: 7 objects in today's dump have no `info` at all (SecurityContext, Profiler, five Metadata objects), and `pw-dump -m` emits removed objects with an explicit `"info": null`.

Populate: **Mic source** = `media.class == "Audio/Source"` (+ optionally `Audio/Source/Virtual`); **Output to capture** = `Audio/Sink` nodes (recorded via `stream.capture.sink`), plus `Stream/Output/Audio` for per-app capture behind an Advanced toggle. Prefer this over `GstDeviceMonitor`, which will not surface sink monitors as capture candidates and does not reliably expose `media.class` / `audio.position`.

---

## 6. UI

### 6.1 Foundation

**Bootstrap order matters** (`ui/app.py`):

```python
QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
    Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)          # BEFORE QApplication
app = QApplication(sys.argv)
app.setApplicationName("Soundboard"); app.setApplicationDisplayName("Soundboard")
app.setOrganizationName("soundboard"); app.setApplicationVersion(__version__)
app.setDesktopFileName("soundboard")          # Wayland app_id + portal identity
QLocale.setDefault(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
QIcon.setFallbackThemeName("breeze")
icons.install(app); metrics.install(app)
```

`app.setStyle(...)` is **never** called — `KDEPlasmaPlatformTheme6.so` (plasma-integration 6.7.3) already selects Breeze, kdeglobals colours, the icon theme and the font. `QLocale.setDefault` is not optional: the system locale is pt_BR, and without it `QFileDialog`, `QMessageBox` standard buttons and `QKeySequence.toString(NativeText)` come out in Portuguese while the rest of the UI is English. Use `SequenceFormat.PortableText` for hotkey display.

**`ui/icons.py` — mandatory, ~150 LOC, the single highest-value code in the UI.**

The problem is the machine's default state, not a hypothetical: the icon theme is `Papirus-Light` (`~/.local/share/icons/Papirus-Light`, `Inherits=breeze,hicolor`), which contains **2 of the 34** action icons this app needs. The other 32 resolve to **Breeze light**, whose SVGs are literally

```xml
<style type="text/css" id="current-color-scheme">.ColorScheme-Text { color:#232629; }</style>
<path class="ColorScheme-Text" fill="currentColor" .../>
```

on a window background of `rgb(30,34,51)`. Black on black. Qt Widgets apps get no `KIconLoader` recolouring (`kiconthemes` is KF6 C++ with no PySide6 bindings).

Qt's SVG module *does* have a real CSS engine (`QSvgStyleSelector`, `QSvgCssHandler::parseStyleSheet`) and *does* resolve `currentColor`. The colour is simply wrong deterministically, because `currentColor` resolves against the document's own `color` property, which the embedded stylesheet pins to the light-theme charcoal. So the fix is one substitution, no DOM walk:

```python
CLASS_RE = re.compile(r'\.(ColorScheme-[A-Za-z]+)\s*\{[^}]*?color\s*:\s*(#[0-9a-fA-F]{3,8})')

def _recolour(svg_text: str, pal: QPalette, group: QPalette.ColorGroup) -> str:
    style = _find_style_block(svg_text, id_="current-color-scheme")     # slice the <style> element
    def sub(m): return m.group(0).replace(m.group(2), _colour_for(m.group(1), pal, group).name())
    return svg_text.replace(style, CLASS_RE.sub(sub, style))
```

Class → palette mapping (counted across `/usr/share/icons/breeze`: `ColorScheme-Text` 13355, `-Accent` 2034, `-NegativeText` 991, `-Background` 507, `-PositiveText` 491, `-ButtonText` 444, `-NeutralText` 190, `-Highlight` 4):

| class | source |
|---|---|
| `ColorScheme-Text` | `WindowText` (`HighlightedText` when `Mode.Selected`) |
| `ColorScheme-ButtonText` | `ButtonText` (`HighlightedText` when Selected) |
| `ColorScheme-Background` | `Window` (`Highlight` when Selected) |
| `ColorScheme-Highlight` / `-HighlightedText` | `Highlight` / `HighlightedText` |
| `ColorScheme-Accent` | `QPalette.ColorRole.Accent` (value 21, Qt 6.6+, defaults to `Highlight`) |
| `-PositiveText` / `-NeutralText` / `-NegativeText` | kdeglobals `[Colors:View] ForegroundPositive/Neutral/Negative`, fallbacks `#27AE60` / `#F67400` / `#DA4453` |

Then `QSvgRenderer(QByteArray(svg.encode()))` → `QImage(size*dpr, Format_ARGB32_Premultiplied)` filled transparent → `setDevicePixelRatio(dpr)` → `QPixmap.fromImage`. Build `QIcon` with `Mode.Normal` / `Mode.Disabled` (Disabled group) / `Mode.Selected`.

Other rules:

* **Detect colourful icons.** If the SVG has no `id="current-color-scheme"` block (Papirus folder/mimetype icons), use it unchanged — recolouring would flatten it to a single-colour blob.
* **Theme chain:** BFS from `QIcon.themeName()` over `index.theme` `Inherits=` across `QIcon.themeSearchPaths()`, always appending `breeze`, `breeze-dark`, `hicolor`.
* **Cache key must include `pal.cacheKey()`**, or a light/dark switch serves stale black icons. LRU-capped at 512.
* **Live theme following: do NOT connect `QApplication.paletteChanged`** — deprecated since Qt 6.0 with an explicit replacement, and shiboken exposure of deprecated signals is build-dependent. Install an event filter on the `QApplication` and handle `QEvent.Type.ApplicationPaletteChange` (and override `changeEvent` + `QEvent.Type.PaletteChange` in custom widgets), then clear the cache and re-`setIcon()` everything registered via `icons.themed(obj, name)` (which holds `QPointer`s). Optional second source: portal `org.freedesktop.portal.Settings.SettingChanged` for `org.freedesktop.appearance` (`color-scheme`, `accent-color`).
* **Size lookup, not path lookup.** `dialog-close` and `dialog-cancel` exist **only at 24**; `dialog-error/-information/-warning` live in `status/`, not `actions/`; `preferences-desktop-theme` lives in `preferences/32`. Resolve through the theme chain by name and let Qt rescale — never glob `/usr/share/icons/breeze/actions/22/*`.
* `ui/icons_builtin.py` carries ~30 inline Breeze SVGs (LGPL, compatible) for the actions the app cannot function without, through the same recolour path.

**`ui/metrics.py`** — Kirigami 6.28's own defaults, so spacing matches the rest of Plasma: `gridUnit` = `round(QFontMetricsF(font).height())` (≈18 with Noto Sans 10), `SMALL/MEDIUM/LARGE = 4/6/8`, `RADIUS = 5`, durations `50/100/200/400`, tooltip delay 700. `AnimationDurationFactor` is read from kdeglobals (**0.7071** here) and watched with `QFileSystemWatcher`; `dur(200)` → 141. If the user selects "Instant", the factor is 0 and **every animation call site must jump straight to the final state** (`if metrics.dur(x) == 0: apply_final(); return`) or widgets get stuck mid-transition.

**Zero global QSS.** No `app.setStyleSheet()`, no widget `setStyleSheet()`. A global stylesheet disables Breeze's own hover/focus animations and breaks palette propagation — it is precisely how a Qt app stops looking native. Custom look comes from `QPalette`, `QStyle` primitives called from `paintEvent`, and per-widget properties. Icon sizes from `style().pixelMetric(PM_ToolBarIconSize)` (22) / `PM_SmallIconSize` (16).

**Single instance:** `QLocalServer` named `soundboard-{uid}`; a second launch writes `raise\n` and exits; the running instance does `show(); raise_(); windowHandle().requestActivate()`. Under Wayland a cold second process has no activation token, so KWin may only flash the task entry — document it.

### 6.2 Main window

```
MainWindow(QMainWindow)   1200x760 default, 980x620 minimum, geometry+state in QSettings
├─ menuBar()          hidden by default; Ctrl+M toggles (hamburger takes over when hidden)
├─ QToolBar "main"    TopToolBarArea, movable=False, PreventContextMenu
├─ addToolBarBreak(TopToolBarArea)
├─ QToolBar "record"
├─ centralWidget: QVBoxLayout(0,0,0,0; spacing 0)
│    ├─ InlineMessage banner            (hidden; animated maximumHeight)
│    ├─ QStackedWidget  [0] SoundboardPage  [1] SettingsPage     stretch 1
│    └─ TransportBar                     fixed height 3*gridUnit + 2*MEDIUM (~66)
└─ no QStatusBar (never call self.statusBar())
```

**Main toolbar** (TextBesideIcon): New Group `folder-new` `Ctrl+Shift+N` · Import Sounds… `document-import` `Ctrl+I` · ─ · stretch · search `QLineEdit` (clear button, leading `edit-find`, width 18×gridUnit, 120 ms debounce, `Ctrl+F`) · Settings `settings-configure` `Ctrl+,` **checkable**, switches the stacked page · hamburger `application-menu` `F10` (`InstantPopup`; a 20-line hand-rolled KHamburgerMenu, since KF6 has no PySide6 bindings).

**Record toolbar:**

```
[● Record Mic] [● Record Output] [ 00:00.0 mono ]
| [audio-input-microphone] [micCombo 15*gu] [LevelMeter 56x8]
| [audio-speakers-symbolic] [monitorCombo 15*gu] [LevelMeter 56x8]
—— stretch ——
[Mic → Virtual mic ▸ checkable] [StatusPill "Virtual mic: Active"]
```

Device combos elide with `ElideMiddle`, put the full `node.name` in the tooltip and in `UserRole`, and are matched by `node.name` — never index. The record bar auto-hides on the Settings page.

`RecordButton(QToolButton)`: checkable, `media-record`, and while checked paints a pulsing filled circle in `#DA4453` (Breeze Pomegranate — semantic, deliberately not themed) driven by a reversing `QVariantAnimation` over `dur(1200)`; at `dur == 0` it draws static. Arming one disables the other (no simultaneous recordings in v1). Arming *Record Output* raises the InlineMessage about muted local playback, with a "Keep local playback" action button.

**SoundboardPage** — `QSplitter(Horizontal, childrenCollapsible=False, handleWidth=1)`:

*GroupSidebar* — `QTreeView`, `headerHidden`, `rootIsDecorated=False`, `NoFrame`, `uniformRowHeights`, `ScrollPerPixel`, `DropOnly`, `EditKeyPressed|SelectedClicked` (F2 rename). Rows: **All Sounds** (`audio-x-generic`) · **Recently Recorded** (`chronometer`) · a `GROUPS` section header (`NoItemFlags`, caption font, uppercase, secondary colour) · user groups (`folder-sound`, reorderable). Footer bar with `list-add` / `list-remove` / `edit-rename` autoRaise buttons and a 1 px top separator. The KDE sidebar look comes from a palette trick — `Base := Window`, `AlternateBase := Window`, `setAutoFillBackground(True)` — which **must be re-applied in `changeEvent(QEvent.Type.PaletteChange)`** or it is silently undone by a theme switch. `GroupDelegate` calls `super().paint()` (so Breeze's selection gradient and hover animation apply) then draws a right-aligned sound count.

*SoundListPane* — a `GroupHeader` (title font name + caption meta "24 sounds · 6:12 total" + a Sort menu) over a `QStackedLayout` of `QTreeView` / `EmptyState`.

`SoundListModel(QAbstractTableModel)` over a `QSortFilterProxyModel`:

| # | Header | Content | Delegate |
|---|---|---|---|
| 0 | Name | recoloured `audio-x-generic` (or `emblem-warning` if missing) + editable name | `SoundNameDelegate` |
| 1 | Duration | `0:03.4`, right-aligned, mono via `Qt.FontRole` | default |
| 2 | Hotkey | `F1` / `Ctrl+F3` / `—`, centred | `HotkeyPillDelegate` |

`SoundNameDelegate` calls `super().paint()` then, when `R.Playing`, draws a 3 px highlight bar at the row's left edge (alpha animated 140↔255 over 1.4 s) and a 2 px progress line along the bottom scaled by `R.Progress`. That one touch is what makes the list feel alive. `HotkeyPillDelegate` splits on `+` and draws each token as a rounded `Button`-filled chip with a `Mid` border.

Header: col 0 `Stretch`, cols 1–2 `Fixed` (5×gu, 6×gu), `setStretchLastSection(False)`, sort indicator shown. `ExtendedSelection`, `DragOnly` out (drops go to the sidebar), `acceptDrops` for external URLs.

External drag-drop import paints a 2 px dashed rounded rect inset `LARGE` in `pal.highlight()` plus a centred *"Drop to add to «Memes»"* label, from the viewport's `paintEvent` guarded by a `_drag_active` flag.

**Double-click = Play as Mic. Space = Preview locally.** This asymmetry is deliberate — but a careless double-click broadcasts into a live Discord call, so the tooltip is explicit and the first double-click of a session shows a one-time confirmation.

Row context menu: Preview `Space` · Play as Mic `Return` · ─ · Assign Hotkey… · Rename `F2` · Move to Group ▸ · ─ · Open Containing Folder · Remove from Library `Del` · Delete File… `Shift+Del` · ─ · Properties…

**TransportBar:**

```
[▶ Preview] [🎙 Play as Mic (default)] [🎧 hear-locally toggle] [■ Stop]
| SpeedSelector | NowPlayingWidget | —stretch— | MixerStrip
```

`SpeedSelector` is a `QFrame(StyledPanel, Sunken)` containing four `autoRaise` checkable `QToolButton`s in a `QButtonGroup` — under Breeze that reads as a native segmented control and inherits Breeze's hover animation, with no QSS and no custom painting. `0.5× / 1× / 1.5× / 2×`, `Ctrl+1..Ctrl+4`. The "Preserve pitch" checkbox lives in Settings → Audio; the selector tooltip states the active mode.

`NowPlayingWidget` shows an animated 3-bar equalizer glyph, an elided name, `0:02 / 0:05` in mono caption, and a 2 px progress line. Its 33 ms timer is **started on play and stopped on stop** — never free-running (this is a laptop). Same rule for the 16 ms playhead timer, the level-meter timer and the record pulse.

`VolumeSlider` = mute `QToolButton` (icon picked from the value) + `QSlider` (6×gu wide) + mono percent label. Cubic perceptual curve; dB in the tooltip; middle-click toggles mute (Plasma convention); wheel adjusts by `singleStep * wheelScrollLines()` clamped to ±5. Muted appearance uses **`QGraphicsOpacityEffect(opacity=0.45)`**, not a `paintEvent` opacity override — `QSlider::paintEvent` constructs its own `QStylePainter(this)`, so an outer painter has no effect and merely triggers *"A paint device can only be painted by one painter at a time"*, dropping the style draw entirely.

`MixerStrip` holds Master / Mic / Board sliders and **collapses into a `QWidgetAction` inside a `QMenu`** below 1080 px width, restoring above 1140 (hysteresis, or it thrashes during a resize).

**InlineMessage** (~90 LOC KMessageWidget clone): rounded rect filled `semantic.withAlphaF(0.12)` with a `0.45` border, icon + wrapped label + optional action button + close; reveal animated on `maximumHeight` over `dur(200)`. One visible at a time. Used for: virtual-mic down, `/dev/input` unreadable, capability-probe gaps, import failures, output-recording feedback, and the first-run *"In Discord, select Soundboard Virtual Microphone and turn OFF Krisp / Noise Suppression, or your sounds will be filtered out."*

**SettingsPage** — hand-rolled KPageWidget: a `QListWidget` nav (fixed 12×gu, `Base := Window`) beside a `QStackedWidget` of `QScrollArea`s. Each page is a column of `QGroupBox`es with `QFormLayout` (`WrapLongRows`, labels right-aligned, `ExpandingFieldsGrow`, horizontal spacing `LARGE`, vertical `MEDIUM`) capped at `maximumWidth 40*gridUnit (~720)` and centred — without the cap the forms look grotesque at 1200 px.

Pages: **Audio Devices** (`audio-card`) · **Virtual Microphone** (`audio-input-microphone`) · **Hotkeys** (`input-keyboard`) · **Recording** (`media-record`) · **Library** (`folder-sound`) · **Appearance** (`preferences-desktop-theme`, fallback `configure`) · **About** (`help-about`, listing detected PySide6/Qt/Python/GStreamer/PipeWire versions and the capability-probe result in mono).

Virtual Microphone page carries: Enable · Display name · **Channels: Stereo (default) / Mono** · Mix my microphone in + gain · Bus trim (±12 dB) · status panel with node names, `StatusPill`, Restart, Copy diagnostics.

Hotkeys page renders two variants (§4): under the portal the Trigger column is **read-only**, fed from `trigger_description`, live-updated from `ShortcutsChanged`, with a per-row **Change in System Settings…** button calling `ConfigureShortcuts`; under evdev a real `HotkeyEdit` recorder. Both carry the honest banner about key consumption.

Page-switch animation: opacity 0→1 + 8 px rise over `dur(200)`, `OutCubic`, with `setGraphicsEffect(None)` on finish so it costs nothing at rest; skipped entirely at `dur == 0`.

### 6.3 Editor window

```python
class EditorWindow(QDialog):
    setWindowFlag(Qt.WindowType.Window, True)
    setWindowModality(Qt.WindowModality.WindowModal)     # transient, KWin places it
    setWindowTitle("Recording 2026-08-13 14:22 — Editor[*]")
    resize(1000, 620); setMinimumSize(760, 460); setSizeGripEnabled(True)
```

**Never call `move()`** — Wayland gives the app no control over window position. `[*]` is Qt's modified marker, driven from `undo_stack.cleanChanged` → `setWindowModified(not clean)`.

```
QVBoxLayout(0,0,0,0; spacing 0)
├ QToolBar            Undo | Redo ‖ Delete Selection | Crop to Selection ‖ Gain… | Fade In |
│                     Fade Out | Normalize ‖ Snap to zero crossings (checkable, default ON) ‖
│                     Zoom In/Out/Fit/To Selection ‖ —stretch— | selection readout (mono)
├ WaveformView        stretch 1, minimumHeight 180
├ TransportRow        [▶ Play All] [▶| Play Selection] [■ Stop] [🔁 Loop] |
│                     0:02.130 / 0:07.904 | —stretch— | Zoom slider | Preview volume
├ SaveRow             Name: [QLineEdit] Group: [QComboBox + "＋ New group…"] [Normalize on export]
└ QDialogButtonBox    Save (Accept, default) | Save As… (Action) | Cancel
```

Undo/Redo actions come from `stack.createUndoAction(self, "Undo")` / `createRedoAction(...)`, which maintain both text ("Undo Delete Selection") and enabled state; `icons.themed(act, "edit-undo")` attaches the recoloured icon. `QDialogButtonBox` gives the platform-correct button order under Breeze — do not lay the buttons out by hand.

`Esc` is overridden explicitly: **stop playback → clear selection → cancel-with-confirmation**, in that order, because `QDialog` otherwise swallows it as `reject()`. Cancel and `closeEvent` funnel through the same dirty guard (`Save | Discard | Cancel`, default Save).

Save As uses the **portal/native** file dialog — `QFileDialog.getSaveFileName(...)` with **no** `DontUseNativeDialog`.

**`editor/peaks.py` — numpy peak pyramid.** `BASE = 256`, `RATIO = 4`; each level stores `(bin_size, mins, maxs, rms)` shaped `(nbins, nchan)` float32 and is built from the previous, so total cost is O(n) with a small constant. A 10-minute 48 kHz stereo recording (28.8 M frames) costs ≈ 3.6 MB and ≈ 100 ms to build; anything over 2 s of audio builds on a `QThreadPool` behind an indeterminate progress bar.

Per-column extraction is the hot path:

```python
spp   = (f1 - f0) / ncols
lvl   = largest level with lvl.bin <= spp        # else raw samples, bin_ = 1
edges = f0 + np.arange(ncols + 1) * spp
starts = np.clip((edges[:-1] / bin_).astype(np.int64), 0, len(src_min) - 1)
cmin = np.minimum.reduceat(src_min, starts, axis=0)
cmax = np.maximum.reduceat(src_max, starts, axis=0)
crms = np.maximum.reduceat(src_rms, starts, axis=0)
```

`reduceat` raises `IndexError` if any index ≥ `len(array)`, so `starts` must be clipped and non-decreasing. When `starts[i] >= starts[i+1]` it returns `src[starts[i]]` — the single nearest bin, which is exactly the desired behaviour when zoomed past one bin per column. Do not "fix" it.

Incremental update on `regionChanged(s, e)` (gain/fade/normalize, length unchanged) recomputes only bins `[s//bin, ceil(e/bin))` per level, cascading from level 0. `dataReplaced` (delete/crop) forces a full rebuild **and a selection remap** — forgetting the remap leaves a selection pointing past the end and the next Delete corrupts the audio.

**`WaveformView(QAbstractScrollArea)`** — chosen over a plain `QWidget` for `viewport()`, a Breeze-styled `horizontalScrollBar()`, and consistent wheel handling. `WA_OpaquePaintEvent` on the viewport (we paint every pixel), `IBeamCursor`, `StrongFocus`, vertical scrollbar always off.

Two layers:

* **`_wave_pixmap`** — waveform + ruler + grid, `viewport().size() * dpr` with `setDevicePixelRatio(dpr)`. Invalidated on resize, zoom, scroll, `dataReplaced`, `regionChanged`, and `PaletteChange`. **Not** on selection change — building `2 × ncols` `QPointF`s costs 2–3 ms at 2000 columns, and doing that inside `paintEvent` would cap the editor at ~20 fps during playback, which is the opposite of "smooth".
* **overlay in `paintEvent`** — `drawPixmap` then: dim outside the selection with `Window @ alpha 90`, fill the selection with `Highlight @ alpha 46`, draw 1 px edge lines at `Highlight @ 210`, grab handles (3×14 rounded bars, alpha animated on hover), the playhead (1 px line + a 7 px triangle head), and the hover time guide.

**Colour choice:** the waveform is drawn in `QPalette.Text` and `Highlight` is reserved for selection and playhead. This user's `Highlight` is grey `rgb(79,82,88)` on a `Base` of `rgb(22,25,37)` — drawing the waveform in Highlight would be near-invisible. `Text` is contrasty against `Base` by definition on any scheme. Envelope polygon at alpha 150, RMS body at 235 inside it, centre line at 40, clipping strips in the semantic negative colour where `|peak| >= 0.999`.

Ruler ladder in seconds: `[0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800]`; major = first entry with `t * pps >= 72`, minor = major/5. Labels `m:ss` / `m:ss.s` / `m:ss.sss` by scale, in mono caption, secondary colour. Grid lines at majors at alpha 18.

Interaction: edge-grab within 5 px → `SizeHorCursor`; Shift extends from the far edge; a plain click sets a caret (selection only starts past a 3 px drag); middle-button pans; drag past the viewport starts a 30 ms autoscroll; `Ctrl+wheel` zooms around the cursor; plain wheel scrolls horizontally. On release, optional zero-crossing snap within ±2 ms via `np.signbit` sign changes on the channel mean — applied to the *stored* selection so the readout and the edit agree.

**Playhead at 60 fps without repainting the world:**

```python
for v in (old_playhead, new_playhead):
    if v is not None:
        x = int(self.frame_to_x(v))
        self.viewport().update(QRect(x - 5, 0, 11, self.viewport().height()))
```

Two 11 px strips per frame, served from the cached pixmap. When the playhead leaves the right 15 %, page forward by 80 % — a jump, not a smooth scroll (smooth scrolling would invalidate the pixmap every frame). Position is polled from a 16 ms `QTimer` started on `started` and stopped on `stopped`.

### 6.4 Undo/redo model

`from PySide6.QtGui import QUndoStack, QUndoCommand` (QtGui in Qt 6, not QtWidgets).

**Full-buffer snapshots are fatal** — 23 MB/min, so a 5-minute recording × 20 levels = 2.3 GB. And **`setUndoLimit()` may only be called while the stack is empty** ("Calling setUndoLimit() on a non-empty stack prints a warning and does nothing"), so trimming the stack by lowering the limit at runtime is impossible. Bound memory in the commands instead.

| Command | redo | undo | payload stored |
|---|---|---|---|
| `DeleteSelectionCommand(s,e)` | keep `data[s:e]`, splice it out | splice it back | the removed region only |
| `CropCommand(s,e)` | keep head + tail, set `data[s:e]` | reassemble | everything *outside* the selection |
| `GainCommand(s,e,f)` | `data[s:e] *= f` | `data[s:e] /= f` | **nothing** (exactly invertible in float32 **because the buffer is never clamped**; falls back to a region snapshot when `f < 1e-6`) |
| `NormalizeCommand` | scalar gain over the whole buffer | divide | the factor |
| `FadeCommand(s,e,dir,shape)` | keep `data[s:e]`, multiply by envelope | restore | the faded region only |
| `InsertSilenceCommand` | splice zeros | delete the span | nothing |

Fade envelopes over `m = e - s`, `t = np.linspace(0,1,m,dtype=np.float32)`: **Logarithmic `sin(t·π/2)` (default, smoothest)**, Linear `t`, S-curve `t*t*(3-2*t)`; fade-out is `env[::-1]`; applied as `data[s:e] *= env[:, None]`.

`cut_out` uses a **5 ms equal-power crossfade** at the join — a raw `np.concatenate` at an arbitrary sample almost always clicks, and this is the single most-noticed editor artifact.

Memory bounding:

* `stack.setUndoLimit(30)` **immediately after construction**, before any push.
* Any payload ≥ 64 MiB is spilled to a memmap in `~/.cache/soundboard/undo/` via `np.lib.format.open_memmap`. `QUndoCommand` ownership passes to C++, so `__del__` is not a reliable cleanup hook — unlink explicitly in `EditorWindow.closeEvent` **and** sweep files older than a day at startup, or the cache grows without bound.

`Gain…` is a `QWidgetAction` inside a `QMenu` on the toolbutton, not a third window — slider (±dB, centi-dB) bound bidirectionally to a `QDoubleSpinBox`, a live "Peak after gain: −1.3 dBFS" readout computed from the pyramid's coarsest level (instant even on a 10-minute file, turning negative-coloured and reading "will clip on export" above 0), a "Preview while adjusting" checkbox that loops 1.5 s of the selection through the engine's `gain=` argument without touching the buffer, and Apply.

Editor preview must copy: `engine.preview(np.ascontiguousarray(buf.data[s:e]), key="__editor__")`. `VoiceSpec.data` must be **privately owned** — the editor can mutate its buffer while the voice is reading it. A 30 s stereo selection copies in ~3 ms.

Export clamps or normalises, and only then:

```python
peak = float(np.max(np.abs(data)))
out = data * (10**(-0.1/20) / peak) if normalize and peak > 0 else np.clip(data, -1.0, 1.0)
soundfile.write(path, out, 48000, subtype=SUBTYPE[fmt])
```

"Normalize on export" auto-checks and its label turns Neutral when `peak > 1.0`, so nothing is ever silently clipped.

---

## 7. Config and state on disk

All paths resolved through `QStandardPaths` / `XDG_*` env, with these defaults:

```
~/.config/soundboard/
    settings.json         app settings (schema-versioned, atomic tmp+os.replace)
    library.json          groups, sounds, per-sound gain/speed/retrigger mode
    bindings.json         slot -> sound map + backend + evdev keycodes
    state.json            window geometry, splitter state, last group, last device names

~/.local/share/soundboard/
    library/<group>/…     audio files, when "copy into library" is on (default)
    recordings/           raw recordings before/after editing
    recovery/             incremental FLOAT WAVs written during recording (crash recovery)

~/.cache/soundboard/
    decoded/<sha1>.f32 + .json     decode cache (memmapped), 2 GB cap, atime eviction
    peaks/<sha1>.npz               optional persisted peak pyramids for long files
    undo/<uuid>.npy                undo spill memmaps, swept at startup if >1 day old

~/.local/share/applications/soundboard.desktop     (required for the portal)
~/.local/share/icons/hicolor/scalable/apps/soundboard.svg

~/.config/kglobalshortcutsrc                 KDE-OWNED. Authoritative triggers under
                                             [soundboard]. Never written by us.
```

`bindings.json`:

```json
{
  "version": 1,
  "backend": "portal",
  "app_id": "soundboard",
  "armed_on_start": true,
  "disarm_mode": "mute",
  "slots": {
    "pad-01": {
      "sound": "~/.local/share/soundboard/library/memes/airhorn.wav",
      "speed": 1.0, "preserve_pitch": false, "retrigger": "restart",
      "proposed_trigger": "F1",
      "evdev": { "code": 59, "mods": [] },
      "label_cache": "F1"
    },
    "record-mic":    { "proposed_trigger": "CTRL+ALT+r", "evdev": { "code": 19, "mods": ["CTRL","ALT"] } },
    "record-output": { "proposed_trigger": "CTRL+ALT+p", "evdev": { "code": 25, "mods": ["CTRL","ALT"] } },
    "stop-all":      { "proposed_trigger": "CTRL+ALT+x", "evdev": { "code": 45, "mods": ["CTRL","ALT"] } },
    "toggle-armed":  { "proposed_trigger": "CTRL+ALT+s", "evdev": { "code": 31, "mods": ["CTRL","ALT"] } }
  }
}
```

Rules:

* Under the portal backend `proposed_trigger` is **advisory only** — `KGlobalAccel::Autoloading` means the user's stored assignment in `kglobalshortcutsrc` wins over any new `preferred_trigger` we send for an id KDE already knows. `label_cache` is refreshed from the Bind response / `ShortcutsChanged` on every start and is purely cosmetic. Under evdev, `evdev.code`/`evdev.mods` are authoritative.
* **`SlotId` strings are frozen forever.** Renaming `pad-01` orphans the user's KDE binding and re-triggers the approval dialog.
* An unbound slot keeps its key registration (so KDE never re-prompts) and simply no-ops.
* Devices are stored as `node.name` strings. Never id, never `object.serial`.
* Every write is `tmp` + `os.replace`, with a `version` field and a forward-compatible loader.

---

## 8. Build order

Riskiest unknown first. Each milestone is independently demoable.

**M0 — Spikes (1 day). Do these before writing any application code.**
Three throwaway scripts, each ~60 lines:

1. **Monitor capture.** `pw-record --target alsa_output.usb-YOUR_HEADSET.analog-stereo -P '{ stream.capture.sink = true }' /tmp/t.wav`, then `pw-link -l` to confirm the link and `ffprobe -f lavfi -i amovie=/tmp/t.wav,astats` to confirm non-silence. Then the same through `pipewiresrc` + `appsink` + numpy peak. **This is the single biggest risk in the whole app.**
2. **Output path.** `appsrc` (440 Hz sine, `block=true`, pts+duration set) → `pipewiresink`. Confirm audible, confirm `current-level-time` is non-zero, confirm `pipeline.get_clock()`.
3. **Portal hotkey.** `Registry.Register` → `CreateSession` → `BindShortcuts` on a private `Gio.DBusConnection`, printing `pad-01` on F1 **while a fullscreen game has focus**, and confirming the game does not also see F1. Nothing else in the hotkey subsystem until this prints.

**M1 — Icons and metrics (1 day).** `ui/metrics.py` + `ui/icons.py` against a scratch window showing every icon name in a grid, in light and dark, with a live theme switch. Verify in 3 lines that rewriting `color:#232629` → `color:#ff0000` inside the style block produces a red pixmap. Everything downstream depends on this, and it is what decides whether the app looks native.

**M2 — Peaks + waveform (5 days).** `editor/peaks.py` (headless, unit-tested), then `waveform_view.py` against a fixed WAV with a fake timer-driven playhead and no engine. Pyramid level selection, pixmap cache, edge-grab selection, zoom-around-cursor, ruler ladder, narrow-rect playhead repaint. This is the piece with no library doing the work and the piece the user will judge "smooth and beautiful" on. Budget the most time here.

**M3 — Mixer + engine (3 days).** `mixer.py` and `dsp.py` are pure numpy and fully testable with no audio hardware — write the retrigger/stop-all/voice-stealing tests here first. Then `output_bus.py` ×2, `gstbus.py`, `engine.py`. Verify latency by ear and via `current-level-time`; verify driver grouping with `pw-top`.

**M4 — Recorder + decode + speed (3 days).** `recorder.py` with meters and the crash-recovery file; `decode.py` + cache; `encode.py`; `speed.py` + variant cache. Demo: record the mic, record the output, import an m4a, hear it at 2×.

**M5 — Editor (2 days).** `document.py`, `commands.py` with spill, `editor_window.py` shell, save/cancel guards, gain popup. Demo: record → edit → save → it appears in the library.

**M6 — Library + main window (4 days).** `library/*`, `sound_list.py`, `group_sidebar.py`, `soundboard_page.py`, `transport_bar.py`, `record_bar.py`, `main_window.py`. Demo: the app is fully usable by mouse.

**M7 — Virtual mic (3 days, high variance).** `routing/plan.py` (pure function, unit-tested against golden argv), `supervisor.py`, `health.py`. Then the acceptance matrix: **Discord, Chromium, Firefox, OBS** — each must list `soundboard_mic` and each must actually transmit. Measure a 1 kHz tone end-to-end through the loop to confirm unity gain, and confirm both channels carry signal (`pactl list sources | grep -A6 soundboard_mic`). Test USB headset unplug/replug mid-call.

**M8 — Hotkeys (5 days).** `glibbus.py`, `triggers.py`, `conflicts.py`, `.desktop` installer, `portal.py` (Session.Close/recreate, `ShortcutsChanged`, `NameOwnerChanged` rebuild, `activation_token`), `evdev_backend.py` (multi-device selector, per-pair modifier state, 20 ms dedup, `SYN_DROPPED` resync, hotplug, lock gate), `manager.py`, both settings UI variants, degradation ladder.

**M9 — Settings, polish, packaging (3 days).** The 7 settings pages, capability probe wiring, `saveState`/`restoreState`, empty states, tooltips, accessible names, English-under-pt_BR check, dark/light switch check, `--cleanup`, README.

**Total: ~29 focused days** to a polished v1. A usable "plays sounds into Discord via hotkey" spike is reachable in about 2 days (M0 alone).

**Acceptance tests that must pass before calling it done:**

1. Fullscreen game focused, press F5 → sound fires and the game's own F5 action does **not** (portal) / **does** (evdev).
2. Firefox focused, F1 → no Help. Switch to Release disarm → F1 opens Help again.
3. Record output while previewing a sound → the recording does not contain the preview.
4. Unplug the 2.4G receiver mid-session → F-keys still work from the other keyboard; replug → both work (evdev).
5. `Meta+L`, then `ls -l /proc/(pgrep -f soundboard)/fd | grep /dev/input` → nothing (evdev). Unlock → devices reopen.
6. `systemctl --user restart xdg-desktop-portal` → `NameOwnerChanged` fires, the app re-registers, hotkeys work with no user action.
7. Deny the KDE dialog → the app starts, shows red chips, Retry re-prompts.
8. Hold F1 for 3 s → exactly one trigger.
9. `kill -9` the GUI → no `pw-loopback` survives, `soundboard_mic` disappears from Discord.
10. Fire 8 sounds simultaneously at 2× while dragging a waveform selection → no crackle, no xruns in `pw-top`.
11. 10-minute recording, 30 edits, undo all → RSS stays bounded; the audio round-trips bit-identically through gain-then-undo.

---

## 9. Open questions for the user

Each has a recommended default that will be used if you say nothing.

1. **Virtual microphone: stereo or mono?**
   *Recommended: **Stereo** (2 ch, FL/FR).* It is an exact zero-conversion copy from the bus and preserves stereo content. The risk: a few VoIP clients read only channel 0, so a hard-panned-right sound would silently vanish. Mono guarantees everything is audible and matches the real device. Both are one setting; the acceptance matrix in M7 will tell us empirically. → **Ship Stereo, expose Mono, revisit after testing Discord.**

2. **Which key does "Play as Mic" get, and do you accept losing F1–F12 system-wide while armed?**
   *Recommended: **bare F1–F12, portal backend, disarm mode = Mute.*** With the portal, armed F1 is taken away from Firefox/Dolphin/everything until you disarm — which is exactly what makes it work in a game. If that bothers you, the one-click **Ctrl+Shift+F1…F12** preset (all twelve probed free) keeps F-keys working everywhere else.

3. **Shift+R / Shift+P for recording — you asked for these, and under the portal they are actively harmful.** They are text-producing chords, so while armed you could not type a capital R or P anywhere.
   *Recommended: **Ctrl+Alt+R / Ctrl+Alt+P** as the shipped defaults.* If you want Shift+R specifically, that is a legitimate reason to choose the **evdev** backend, where the key still types — at the cost of every F-key also reaching your game.

4. **Should imported files be copied into the library, or referenced in place?**
   *Recommended: **Copy** into `~/.local/share/soundboard/library/`.* Sounds survive moving/renaming the source and the library is portable. Reference-in-place saves disk but produces "missing file" rows the first time you reorganise Downloads.

5. **Speed: chipmunk or pitch-locked by default?**
   *Recommended: **chipmunk (naive resample)**, with a "Preserve pitch" checkbox per sound.* It is exact, artifact-free, and is the effect a soundboard 2× button is expected to produce. Pitch-locked is genuinely better only for long spoken recordings.

6. **Retrigger behaviour when you mash a key.**
   *Recommended: **Restart** app-wide, with per-sound **Overlap** and **Toggle**.* Restart matches Windows Soundpad. Overlap is right for short percussive clips; Toggle for long loops.

7. **`gst-plugins-good` — install it or not?**
   *Recommended: **install it** (`sudo pacman -S gst-plugins-good`, 2.78 MiB).* Nothing in this design needs it, but it costs almost nothing and restores `wavparse`/`wavenc`/`flacenc`/`level`/`scaletempo`/`qtdemux` as a safety net for future changes. The startup capability probe will report exactly what is present either way.

8. **Recording length cap and "restore last recording".**
   *Recommended: **10-minute cap** (230 MB stereo) with a live MB counter, and crash-recovery FLOAT WAVs written incrementally.* Raise the cap only if you actually record long sessions.

9. **App name.**
   *Recommended: **"Soundboard"**, app id `soundboard`.* "Soundpad" is the Windows product's name; using it invites confusion and a trademark problem. The app id is a **frozen persistence key** in KDE's `kglobalshortcutsrc` — changing it later orphans every hotkey binding and re-triggers the approval dialog, so it needs to be right now, not later.