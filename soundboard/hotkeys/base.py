"""Shared vocabulary for the hotkey backends.

Slot ids are **frozen forever**. They are the persistence key in KDE's
`kglobalshortcutsrc`, so renaming `pad-01` orphans the user's binding and
re-triggers the approval dialog. Ids never encode the key, only the role.
"""

from __future__ import annotations

import enum
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable

N_PADS = 12


class Slot(str, enum.Enum):
    """Every action a global hotkey can trigger. Values are persisted."""

    PAD_01 = "pad-01"
    PAD_02 = "pad-02"
    PAD_03 = "pad-03"
    PAD_04 = "pad-04"
    PAD_05 = "pad-05"
    PAD_06 = "pad-06"
    PAD_07 = "pad-07"
    PAD_08 = "pad-08"
    PAD_09 = "pad-09"
    PAD_10 = "pad-10"
    PAD_11 = "pad-11"
    PAD_12 = "pad-12"
    RECORD_MIC = "record-mic"
    RECORD_OUTPUT = "record-output"
    STOP_ALL = "stop-all"
    TOGGLE_ARMED = "toggle-armed"
    TOGGLE_OVERLAY = "toggle-overlay"

    # Playback speed, one per entry in `audio.speed.SPEEDS`. Global so the speed
    # can be changed without leaving a game.
    SPEED_1 = "speed-1"
    SPEED_2 = "speed-2"
    SPEED_3 = "speed-3"
    SPEED_4 = "speed-4"
    SPEED_5 = "speed-5"
    SPEED_6 = "speed-6"
    SPEED_7 = "speed-7"
    SPEED_8 = "speed-8"

    @property
    def is_pad(self) -> bool:
        return self.value.startswith("pad-")

    @property
    def is_speed(self) -> bool:
        return self.value.startswith("speed-")

    @property
    def pad_number(self) -> int | None:
        if not self.is_pad:
            return None
        try:
            return int(self.value.split("-")[1])
        except (IndexError, ValueError):
            return None

    @property
    def speed_index(self) -> int | None:
        """0-based index into `audio.speed.SPEEDS`."""
        if not self.is_speed:
            return None
        try:
            return int(self.value.split("-")[1]) - 1
        except (IndexError, ValueError):
            return None


PADS = tuple(Slot(f"pad-{i:02d}") for i in range(1, N_PADS + 1))
N_SPEEDS = 8
SPEED_SLOTS = tuple(Slot(f"speed-{i}") for i in range(1, N_SPEEDS + 1))


@dataclass(frozen=True)
class ShortcutSpec:
    """One shortcut to register.

    `preferred_trigger` is advisory under the portal: KDE remembers whatever the
    user assigned and its stored value wins, so this only matters the first time
    an id is seen.
    """

    slot: Slot
    description: str
    preferred_trigger: str | None = None


def default_specs() -> list[ShortcutSpec]:
    """The shipped defaults.

    Bare F1–F12 for pads: non-printing, so consuming them system-wide is
    tolerable. `Ctrl+Alt+…` for the rest, because `Shift+R`/`Shift+P` are
    text-producing chords — under the portal they are consumed globally, which
    would stop the user typing a capital R or P anywhere while armed.
    """
    from ..audio.speed import SPEEDS

    specs = [ShortcutSpec(p, f"Play sound {p.pad_number}", f"F{p.pad_number}")
             for p in PADS]
    specs += [
        # R records the *output* and P the *mic* — the opposite of what the
        # letters suggest, and deliberate: chosen by the user, who reaches for
        # R far more often and wants it on the more comfortable key.
        ShortcutSpec(Slot.RECORD_OUTPUT, "Record system output", "CTRL+ALT+r"),
        ShortcutSpec(Slot.RECORD_MIC, "Record microphone", "CTRL+ALT+p"),
        # Caps Lock alone: a single key reachable blind, mid-game, with no
        # modifier. Under the portal it is consumed, so it stops toggling caps
        # while hotkeys are armed — see docs/TODO.md.
        ShortcutSpec(Slot.STOP_ALL, "Stop all sounds", "Caps_Lock"),
        ShortcutSpec(Slot.TOGGLE_ARMED, "Arm / disarm soundboard hotkeys",
                     "CTRL+ALT+s"),
        ShortcutSpec(Slot.TOGGLE_OVERLAY, "Show / hide the on-screen overlay",
                     "CTRL+ALT+o"),
    ]
    # Ctrl+Alt+1..8 — probed free on KDE, and NOT the Ctrl+Alt+F-key range,
    # which is the kernel VT switch and would drop the user to a console.
    specs += [
        ShortcutSpec(slot, f"Playback speed {SPEEDS[i]:g}×", f"CTRL+ALT+{i + 1}")
        for i, slot in enumerate(SPEED_SLOTS)
    ]
    return specs


def fkey_preset() -> list[ShortcutSpec]:
    """Alternate preset for users who need F-keys to keep working elsewhere."""
    specs = [ShortcutSpec(p, f"Play sound {p.pad_number}",
                          f"CTRL+SHIFT+F{p.pad_number}") for p in PADS]
    return specs + default_specs()[N_PADS:]


class Backend(str, enum.Enum):
    PORTAL = "portal"
    EVDEV = "evdev"


class HotkeyBackend(ABC):
    """A source of global hotkey events.

    `on_activated` is called with a `Slot` from whatever thread the backend runs
    on — deliberately not marshalled to the GUI thread, because a soundboard must
    fire immediately and `MixerCore.post()` is safe from any thread. Only UI
    updates go through a queued signal.
    """

    def __init__(self, on_activated: Callable[[Slot], None]):
        self.on_activated = on_activated
        self.error: str | None = None

    @abstractmethod
    def start(self, specs: list[ShortcutSpec]) -> bool:
        ...

    @abstractmethod
    def stop(self) -> None:
        ...

    @property
    @abstractmethod
    def running(self) -> bool:
        ...

    @property
    @abstractmethod
    def triggers(self) -> dict[Slot, str]:
        """What each slot is *actually* bound to. Empty string means unassigned."""

    @property
    def consumes_keys(self) -> bool:
        """True when a pressed key does NOT reach the focused application."""
        return False
