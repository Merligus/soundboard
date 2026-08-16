"""What the on-screen overlay shows, with no Qt and no process management.

Kept pure so the formatting rules — which sounds qualify, their order, and the
fixed-width text — are testable headlessly. The HUD process only renders what
this produces.

Every row is padded to the *same* width on purpose. A HUD that resizes itself
whenever the group changes is distracting in peripheral vision, and a
proportional font would make the columns wander even at a fixed character
count, which is why the renderer pairs this with a monospace font.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Initial letters of the sound name to show. Short enough to stay unobtrusive
#: over a game, long enough to tell "boom" from "boing".
NAME_CHARS = 5

#: Width of the "F12" field. Padded so F1 and F12 rows align.
_PAD_FIELD = 3


@dataclass(frozen=True)
class Entry:
    """One line of the HUD."""

    pad: int
    name: str

    @property
    def text(self) -> str:
        """`F1  - aplau`, `F12 - boom `. Always the same width."""
        key = f"F{self.pad}".ljust(_PAD_FIELD)
        return f"{key} - {clip(self.name)}"


def clip(name: str) -> str:
    """First `NAME_CHARS` characters, padded so every row is equal width."""
    return name[:NAME_CHARS].ljust(NAME_CHARS)


def entries_for(lib, group_id) -> list[Entry]:
    """Hotkey-bound sounds of one group, in pad order.

    Sounds without a pad are omitted — the overlay answers "which key plays
    what", so an unbound sound has nothing to say. Ordering is by pad number
    rather than the list's sort, because the user reads this against their
    keyboard, not against the library.
    """
    out: list[Entry] = []
    for s in lib.members_of(group_id):
        pad = _pad_number(s.slot)
        if pad is not None:
            out.append(Entry(pad=pad, name=s.name))
    out.sort(key=lambda e: e.pad)
    return out


def _pad_number(slot: str | None) -> int | None:
    if not slot or not slot.startswith("pad-"):
        return None
    try:
        return int(slot.split("-", 1)[1])
    except (ValueError, IndexError):
        return None


def lines_for(lib, group_id) -> list[str]:
    """The rendered strings, ready for the HUD."""
    return [e.text for e in entries_for(lib, group_id)]
