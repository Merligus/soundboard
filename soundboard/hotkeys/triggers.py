"""Trigger strings: the freedesktop shortcut spec, and evdev keycodes.

The spec's format is `MOD+MOD+key`, with modifier tokens matched against an
**uppercase** table: `SHIFT CAPS CTRL ALT NUM LOGO`. Two traps in there:

* Meta/Super is spelled **`LOGO`**. `META+x` and `SUPER+x` do not parse.
* Named keys follow X keysym names, so it is `Prior`/`Next`, not
  `Page_Up`/`Page_Down`, and `space` is lowercase.

Key *names* are resolved case-insensitively by the portal, so `SHIFT+r` and
`SHIFT+R` are the same thing; lowercase is emitted for consistency.

evdev keycodes are positional while xkb keysyms are layout-dependent, so the
mapping below is restricted to keys where the two agree on this pt_BR layout:
F-keys, letters, digits and a fixed list of named keys. Punctuation deliberately
omitted — it diverges.
"""

from __future__ import annotations

#: evdev keycode -> spec modifier token. Both sides of the keyboard map to one
#: name: the user pressed "shift", not "left shift".
MODIFIER_CODES: dict[int, str] = {
    42: "SHIFT", 54: "SHIFT",          # KEY_LEFTSHIFT / KEY_RIGHTSHIFT
    29: "CTRL", 97: "CTRL",            # KEY_LEFTCTRL / KEY_RIGHTCTRL
    56: "ALT", 100: "ALT",             # KEY_LEFTALT / KEY_RIGHTALT
    125: "LOGO", 126: "LOGO",          # KEY_LEFTMETA / KEY_RIGHTMETA
}

MODIFIER_ORDER = ("LOGO", "CTRL", "ALT", "SHIFT")

#: Named keys where the evdev code and the keysym name agree.
_NAMED: dict[str, int] = {
    "escape": 1, "return": 28, "kp_enter": 96, "space": 57, "tab": 15,
    "insert": 110, "delete": 111, "home": 102, "end": 107,
    "prior": 104, "next": 109,          # NOT Page_Up / Page_Down
    "pause": 119, "scroll_lock": 70, "print": 99,
    "left": 105, "right": 106, "up": 103, "down": 108,
    "minus": 12, "equal": 13, "slash": 53,
    # Caps Lock as a *trigger key*, not a modifier. Positionally identical on
    # every layout, so unlike punctuation the two backends agree.
    "caps_lock": 58,
}

_LETTERS = {
    "a": 30, "b": 48, "c": 46, "d": 32, "e": 18, "f": 33, "g": 34, "h": 35,
    "i": 23, "j": 36, "k": 37, "l": 38, "m": 50, "n": 49, "o": 24, "p": 25,
    "q": 16, "r": 19, "s": 31, "t": 20, "u": 22, "v": 47, "w": 17, "x": 45,
    "y": 21, "z": 44,
}

_DIGITS = {"1": 2, "2": 3, "3": 4, "4": 5, "5": 6,
           "6": 7, "7": 8, "8": 9, "9": 10, "0": 11}

_FKEYS = {f"f{i}": code for i, code in enumerate(
    [59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 87, 88], start=1)}

#: Kernel/logind VT switches. `isGlobalShortcutAvailable` reports these FREE and
#: cannot see them, and pressing one drops the user to a text console.
BLOCKED_TRIGGERS = frozenset(
    f"CTRL+ALT+F{i}" for i in range(1, 13))


def keycode_for(name: str) -> int | None:
    """evdev keycode for a spec key name, or None if unmapped."""
    n = name.strip().lower()
    for table in (_FKEYS, _LETTERS, _DIGITS, _NAMED):
        if n in table:
            return table[n]
    return None


def parse_trigger(trigger: str) -> tuple[set[str], int] | None:
    """`"CTRL+ALT+r"` -> `({"CTRL", "ALT"}, 19)`. None if unmappable."""
    if not trigger:
        return None
    parts = [p for p in trigger.replace(" ", "").split("+") if p]
    if not parts:
        return None
    *mods, key = parts
    names = set()
    for m in mods:
        token = m.upper()
        if token in ("META", "SUPER"):
            token = "LOGO"          # the spec spells it LOGO
        if token not in ("SHIFT", "CTRL", "ALT", "LOGO", "CAPS", "NUM"):
            return None
        names.add(token)
    code = keycode_for(key)
    return (names, code) if code is not None else None


def format_trigger(mods: set[str] | frozenset[str], key: str) -> str:
    """Canonical spec string: `LOGO+CTRL+ALT+SHIFT+<key>`."""
    ordered = [m for m in MODIFIER_ORDER if m in mods]
    return "+".join(ordered + [key.lower()])


def is_blocked(trigger: str) -> bool:
    norm = "+".join(p.upper() for p in trigger.replace(" ", "").split("+") if p)
    return norm in BLOCKED_TRIGGERS


#: Named keys whose spec spelling reads badly when merely capitalised.
_PRETTY_KEYS = {
    "caps_lock": "Caps Lock", "scroll_lock": "Scroll Lock",
    "kp_enter": "Enter (numpad)", "prior": "Page Up", "next": "Page Down",
    "print": "Print Screen", "minus": "-", "equal": "=", "slash": "/",
}


def pretty(trigger: str) -> str:
    """Human-readable form for the UI: `CTRL+ALT+r` -> `Ctrl+Alt+R`."""
    if not trigger:
        return "—"
    out = []
    for p in trigger.replace(" ", "").split("+"):
        if not p:
            continue
        u = p.upper()
        if u == "LOGO":
            out.append("Meta")
        elif u in ("SHIFT", "CTRL", "ALT", "CAPS", "NUM"):
            out.append(u.capitalize())
        elif p.lower() in _PRETTY_KEYS:
            out.append(_PRETTY_KEYS[p.lower()])
        elif len(p) == 1:
            out.append(p.upper())
        else:
            out.append(p.capitalize())
    return "+".join(out)
