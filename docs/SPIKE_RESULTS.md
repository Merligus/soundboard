# M0 spike results

Run on the target machine: CachyOS · Plasma 6.7.3 Wayland · PipeWire 1.6.8 · Python 3.14.6.
Every claim below is an **experimental result**, not a doc reading. Where a result contradicts
`DESIGN.md`, the result wins and the correction is stated.

Scripts: `spikes/spike1_monitor_capture.py`, `spike1b_monitor_details.py`,
`spike2_output_path.py`, `spike3_portal_hotkey.py`.

---

## Spike 1 — record what the speakers are playing  ✅ PASS

Method: play a tone into a sink, capture concurrently, and require the capture to be non-silent
**and** spectrally centred on the tone. Peak-only would pass on room noise off the microphone;
the frequency assertion is what makes this a real test.

| Test | Result |
|---|---|
| A `pw-record` bare sink name + `stream.capture.sink` | **PASS** — 440.0 Hz, peak 0.5000 |
| B `pw-record` bare name, **no** property | **silence** (peak 0.0000) — property is required |
| C `pipewiresrc` + `stream.capture.sink="true"` | **PASS** — 440.0 Hz, peak 0.5000 |
| D `pipewiresrc` targeting `<sink>.monitor` | passed — but a **false pass**, see 1b |

**Unity gain confirmed end to end:** amplitude 0.5 in, 0.5 out.

---

## Spike 1b — two surprises settled

### Correction 1: `.monitor` does not fail — it records the WRONG DEVICE, silently

`DESIGN.md` §3.4 says targeting `<sink>.monitor` fails. It does not fail. It resolves to no node
and **falls back to the default sink**, so you silently capture a different device than you asked
for, with no error anywhere.

Discriminating experiment (tone into the **non-default** HDMI sink):

| Target | Captured |
|---|---|
| `alsa_output.pci-...hdmi-stereo` (bare) | tone — ch0 440 Hz, ch1 660 Hz ✅ |
| `alsa_output.pci-...hdmi-stereo.monitor` | **silence** ❌ |
| **Control:** `...hdmi-stereo.monitor` while the tone played on the **USB** sink | **the USB tone** — proving the fallback |

The bare-name rule stands, but the consequence is worse than documented: a user recording HDMI
output would get their headset instead. Spike 1's test D only passed because the sink under test
*was* the default.

**Rule for `audio/recorder.py`:** never construct a target by appending `.monitor`. Resolve the
sink's `node.name` from `pw-dump` and pass it bare. `routing/health.py` should additionally verify
the capture node linked to the sink the user actually chose.

### Correction 2: leaving `channels` unconstrained silently drops a channel

`DESIGN.md` §5.3 leaves `channels` out of the capsfilter deliberately, so the mono mic and a
stereo monitor share one pipeline. In practice that makes **`pipewiresrc` itself negotiate mono**
— the loss is upstream of `audioconvert`, so no converter can recover it.

Tone was L=440 Hz / R=660 Hz:

| capsfilter | negotiated on the `pipewiresrc` src pad | captured |
|---|---|---|
| open (design's version) | `channels=(int)1` | ch0 440 Hz only — **right channel gone** |
| `channels=2` | `channels=(int)2` | ch0 440 Hz, ch1 660 Hz ✅ |

**Rule for `audio/devices.py` + `recorder.py`:** read the target node's native channel count from
`pw-dump` and set it explicitly in the caps. Mic → `channels=1`, sink monitor → `channels=2`.
Keep the rest of the design's reasoning (no rate/format constraint changes).

---

## Spike 2 — playback path `appsrc -> pipewiresink`  ✅ PASS (4/4)

| Test | Result |
|---|---|
| T5 `pipewiresink` has **no** `provide-clock` | **CONFIRMED** (`pipewiresrc` does have it) |
| T1/T2 `target-object` unset follows the default sink | **PASS** — audible, 208 blocks in 2.08 s |
| T3 explicit `target-object` | **PASS** |
| T6 target = nonexistent node | **CONFIRMED silent black hole** — 155 blocks accepted, no error |

**Feeder pacing — better than the design predicted.** Target 10.0 ms per 480-frame block:

```
mean 9.832   p50 9.956   p99 10.146   max 19.225   (ms)
```

`block=true` genuinely paces off the graph clock; p99 deviates 0.15 ms from target where the
design budgeted ~1 ms. The one 19.2 ms outlier is a single startup stall, well inside the 40 ms
buffer. The design's 5× headroom claim holds comfortably.

T6 is the concrete justification for `routing/health.py`: a sink pointed at a dead node reports
success forever.

### Open minor issue

`GStreamer-CRITICAL gst_caps_is_equal: assertion 'GST_IS_CAPS (caps1)' failed`, once per
pipeline. Audio is correct and timing is unaffected. Suspected `appsrc` caps-set ordering.
**To pin down before `audio/output_bus.py` is written** — not blocking.

---

## Spike 3 — GlobalShortcuts portal

| Step | Result |
|---|---|
| Private `Gio.DBusConnection` | OK |
| `.desktop` written to `~/.local/share/applications/soundboard.desktop` | OK |
| `Registry.Register("soundboard", {})` | **OK — a bare, non-reverse-DNS app id is accepted** |
| `GlobalShortcuts` version | **2** |
| `CreateSession` | OK |
| `session_handle` runtime type | **`str`** — confirms the documented `s`-not-`o` erratum |
| `BindShortcuts` reaches KDE with correct params | OK (verified in the portal journal) |
| `BindShortcuts` after approval | **OK — all 6 assigned** |
| **Key consumption** (the decisive test) | ✅ **CONFIRMED — the focused app does NOT see the key** |
| Assignment persistence across runs | ✅ `pad-01=F1,F1,...` survives; no dialog on relaunch |
| `Deactivated` delivery | arrived paired with **every** `Activated` |

All six bound on approval: `F1 F2 F3`, `Ctrl+Alt+R`, `Ctrl+Alt+P`, `Ctrl+Alt+X`.

**The portal backend is confirmed as primary.** Pressing F1 with another application focused fired
`pad-01` here and did nothing in that application. Every hotkey default chosen in the plan stands:
bare F1–F12 for pads, `Ctrl+Alt+R`/`Ctrl+Alt+P` for recording.

`Deactivated` was more reliable than the design expected — it paired with every press. The design's
warning concerned *overlapping* presses (a single `m_lastShortcut` pointer loses releases), which
this test did not exercise, so push-to-play stays out of v1 but is worth revisiting.

Cleanup note: `org.kde.kglobalaccel.Component.cleanUp()` on `/component/soundboard` is the correct
way to forget a component — it returns `true`, drops it from `allComponents`, and rewrites
`kglobalshortcutsrc` itself. Hand-editing that file does **not** work while the session is live,
because `kglobalacceld` is linked into `kwin_wayland` and never re-reads it.

### Correction 4: `isGlobalShortcutAvailable` does NOT exclude the calling component

`DESIGN.md` §4.5 implies passing our own `componentName` makes the probe ownership-aware. It is not.
Measured on the same key, before and after registering:

| State | `isGlobalShortcutAvailable(F1, "soundboard")` |
|---|---|
| nothing registered | `True` (free) |
| soundboard owns F1 (persisted) | **`False`** |

So the probe answers "is this key unclaimed by *anyone*", including us. An app that screens every
`preferred_trigger` through it on startup — which §4.5 tells you to do — would reject its own twelve
pads on the second launch and silently fall back to no bindings. The user-visible symptom would be
"hotkeys worked once, then stopped after a restart".

**Rule for `hotkeys/conflicts.py`:** read what we already own **first** (`ListShortcuts`, or the
component's `allShortcutInfos`), and screen only triggers that are *new or changed*. Never treat a
`False` for a trigger we already hold as a conflict.

### Implementation trap found the hard way

The first version deadlocked at `CreateSession` with "Response never arrived". Cause: portal
`Request::Response` and `Activated` are delivered through a **GLib main context**, and the code
blocked on a `threading.Event` without any loop iterating one — so the signal had nowhere to be
dispatched.

`DESIGN.md` §4.2 does prescribe a dedicated thread with its own `MainContext`; the failure is what
happens when that is treated as optional. Working structure:

* worker thread pushes **no** thread-default context, so its `signal_subscribe` calls attach to
  the **global default** context;
* the main thread runs `GLib.MainLoop()` over that global default context;
* portal calls are `call_sync` from the worker while the main thread dispatches signals.

`hotkeys/glibbus.py` must own this and never expose a blocking call that can be made from a thread
with no running loop.

### Correction 3: an unanswered approval dialog poisons the app id, and `BindShortcuts` then reports SUCCESS while binding nothing

Spike 3's dialog went unanswered (nobody at the keyboard) and our client timed out at 180 s. KDE
still persisted the component. `~/.config/kglobalshortcutsrc` gained:

```ini
[soundboard]
_k_friendly_name=Soundboard
pad-01=none,F1,Play sound 1          # field 1 = ACTIVE key ("none"), field 2 = default only
record-mic=none,Ctrl+Alt+R,Record microphone
...
```

Spike 3b then re-ran `CreateSession` + `BindShortcuts` with the same six ids:

```
ListShortcuts  -> all 6 present, trigger_description = ''
BindShortcuts  -> Response code=0 (SUCCESS), NO dialog, all 6 with no trigger
```

**The design said denied shortcuts are remembered and never re-prompt. Confirmed — and the return
code is `0`.** An implementation that trusts the reply code concludes hotkeys are armed and then
never fires a single one, with nothing in any log.

Consequences, all mandatory in `hotkeys/portal.py`:

* **Never treat `code == 0` as "hotkeys work."** The only source of truth is a non-empty
  `trigger_description` **per shortcut**.
* Any shortcut with an empty trigger renders as **"Not assigned — click to configure"** and its
  action calls `ConfigureShortcuts`. Re-binding is useless — it returns success and changes nothing.
* First-run flow must handle a dismissed/ignored dialog explicitly, because the app id is left in a
  state that looks fine and works never. Detect "0 of N assigned" after the first bind and show the
  recovery banner immediately rather than waiting for the user to press a dead key.
* Recovery paths: `ConfigureShortcuts`, System Settings → Shortcuts → Soundboard, or removing the
  `[soundboard]` section from `kglobalshortcutsrc`.

This is also a reason the arm/disarm **Release** mode must not be the default: it closes the session
on every disarm, and each re-arm depends on assignments surviving in KDE's config.

### KGlobalAccel conflict probe (read-only, non-interactive)

Reproduces the design's table exactly. The two TAKEN results matter — they prove the probe
discriminates rather than returning `True` blindly.

```
F1..F12 bare .......... 12/12 FREE      Ctrl+Shift+F1..F12 .... 12/12 FREE
Shift+R / Shift+P ..... FREE            Ctrl+Alt+R/P/X/S ...... FREE
Meta+F5 ............... TAKEN           Meta+Shift+S .......... TAKEN
```

---

---

## M1 — icons and metrics  ✅ PASS

`spikes/spike_m1_icons.py` measures WCAG contrast for all 39 icons the app needs, against the real
window background, comparing plain `QIcon.fromTheme()` with `ui/icons.py`.

Machine facts confirmed: icon theme `Papirus-Light`; window `#1e2233`; **`WindowText #66c2f2`** (a
custom dark scheme with blue text); `AnimationDurationFactor` **0.7071** → `dur(200) = 141`;
`gridUnit` **18** from Noto Sans 10; style `breeze`; platform `wayland`.

### Correction 5: the icon problem is real but ~10× smaller than the design claimed

`DESIGN.md` §6.1 states that 32 of 34 icons resolve to Breeze light and render "black on black", and
calls the recolouring loader "the single highest-value code in the UI". **Measured: 3 of 39 icons are
illegible with plain Qt, not 32.**

Why the design was wrong: **Qt 6.11's SVG icon engine already resolves `currentColor` against the
palette.** Most Breeze icons carry `fill:currentColor` in a `style=` *attribute* with **no `class`**
on the element, so Breeze's embedded `.ColorScheme-Text { color:#232629 }` never applies and Qt
substitutes the palette's text colour. Verified independent of plasma-integration — results are
byte-identical with `QT_QPA_PLATFORMTHEME=none`, so this is Qt, not KDE.

The three genuine failures, and why each fails differently:

| Icon | plain Qt | cause |
|---|---|---|
| `audio-headphones` | 2.43 | no `currentColor` anywhere; hardcoded greys. Qt picked the 64 px variant — Breeze ships *different implementations per size*, and the smaller one is themed |
| `emblem-warning` | 2.54 | `ColorScheme-NeutralText` (orange) — Qt ignores the class and lands on a wrong grey |
| `input-keyboard` | 2.96 | has `class` + `currentColor`, yet Qt resolves it to a grey |

### Correction 6: honouring Breeze's semantic classes can be WORSE than ignoring them

The first version of the loader **regressed** `dialog-information` from 7.86 to **2.36**. Its SVG uses
`ColorScheme-Accent`, meaning *Breeze's* blue `#3daee9`; mapping that to `QPalette.Accent` yields this
user's dark grey `#4f5258` on a dark window.

Breeze's icon classes assume Breeze's own colour scheme, so a faithful mapping is unsafe on a custom
one. `icons.py` now applies a **contrast guard**: take the semantic colour, and fall back to the plain
text colour when it would not reach 3.0:1 against the surface. `dialog-information` → **8.22**, while
a legitimately bright accent is still honoured (tested both directions).

### Final state

```
fixed by recolouring ... 3      still low contrast ... 0
already fine/colourful . 36     regressed ............ 0     missing ... 0
```

**`ui/icons.py` is kept, but on different grounds than the design gave.** It is not load-bearing for
basic legibility — Qt handles that. It earns its place by: fixing the 3 broken icons, choosing the
right *size variant* (which is what fixes `audio-headphones`), and preserving semantic colour that Qt
flattens — `media-record` stays Breeze red `#da4453`, `edit-delete`/`list-remove` stay negative-red,
`emblem-warning` stays orange. Qt recolours all of those to the text colour, losing the meaning.

If it ever needs to go, the app would remain usable with plain `QIcon.fromTheme()` plus substitute
names for those three — a fallback worth remembering, and the opposite of the design's assessment.

---

## Vertical slice — end-to-end  ✅ PASS

`spikes/spike_slice_e2e.py` proves the product's central claim by doing what Discord does: reading
`soundboard_mic` while the app plays a tone into it.

```
soundboard_mic exists, media.class=Audio/Source, 2ch, shown as "Soundboard Virtual Microphone"
play as mic  -> captured 121856 frames, peak 0.4000, dominant 440.0 Hz, BOTH channels
local preview-> peak 0.0000 in the virtual mic (no leak)
teardown     -> no nodes remain
```

### Correction 7: `media.class=Audio/Source/Virtual` SEGFAULTS pw-loopback 1.6.8

`DESIGN.md` §3.2 specifies exactly that value for the virtual microphone's playback side. On this
machine every `pw-loopback` invocation containing it **dumps core**. Bisected argument by argument:

| argv | result |
|---|---|
| bare, `--channels`, `--channel-map`, capture-side `Audio/Sink` + `node.name` | runs |
| **playback-side `media.class=Audio/Source/Virtual`** | **SEGFAULT** |
| playback-side `media.class=Audio/Source` | runs; both nodes created and stable |

Fix: emit **`Audio/Source`**, the class real microphones use, so applications list it as an input
device — which was the whole purpose of the suffix. A regression test asserts the string
`Audio/Source/Virtual` never appears in generated argv.

### Correction 8: a silent-fallback pair turned a broken test into a passing one

The first E2E run reported **"PASS — captured 440 Hz from the virtual mic"** while simultaneously
reporting that the virtual mic did not exist. Both of this codebase's documented silent fallbacks
fired together:

* `pipewiresink` with a missing `target-object` → played to the **default sink** (spike 2, T6).
* `pipewiresrc` with a missing `target-object` → captured the **default sink's monitor** (spike 1b).

So the tone went out the speakers and came back through the monitor, looking exactly like success.
Two changes make that unrepresentable:

1. **`devices.capture_target` now raises `LookupError`** for an unknown node instead of guessing a
   stereo sink-capture. Guessing meant recording a device the user never chose and calling it
   success. `Recorder` surfaces it through `.error` so the UI can say the device is gone.
2. The E2E test **hard-aborts** if the virtual mic is absent, rather than measuring anything.

The general lesson, and the reason both silent fallbacks are worth this much attention: in this stack
a missing target never errors. Any test that does not independently confirm its subject exists is
liable to measure the default device and pass.

### Open cosmetic issue

`GStreamer-CRITICAL gst_caps_is_equal: assertion 'GST_IS_CAPS (caps1)' failed`, once per pipeline at
the transition to PLAYING. Traced into `pipewiresink`'s negotiation — it is **not** caused by how we
set caps: it appears whether caps come from the `appsrc` property or a downstream `capsfilter`, and
none of the property assignments trigger it on their own. Audio is unaffected (60/60 buffers, correct
pacing, no bus error). Upstream cosmetic bug in `gst-plugin-pipewire`; not worked around, so as not
to add an element that fixes nothing.

---

## M2 — waveform editor  ✅ PASS

138 headless checks (`tests/test_editor_model.py`, `tests/test_editor_view.py`), run offscreen so real
Qt widgets, mouse events and painting are exercised without a display.

Two design claims **confirmed** on Qt 6.11: `QUndoStack` lives in `QtGui` (not `QtWidgets`), and
`setUndoLimit()` on a non-empty stack is **silently ignored** — the property reads back as `0`, so
undo depth cannot be lowered later to reclaim memory. It is therefore set immediately after
construction and memory is bounded inside the commands instead.

### Measured

| | |
|---|---|
| Peak columns, full width of a 30 s file | **0.33 ms** per query |
| Full waveform repaint, 1900 columns | **5.7 ms** (only on scroll/zoom/resize/edit) |
| Playhead move | **two 13 px strips**, no full repaint, cache untouched |

Undo payloads are regions, not buffers: deleting 0.1 s from a 10 s recording stores ~40 KB against a
3.8 MB buffer, and gain stores **nothing** (exactly invertible because editing never clamps — verified
to `<1e-6` after a multiply/divide round trip).

### Correction 9: batching `drawLines()` is SLOWER than individual `drawLine()` calls

The obvious optimization for a 1900-column waveform is one batched `drawLines(list_of_QLine)` instead
of 1900 `drawLine()` calls. Benchmarked, it is **worse**:

| approach | full repaint |
|---|---|
| individual `drawLine` in a Python loop | **5.69 ms** |
| `drawLines(list)` | 6.40 ms |
| `drawLines` with `tolist()` first | 5.76 ms |

Building 1900 `QLine` objects costs more than the batched call saves. The loop stays, with a comment
recording the measurement so it does not get "optimized" into being slower.

Worth noting against the design's own warning about unbounded Python loops on the GUI thread: 5.7 ms
of GIL-holding work is fine here, because it only runs on cache invalidation and sits well inside both
the 16 ms frame budget and the 40 ms audio queue.

### Correction 10: connecting a Qt signal to a `lambda` breaks at teardown

Hit twice, in `document.py` and `editor_window.py`, with the same signature:

```
RuntimeError: Signal source has been deleted
RuntimeError: libshiboken: Internal C++ object (PySide6.QtGui.QAction) already deleted.
```

A `lambda` gives Qt **no QObject receiver to track**, so the connection is never auto-disconnected.
The `QUndoStack` outlives the widget it updates, and every late emission raises. Tests passed while
stderr filled with tracebacks — the failure is invisible unless stderr is checked explicitly.

**Rule: connect signals to bound methods of a QObject, never to lambdas**, whenever the sender can
outlive the receiver. Both test files now assert the traceback count is zero.

### Correction 11: zoom must be clamped on resize, not just on zoom

`max_fpp` is `frames / viewport_width`, so widening the window *lowers* it. A zoom level that was
exactly "fit" before a resize then exceeds the new maximum, and the waveform draws narrower than the
viewport with dead space on the right. `resizeEvent` now clamps `fpp` to the new maximum — but
deliberately does **not** re-fit, so an explicit zoom survives a resize.

---

## Net effect on the plan

**M0 is complete. All three spikes pass; no milestone needs rethinking.**

* Capturing system output — the single biggest risk — is **retired**, at unity gain, via both
  `pw-record` and the GStreamer path the app will actually use.
* The playback path is **retired**, with more timing headroom than budgeted.
* Global hotkeys are **retired**: the portal consumes the key, so bare F1–F12 are safe and the
  chosen defaults stand unchanged.
* **Four design errors** were caught before any application code depended on them. Every one is a
  silent failure — wrong device, missing channel, success-that-binds-nothing, self-conflict — and
  each would have been painful to diagnose from a bug report.

### Mixer performance, measured (M3 core)

Design predicted p50 0.054 ms for 8 voices at 480 frames. Measured, with buffers long enough that
voices provably stay live for the whole run (an earlier run that let them expire reported a
misleadingly fast 0.0056 ms):

| Voices | p50 | p99 | max | share of the 10 ms block |
|---|---|---|---|---|
| 1 | 0.0129 ms | 0.0166 | 0.0258 | 0.13 % |
| 8 | **0.0463 ms** | 0.1065 | 0.2317 | 0.46 % |
| 24 (cap) | 0.1232 ms | 0.2226 | 0.4311 | 1.23 % |

`post()` — the call made on the hotkey callback thread — costs **0.243 µs**. The design's estimate
is validated and the "Python on the audio path" decision holds.

### Bugs the headless tests caught in our own code

* `peak_pyramid` crashed on buffers shorter than one bucket, and again on deep levels once a level
  held fewer entries than `factor`.
* The voice cap did not hold: releasing the oldest voice still left it occupying a slot for its 5 ms
  ramp, so a burst of presses drained in one block grew the voice list without bound. Graceful steal
  now falls back to outright eviction.
* Spike 3's first version deadlocked because it blocked on a D-Bus reply with no GLib main loop
  running — the failure mode `hotkeys/glibbus.py` must make structurally impossible.
