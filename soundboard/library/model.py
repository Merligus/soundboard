"""The library: groups, sounds, and their on-disk form.

Deliberately free of Qt and of audio decoding, so it can be tested headlessly and
so loading the library at startup does not decode every file. A `Sound` carries
cached metadata (duration, channels) and decodes **lazily** on first use — with a
few hundred sounds, decoding eagerly would make startup unusable.

Ids are stable strings, never list positions: they key hotkey bindings and
persist across reorderings and renames.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from ..audio.format import AudioBuffer
from ..audio.mixer import Retrigger

SCHEMA_VERSION = 1

#: Virtual groups. Not stored; computed from the sound list.
ALL_SOUNDS = "__all__"
RECENT = "__recent__"
UNGROUPED = "__ungrouped__"
VIRTUAL_GROUPS = (ALL_SOUNDS, RECENT, UNGROUPED)


class SortMode(str, Enum):
    """How the sound list is ordered. Values are frozen — they persist."""

    HOTKEY = "hotkey"
    NAME = "name"
    DURATION = "duration"
    ADDED = "added"

    @property
    def label(self) -> str:
        return {
            SortMode.HOTKEY: "Hotkey",
            SortMode.NAME: "Name",
            SortMode.DURATION: "Duration",
            SortMode.ADDED: "Date added",
        }[self]


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def slot_index(slot: str | None) -> int:
    """Pad number for sorting. Unassigned sorts last, never interleaved."""
    if not slot:
        return 10_000
    if slot.startswith("pad-"):
        try:
            return int(slot.split("-", 1)[1])
        except (ValueError, IndexError):
            return 9_999
    return 9_999


def sort_key(mode: "SortMode"):
    """A key function for `sorted()`. Every key ends in the lowered name, so
    ties are broken deterministically rather than by list position."""
    if mode == SortMode.HOTKEY:
        # F1..F12 numerically — a plain string sort gives F1, F10, F11, F2.
        return lambda s: (slot_index(s.slot), s.name.lower())
    if mode == SortMode.DURATION:
        # Unknown duration is -1; push it last instead of pretending it is 0.
        return lambda s: (s.duration < 0, s.duration, s.name.lower())
    if mode == SortMode.ADDED:
        return lambda s: (-s.added_at, s.name.lower())
    return lambda s: s.name.lower()


@dataclass
class Sound:
    """One entry in the library. `buffer` is populated on demand."""

    path: Path
    name: str
    id: str = field(default_factory=new_id)
    group_id: str | None = None
    #: Cached so the list can render without decoding. -1 means unknown.
    duration: float = -1.0
    channels: int = 0
    gain: float = 1.0
    speed: float = 1.0
    preserve_pitch: bool = False
    retrigger: Retrigger = Retrigger.RESTART
    #: Hotkey slot id ("pad-01"…) or None.
    slot: str | None = None
    added_at: float = 0.0

    _buffer: AudioBuffer | None = field(default=None, repr=False, compare=False)

    # -- audio ------------------------------------------------------------
    @property
    def loaded(self) -> bool:
        return self._buffer is not None

    @property
    def buffer(self) -> AudioBuffer | None:
        return self._buffer

    def attach(self, buf: AudioBuffer) -> None:
        """Cache a decoded buffer and refresh the metadata from it."""
        self._buffer = buf
        self.duration = buf.seconds
        self.channels = buf.channels

    def release(self) -> None:
        self._buffer = None

    @property
    def missing(self) -> bool:
        return not self.path.exists()

    # -- persistence ------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "path": str(self.path),
            "group_id": self.group_id,
            "duration": round(self.duration, 4),
            "channels": self.channels,
            "gain": round(self.gain, 5),
            "speed": self.speed,
            "preserve_pitch": self.preserve_pitch,
            "retrigger": self.retrigger.value,
            "slot": self.slot,
            "added_at": self.added_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Sound | None":
        path = d.get("path")
        if not path:
            return None
        try:
            retrigger = Retrigger(d.get("retrigger", "restart"))
        except ValueError:
            retrigger = Retrigger.RESTART
        return cls(
            path=Path(path),
            name=str(d.get("name") or Path(path).stem),
            id=str(d.get("id") or new_id()),
            group_id=d.get("group_id"),
            duration=float(d.get("duration", -1.0)),
            channels=int(d.get("channels", 0) or 0),
            gain=float(d.get("gain", 1.0)),
            speed=float(d.get("speed", 1.0)),
            preserve_pitch=bool(d.get("preserve_pitch", False)),
            retrigger=retrigger,
            slot=d.get("slot"),
            added_at=float(d.get("added_at", 0.0)),
        )


@dataclass
class Group:
    name: str
    id: str = field(default_factory=new_id)
    order: int = 0

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "order": self.order}

    @classmethod
    def from_dict(cls, d: dict) -> "Group | None":
        if not d.get("name"):
            return None
        return cls(name=str(d["name"]), id=str(d.get("id") or new_id()),
                   order=int(d.get("order", 0)))


class Library:
    """Groups and sounds, with lookup and ordering. No I/O of its own."""

    def __init__(self) -> None:
        self.groups: list[Group] = []
        self.sounds: list[Sound] = []
        #: Display order for the sound list. A view preference, but it lives
        #: with the library so it survives a restart like everything else.
        self.sort_mode: SortMode = SortMode.NAME
        self.sort_reverse: bool = False

    # -- groups -----------------------------------------------------------
    def add_group(self, name: str) -> Group:
        order = max((g.order for g in self.groups), default=-1) + 1
        g = Group(name=name.strip() or "New group", order=order)
        self.groups.append(g)
        return g

    def group(self, group_id: str) -> Group | None:
        return next((g for g in self.groups if g.id == group_id), None)

    def rename_group(self, group_id: str, name: str) -> bool:
        g = self.group(group_id)
        if g is None or not name.strip():
            return False
        g.name = name.strip()
        return True

    def remove_group(self, group_id: str, delete_sounds: bool = False) -> list[Sound]:
        """Remove a group. Its sounds are ungrouped, or returned for deletion.

        Never silently drops sounds: they become ungrouped by default, so a
        mis-click cannot lose the user's library.
        """
        g = self.group(group_id)
        if g is None:
            return []
        members = [s for s in self.sounds if s.group_id == group_id]
        if delete_sounds:
            for s in members:
                self.sounds.remove(s)
        else:
            for s in members:
                s.group_id = None
        self.groups.remove(g)
        return members if delete_sounds else []

    def reorder_groups(self, ordered_ids: list[str]) -> None:
        pos = {gid: i for i, gid in enumerate(ordered_ids)}
        for g in self.groups:
            g.order = pos.get(g.id, g.order)
        self.groups.sort(key=lambda g: g.order)

    def sorted_groups(self) -> list[Group]:
        return sorted(self.groups, key=lambda g: (g.order, g.name.lower()))

    # -- sounds -----------------------------------------------------------
    def add_sound(self, sound: Sound) -> Sound:
        self.sounds.append(sound)
        return sound

    def sound(self, sound_id: str) -> Sound | None:
        return next((s for s in self.sounds if s.id == sound_id), None)

    def by_path(self, path: Path) -> Sound | None:
        return next((s for s in self.sounds if s.path == path), None)

    def remove_sound(self, sound_id: str) -> Sound | None:
        s = self.sound(sound_id)
        if s is not None:
            self.sounds.remove(s)
        return s

    def members_of(self, group_id: str | None) -> list[Sound]:
        """Which sounds belong to a real or virtual group, unordered."""
        if group_id == ALL_SOUNDS or group_id is None:
            return list(self.sounds)
        if group_id == RECENT:
            return sorted(self.sounds, key=lambda s: s.added_at,
                          reverse=True)[:20]
        if group_id == UNGROUPED:
            return [s for s in self.sounds if s.group_id is None]
        return [s for s in self.sounds if s.group_id == group_id]

    def in_group(self, group_id: str | None,
                 mode: SortMode | None = None,
                 reverse: bool = False) -> list[Sound]:
        """Sounds in a group, in display order.

        With no `mode`, each group falls back to its *natural* order: newest
        first for Recently Recorded, alphabetical everywhere else. The view
        passes the user's chosen sort explicitly — the library does not read
        `sort_mode` here, so a caller that just wants the sounds is never at
        the mercy of a UI preference.
        """
        items = self.members_of(group_id)
        if mode is None:
            mode = (SortMode.ADDED if group_id == RECENT else SortMode.NAME)
        return sorted(items, key=sort_key(mode), reverse=reverse)

    def count_in(self, group_id: str) -> int:
        return len(self.members_of(group_id))

    def move_to_group(self, sound_ids: list[str], group_id: str | None) -> int:
        target = None if group_id in (None, ALL_SOUNDS, UNGROUPED) else group_id
        n = 0
        for sid in sound_ids:
            s = self.sound(sid)
            if s is not None:
                s.group_id = target
                n += 1
        return n

    # -- hotkey slots -----------------------------------------------------
    def assign_slot(self, sound_id: str, slot: str | None) -> None:
        """Bind a sound to a pad. A slot maps to at most one sound."""
        if slot is not None:
            for s in self.sounds:
                if s.slot == slot and s.id != sound_id:
                    s.slot = None
        s = self.sound(sound_id)
        if s is not None:
            s.slot = slot

    def for_slot(self, slot: str) -> Sound | None:
        return next((s for s in self.sounds if s.slot == slot), None)

    # -- persistence ------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "version": SCHEMA_VERSION,
            "groups": [g.to_dict() for g in self.sorted_groups()],
            "sounds": [s.to_dict() for s in self.sounds],
            "sort": {"mode": self.sort_mode.value,
                     "reverse": self.sort_reverse},
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Library":
        lib = cls()
        sort = d.get("sort")
        if isinstance(sort, dict):
            try:
                lib.sort_mode = SortMode(sort.get("mode", SortMode.NAME.value))
            except ValueError:
                lib.sort_mode = SortMode.NAME      # written by a newer app
            lib.sort_reverse = bool(sort.get("reverse", False))
        for gd in d.get("groups") or []:
            if isinstance(gd, dict):
                g = Group.from_dict(gd)
                if g is not None:
                    lib.groups.append(g)
        known = {g.id for g in lib.groups}
        for sd in d.get("sounds") or []:
            if not isinstance(sd, dict):
                continue
            s = Sound.from_dict(sd)
            if s is None:
                continue
            # A sound pointing at a group that no longer exists becomes
            # ungrouped rather than invisible.
            if s.group_id is not None and s.group_id not in known:
                s.group_id = None
            lib.sounds.append(s)
        return lib

    @property
    def missing_sounds(self) -> list[Sound]:
        return [s for s in self.sounds if s.missing]
