# Round 6 (2026-08-15)

## 18. Shortcut defaults reshuffled, overlay polish — ✅ DONE

New shipped defaults, all four at the user's request:

| Slot | Was | Now |
|---|---|---|
| `record-output` | `Ctrl+Alt+P` | **`Ctrl+Alt+R`** |
| `record-mic` | `Ctrl+Alt+R` | **`Ctrl+Alt+P`** |
| `stop-all` | `Ctrl+Alt+X` | **`Caps Lock`** |
| `toggle-overlay` | ``Ctrl+Alt+` `` | **`Ctrl+Alt+O`** |

R/P are deliberately **not** mnemonic — R is the more comfortable key and the
output recording is the commoner action. Only `preferred_trigger` changed; the
slot ids and their handlers are untouched, so nothing had to move in the UI.

### Changing a default does not change an existing binding
`preferred_trigger` is advisory. KDE stores the active binding per slot id in
`kglobalshortcutsrc` and its value wins, which is the whole reason slot ids are
frozen. On a machine that has already registered, the new defaults apply to
**nothing** — the stored line still reads `record-mic=Ctrl+Alt+R,...`.

Two ways out, neither of which involves writing to `kglobalshortcutsrc` (it is
KDE-owned, and editing it under a running KDE can lose other apps' shortcuts):

* **Fix Hotkeys…** in the toolbar, which opens KDE's own editor.
* KDE's sanctioned reset for one component, verified present on Plasma 6.7:
  `qdbus6 org.kde.kglobalaccel /component/soundboard org.kde.kglobalaccel.Component.cleanUp`
  then re-enable hotkeys. The approval dialog reappears, which is expected.

Caps Lock as a *trigger key* rather than a modifier was already proven to work:
this machine's `kglobalshortcutsrc` showed the user had bound it manually
(`stop-all=CapsLock\tCtrl+Alt+X`). Note the portal **consumes** it, so while
hotkeys are armed Caps Lock stops toggling caps.

### The overlay ignores clicks
`WA_TransparentForMouseEvents` is intra-app only — clicks were landing on the
HUD and dying there. The fix is the **`Qt::WindowTransparentForInput`** window
flag, which QtWayland turns into an empty **input region** on the surface, so
the compositor routes pointer events to whatever is underneath. Re-verified by
screenshot that the surface still renders with it set.

### Opacity is a slider
Five checkable percentage items became one `OpacitySlider` in the same menu, via
`QWidgetAction` — the right control for a continuous value, and it matches the
mixer's volume strips. Dragging previews live but only writes `settings.json` on
release; saving per `valueChanged` would be a disk write per pixel of travel.
The minimum is clamped above zero: a fully invisible HUD looks like a broken one
and cannot be found again to turn back up.

## 17. On-screen overlay, Discord-style — ✅ DONE

`Ctrl+Alt+\`` shows the **current group's** hotkey-bound sounds on top of whatever
is running, one fixed-width row per pad:

```
F1  - boom
F3  - aplau
F12 - Cazal
```

Names are clipped and padded to 5 characters and the `F12` field to 3, so the box
never changes width when the group changes — a HUD that resizes itself in
peripheral vision is worse than one that wastes a few pixels. Corner (4) and
opacity are in the Overlay toolbar button's menu and persist in `settings.json`,
which is the first thing to use that file.

### Not the technique Discord uses
Discord and Steam inject into the game's GL/Vulkan swapchain via `LD_PRELOAD`,
because on Windows nothing above the app can reach exclusive fullscreen. That is
fragile, breaks per game, and trips anti-cheat — and it is why **Discord's overlay
does not work on Linux at all**.

Wayland makes it unnecessary. `zwlr_layer_shell_v1` has an `overlay` *layer* that
sits above fullscreen windows; it is what Plasma's own volume OSD uses. A plain
always-on-top window would **not** work: Wayland has no client-side stacking, and
KWin puts fullscreen above the "keep above" layer.

### Why it is a separate process
`LayerShellQt::Shell::useLayerShell()` switches the shell integration for the
**whole process**. Calling it in the main app would turn the main window and every
dialog into anchored panels. So `soundboard.overlay` is spawned as a child, fed
one JSON object per line on stdin carrying the complete state each time — no
incremental protocol, so a dropped message self-corrects and the child can be
restarted at any point. It exits on EOF, and `closeEvent` stops it first: a HUD
left above every window with no owner would be a genuinely bad failure.

### Reaching a C++ API from PySide6
LayerShellQt has no Python bindings, but its API is `Q_PROPERTY`-based:

```python
lib = ctypes.CDLL("libLayerShellQtInterface.so")
lib._ZN12LayerShellQt5Shell13useLayerShellEv()
addr = lib._ZN12LayerShellQt6Window3getEP7QWindow(ptr)
ls = shiboken6.wrapInstance(addr, QObject)   # now a plain QObject
ls.setProperty("layer", 3)                   # LayerOverlay
```

Two things measured rather than assumed:

* **Enum properties can be written but not read.** `property("layer")` raises
  `Can't find converter for 'LayerShellQt::Window::Layer'`. Write-only.
* **Anchors are read when the surface is created**, so changing corner means
  hiding and re-showing the window, not just setting a property.

`keyboardInteractivity` is `None`, so the HUD never takes focus — the game keeps
receiving every key, including the pads the HUD is describing.

### The toggle key
Originally `CTRL+ALT+grave`, changed to **`CTRL+ALT+o`** — backtick was a bad
choice on a pt_BR layout, where that physical key is labelled `'` / `"`. The
grave entry has been removed from `triggers.py`, restoring its no-punctuation
rule: under the portal a key name is a *keysym* resolved against the active
layout, while the evdev code is *positional*, so punctuation is the one place
the two backends can disagree.

### Verification
Formatting, settings and the pipe protocol are covered headlessly
(`tests/test_overlay.py`). The compositor side cannot be — `spikes/overlay_layer.py`
drives the real process through all four corners and an opacity sweep against a
live session. Confirmed by screenshot that it renders above a normal window.
**Still unverified: above a genuine fullscreen game** — that needs a game running.

---

# Round 5 (2026-08-15)

## 15. Renaming a group did nothing — ✅ FIXED

Only ever broken for groups that **contain sounds**, which is why it looked
total rather than intermittent: an empty group renamed fine.

The sidebar row's display text carries the sound count — `Effects  (3)`. The
rename button stripped that suffix with `setText()` before opening the editor,
which changed the item's text, which emitted `itemChanged`, which the handler
read as a genuine rename. `MainWindow` then rebuilt both views, and
`GroupSidebar.refresh()` calls `tree.clear()` — destroying the very item whose
editor was about to open. The next line, `editItem(item, 0)`, then hit a deleted
C++ object:

```
RuntimeError: libshiboken: Internal C++ object (QTreeWidgetItem) already deleted.
```

PySide swallows an exception raised inside a slot, so the button silently did
nothing. An empty group has no `(n)` suffix, `setText` was a no-op, Qt skipped
the signal, and the whole chain never started.

Three changes, each of which alone would have prevented it:

* The real group name now lives in its own item role, and the tree subclass
  strips the count in `edit()` — so **every** trigger (F2, the button, the
  context menu) opens an editor showing `Effects`, not `Effects  (3)`.
  `QTreeWidgetItem` cannot do this the obvious way: it **aliases `EditRole` onto
  `DisplayRole`** (verified — setting one reads back through the other).
* `_on_item_changed` compares against the stored name and returns early when
  nothing changed, so a no-op edit can never trigger a rebuild.
* `_rename_current` no longer touches the text at all.

## 16. Sortable sound list — ✅ DONE

By **Hotkey**, **Name**, **Duration** or **Date added**. Click a column header
(click again to reverse), or use "Sort by" in the list's or the header's context
menu. The choice persists in `library.json`.

### A hand-arranged "Custom" mode was built and then removed
Shipped in the first pass with drag-to-reorder and `Ctrl+Up`/`Ctrl+Down`, and
withdrawn after testing: the keyboard nudge moved *the whole selection* rather
than one row, because the list is `ExtendedSelection` and a nudge re-selected as
it went. Reordering also fought the list's existing drag-out-to-regroup gesture —
the same drag had to mean two different things depending on a mode flag.

Deliberately **not** replaced with a fixed version. Every remaining sort is
*computed*, which is what makes the whole feature cheap: no `order` field on
`Sound`, no persistence of positions, no interaction with drag-and-drop, and the
list is identical on every machine that loads the same library. Should this come
back, it needs its own gesture (a dedicated drag handle column) rather than
overloading row drag, and single-row-only keyboard moves.

`SortMode` no longer has a `CUSTOM` member, and `Library.from_dict` maps the
retired `"custom"` value back to `NAME` — a library saved during the window
where it existed still loads.

`setSortingEnabled` stays **off** and the header only *reports* the sort. Letting
the widget sort would order the items as strings — `F1, F10, F11, F2` for
hotkeys, and `"0:04.1"` lexically for durations — and the result would survive
neither a refresh nor a restart. Sorting is a library operation; the view asks
for an order and renders it.

Details worth remembering:

* **Unassigned hotkeys and unknown durations sort last**, not first. Duration is
  `-1` when unknown, which would otherwise pose as the shortest sound.
* Every sort key ends in the lowered name, so ties are stable rather than
  falling back to insertion order.
* Membership is resolved *before* sorting, so "Recently Recorded" still means
  the 20 newest even while sorting by name.
* `Library.in_group()` with no mode keeps its old contract — natural order per
  group, newest-first for Recent. Only the view passes the user's preference, so
  no non-UI caller is at the mercy of a view setting.
* The list keeps `DragDrop` in every mode — it also accepts audio files dropped
  in from a file manager, and restricting the drag-drop mode would have silently
  killed that.

---

# Round 4 (2026-08-14)

## 13. Eight playback speeds — ✅ DONE
`0.25 · 0.5 · 0.75 · 1 · 1.25 · 1.5 · 1.75 · 2`.

`SPEEDS` order is now part of the user-visible contract: index *n* maps to the `speed-{n+1}` hotkey,
so appending is safe but **reordering re-maps the user's keys**.

## 14. Global speed shortcuts `Ctrl+Alt+1…8` — ✅ DONE
Registered with KDE as eight new slots (`speed-1`…`speed-8`), so speed can be changed **from inside a
game** without alt-tabbing. Verified live: all 24 shortcuts bound, and `Ctrl+Alt+1` then a pad plays
191 997 frames of a 48 000-frame sound (4× longer), `Ctrl+Alt+8` plays 24 000 (half).

Probed `Ctrl+Alt+1..8` as free before committing to them — and they are *not* the `Ctrl+Alt+F-key`
range, which is the kernel VT switch that would drop the user to a text console. KDE's desktop
switching here uses `Ctrl+F1`, so there is no clash.

The same `Ctrl+Alt+N` keys are also in-app shortcuts, so one set of keys works whether or not the
window has focus. They live on the *widget*, not on the buttons, so they keep working in compact mode
where the buttons are hidden.

### Layout: the selector had to become collapsible
Eight segments need ~325 px and made the transport bar demand **1080 px** — overflowing even the
default 1040 px window, let alone the 860 px minimum. The selector now collapses to a single
`Speed 1×` menu button below 1120 px and expands again above 1180 px. The gap is deliberate
hysteresis: a single threshold flip-flops while dragging a resize handle.

### Threading
The global handler runs on the hotkey thread, so it sets the value the audio path reads immediately
(a pad pressed right after must pick up the new speed) but touches the widget only through a queued
signal — a `QWidget` must never be mutated off the GUI thread.

---

# Round 3 (2026-08-14, tested in a real game/call)

## 9. No icon on the app in the menu — ✅ FIXED (and I had caused part of it)
Two causes, one of them self-inflicted:

* The icon was installed **only** as `scalable/apps/soundboard.svg`. Some launchers and panels only
  look in the fixed-size directories. Now rasterised to **8 PNG sizes** (16–256) as well.
* Worse: `install` ran `gtk-update-icon-cache` on `~/.local/share/icons/hicolor`, which has **no
  `index.theme`** (the theme is defined by the system copy and merely extended there). That produced a
  664-byte cache indexing almost nothing — and a present-but-empty cache is *worse than none*, because
  loaders trust it and stop scanning the disk. It was plausibly hiding the user's 26 other icons in
  that tree (Steam, Wine apps) too.

  `_fix_icon_cache()` now refreshes the cache only when it can be built correctly, and otherwise
  **removes** it. Verified afterwards that `steam_icon_*` icons still resolve.

## 10. Only one input device: voice OR soundboard, never both — ✅ NOT A CODE BUG
Proven working, then proven why it looked broken:

* Mic mixing **does** work. Fed a synthetic 660 Hz "voice" into a fake mic, captured
  `soundboard_mic`, got 660 Hz at peak 0.168 — mic and soundboard both present.
* The user's actual microphone produces **digital silence**: peak 0.0, rms 0.0, confirmed with
  `pw-record` independently of any app code, while software mute is off and volume 100 %. The device
  reports `HW_MUTE_CTRL`, so a hardware mute (headset button / boom) is the likely cause.

The app now **checks the mic on enabling the virtual mic** and warns explicitly instead of leaving it
to be discovered mid-call, with a persistent "⚠ mic silent" chip.

## 11. Cannot hear friends in a call — ✅ FIXED (design flaw)
`soundboard_bus` must be a sink for our stream to play into, so it appears in **every application's
output list** as "Soundboard Bus". Selecting it there sends that app's audio into the soundboard
instead of the speakers — which is exactly "I can't hear my friends".

* Renamed to **"Soundboard Bus (internal — do not use as output)"**.
* `priority.session = 0` / `priority.driver = 0`, so WirePlumber never auto-selects it as default.
* The app now watches the default sink and shows a **modal warning** if it ever becomes the bus,
  naming the fix.

Note the default sink was *not* being hijacked automatically on this machine — this was a manual
selection made plausible by the friendly name. Hence fixing the name, not just the priority.

## 12. Hotkey ignores the selected speed — ✅ FIXED
Two bugs stacked:

* The speed selector wrote to the **selected sound only**, so pressing F7 used *that* sound's stored
  speed (1.0 by default). It is now a **global** playback speed, applied to hotkeys too.
* `engine.fire` only *peeks* for a rendered speed variant and falls back to 1× rather than blocking a
  keypress — correct, but nothing ever rendered the variant for pads, so they were permanently 1×.
  Changing speed now **warms the variants** for every pad-bound sound on a background thread.

Verified: with 2× selected, a pad fires a 24000-frame variant of a 48000-frame sound.

---

# Follow-ups

Raised by the user after testing the running app. Kept here rather than only in the session task
list, because that list does not survive across sessions.

---

# Round 2 (2026-08-14, second test pass)

## 5. Double-click should Play as Mic — ✅ DONE (was a bug, not a missing feature)
## 6. Play as Mic must also come out of my speakers, for feedback — ✅ DONE (same bug)

These were already implemented, and both were broken by **one** line in `main_window._play()`:

```python
if dest & Dest.MIC and not self.vmic.is_healthy():
    self._note("Enable the virtual mic first, …")
    return          # <- played NOTHING
```

Verified in isolation that double-click *does* emit `play_mic`, and that `Dest.MIC` *does* route to
both buses (local peak 0.3). The guard above simply bailed before either could happen, so with the
virtual mic disabled, Play as Mic and double-click were silent and looked unimplemented.

**Refusing to make any sound was the wrong call.** Now: it always plays locally, and warns only that
nothing is being *sent*. Also added a visible **Hear** toggle so the local feedback is discoverable
and can be switched off for a live call.

## 7. Hotkeys don't work — ✅ DONE (they were genuinely not built)

Now wired. **Enable Hotkeys** in the toolbar registers all 16 shortcuts with KDE; assign a pad to a
sound via right-click → Assign Hotkey…, and it fires from any application.

Verified live: 16 of 16 bound, `consumes_keys=True`, and `pad-01` → audio peak 0.4 through the real
dispatch path. No dialog appeared, because KDE had already approved the app id during spike 3 and
remembers it.

### The bug this shook out — a second instance of spike 3's deadlock

`CreateSession got no response`, identical to spike 3's first attempt but for a subtler reason. A
`signal_subscribe` is dispatched on whatever `MainContext` was **thread-default when the subscription
was made**. The bus thread iterates its own context, but the handshake ran on the Qt main thread, so
the subscription attached to the *global default* context — which nothing iterates. The Response was
delivered nowhere and the wait timed out.

Fix: `GLibBus.invoke()` schedules work onto the bus thread's context via an idle source and waits, and
every `subscribe()` goes through it. The blocking `call_sync` stays on the caller's thread, so the
loop remains free to dispatch the reply.

**Rule: in this app, every GLib signal subscription must be made on the bus thread.** Anything else
looks correct and silently never fires.

Also fixed: a plain `NameError` (`QApplication` was used in `main_window.py` without being imported),
which only surfaced because the integration test drove the real toolbar action.

## 8. Stop shortcut should be `/` — ✅ DONE
There was no Stop shortcut at all. Now bound to `/`.

---

# Round 1 (2026-08-14, first test pass)

## 1. Delete / remove imported sounds — ✅ DONE (2026-08-14, with M6)

Shipped as two distinct actions, because conflating them loses files:

* **Remove from Library** (`Del`) — forgets the entry, leaves the file on disk.
* **Delete from Disk…** (`Shift+Del`) — unlinks, after a confirmation naming the count.

Multi-select works; both are also in the right-click menu. Three guards worth keeping in mind:

* A file **outside** the library folder is never unlinked, even on "Delete from Disk" — a
  referenced-in-place file belongs to the user. The UI reports that it was kept.
* Cancelling the confirmation changes nothing at all (asserted in tests).
* Removing a sound **frees its hotkey pad**, or the pad would fire nothing forever.

## 2. Keyboard shortcuts help — ✅ DONE
Toolbar **Shortcuts** button, or `Ctrl+?`. Reads the **live** bindings: in-app keys come off the
`QAction`/button objects, global hotkeys from the backend (so it shows what KDE actually assigned,
including reassignments made in System Settings). A test changes an action's shortcut and requires the
panel to follow, so it cannot silently rot into a stale table.

`F1` is not used for help — it is `pad-01`, and the portal *consumes* it, so it could never arrive.

Originally bound (for reference):

| | |
|---|---|
| `Ctrl+I` | Import sounds |
| `Ctrl+E` | Edit selected |
| `Space` | Preview locally |
| `Enter` | Play as mic |
| `Ctrl+1..4` | Speed 0.5× / 1× / 1.5× / 2× |
| `Del` | Delete selection (editor) |
| `Ctrl+Shift+X` | Crop to selection (editor) |
| `Ctrl+0` | Fit waveform (editor) |
| `Ctrl+Z` / `Ctrl+Shift+Z` | Undo / redo (editor) |

Build it to read the **live** bindings (`QAction.shortcut()`, and the hotkey manager once wired) rather
than a hardcoded table, or it will drift the moment global hotkeys become user-configurable.

Note: `F1` is the conventional help key but is reserved as `pad-01`, and under the portal backend it is
*consumed*, so it will never reach the app. Use `Ctrl+?` or a hamburger/toolbar entry.

## 3. App icon — ✅ DONE
`data/soundboard.svg`, installed to `~/.local/share/icons/hicolor/scalable/apps/soundboard.svg`.

A 2×2 pad grid with one warm "active" pad on a Breeze-blue body. Rendered at 16/22/32/48/64/128 px
against both a light and a dark background and inspected; a 2×3 variant was tried and rejected because
it goes mushy at 16 px, which is where the icon mostly lives.

**Correction to the original plan: the icon is deliberately NOT theme-aware.** The plan said to use
Breeze `ColorScheme-*` classes, but that is wrong for an *app* icon: launchers and panels draw it on
backgrounds we do not control and do not recolour app icons the way they recolour symbolic action
icons. A `currentColor` icon would render invisible in some contexts. It is self-coloured and carries
its own contrasting body instead. (Symbolic action icons inside the app still go through
`ui/icons.py`; that part of the design was right.)

## 4. Launchable from the KDE menu / favorites — ✅ DONE
Run once:

```fish
python3 -m soundboard --install
```

Installs the icon, marks `bin/soundboard` executable, writes the full desktop entry, and refreshes
`update-desktop-database` / `gtk-update-icon-cache` / `kbuildsycoca6`. `--uninstall` reverses it;
`--help` lists everything.

* `bin/soundboard` is POSIX `sh` (not bash or fish), resolves its own location through symlinks, and
  puts the project root on `PYTHONPATH` — so it works from any working directory, which a `.desktop`
  `Exec` line requires. Verified by launching the GUI from `/tmp`.
* The entry passes `desktop-file-validate`, and KDE reads back the right `Name`/`Exec`.
* It **overwrites** the same `soundboard.desktop` the portal handshake writes, rather than adding a
  second file — the portal keys hotkey persistence to that basename, so a competing entry would orphan
  every binding.
