"""User preferences that are not part of the library.

Only the overlay needs these today, so this is deliberately small: a dataclass,
a loader that tolerates anything on disk, and an atomic save. Unknown keys are
preserved on load so a newer version's settings survive a round trip through an
older one.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import paths

#: Anchor positions the HUD can occupy. Frozen — they persist.
CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")

CORNER_LABELS = {
    "top-left": "Top left",
    "top-right": "Top right",
    "bottom-left": "Bottom left",
    "bottom-right": "Bottom right",
}

#: Offered in the menu. 1.0 is fully opaque.
OPACITY_STEPS = (0.3, 0.5, 0.7, 0.85, 1.0)

MIN_OPACITY = 0.1


@dataclass
class OverlaySettings:
    corner: str = "top-right"
    opacity: float = 0.85
    #: Whether the HUD was on screen when the app last closed.
    visible: bool = False

    def to_dict(self) -> dict:
        return {"corner": self.corner, "opacity": round(self.opacity, 3),
                "visible": self.visible}

    @classmethod
    def from_dict(cls, d: dict) -> "OverlaySettings":
        s = cls()
        corner = d.get("corner")
        if corner in CORNERS:
            s.corner = corner
        try:
            # Clamp rather than reject: a hand-edited 0 would make the HUD
            # invisible with no way to find it again.
            s.opacity = min(1.0, max(MIN_OPACITY, float(d.get("opacity", 0.85))))
        except (TypeError, ValueError):
            pass
        s.visible = bool(d.get("visible", False))
        return s


@dataclass
class Settings:
    overlay: OverlaySettings = field(default_factory=OverlaySettings)
    #: Anything this version does not understand, kept for the round trip.
    _extra: dict = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict:
        d = dict(self._extra)
        d["overlay"] = self.overlay.to_dict()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Settings":
        if not isinstance(d, dict):
            d = {}
        extra = {k: v for k, v in d.items() if k != "overlay"}
        ov = d.get("overlay")
        return cls(overlay=OverlaySettings.from_dict(ov if isinstance(ov, dict) else {}),
                   _extra=extra)


def load() -> Settings:
    return Settings.from_dict(paths.read_json(paths.settings_file(), {}))


def save(s: Settings) -> None:
    paths.write_json(paths.settings_file(), s.to_dict())
