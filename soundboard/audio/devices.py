"""Device enumeration from `pw-dump`. No Qt, no GStreamer.

Everything downstream identifies devices by **`node.name`**, never by `id` and
never by `object.serial` — both change across USB re-enumeration and suspend, so
storing either in config guarantees breakage on the first replug.

Two rules here come straight out of spike 1b, and both prevent silent data loss:

* **Never build a capture target by appending `.monitor`.** That name exists only
  in the PulseAudio compat layer. PipeWire resolves it to nothing and falls back
  to the *default* sink, so you record a device the user did not choose, with no
  error anywhere. Recording a sink's output means targeting the **bare sink
  name** plus `stream.capture.sink="true"`.
* **Always pass the device's native channel count into the caps.** With
  `channels` left open, `pipewiresrc` negotiates mono even from a stereo monitor
  and the loss happens upstream of any converter, so nothing can recover it.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass

SINK = "Audio/Sink"
SOURCE = "Audio/Source"
VIRTUAL_SOURCE = "Audio/Source/Virtual"


@dataclass(frozen=True)
class DeviceInfo:
    """One PipeWire audio node the user could pick."""

    node_name: str            # the stable identifier — persist THIS
    description: str
    media_class: str
    channels: int
    rate: int | None
    node_id: int              # volatile; for diagnostics only
    is_default: bool = False
    is_ours: bool = False     # one of the app's own nodes

    @property
    def is_sink(self) -> bool:
        return self.media_class == SINK

    @property
    def is_source(self) -> bool:
        return self.media_class.startswith(SOURCE)

    @property
    def label(self) -> str:
        base = self.description or self.node_name
        return f"{base} (default)" if self.is_default else base

    def __str__(self) -> str:
        return f"{self.label} [{self.node_name}] {self.channels}ch"


def _run(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return r.stdout
    except (subprocess.SubprocessError, OSError):
        return ""


def _channels_from(info: dict) -> int:
    """Native channel count, from whichever field this node actually carries."""
    props = info.get("props", {}) or {}
    for key in ("audio.channels", "node.channels"):
        v = props.get(key)
        if isinstance(v, int) and v > 0:
            return v
    # Fall back to the negotiated format, then to the port count.
    params = info.get("params", {}) or {}
    for entry in (params.get("Format") or []):
        if isinstance(entry, dict):
            ch = entry.get("channels")
            if isinstance(ch, int) and ch > 0:
                return ch
    pos = props.get("audio.position")
    if isinstance(pos, (list, tuple)) and pos:
        return len(pos)
    n = info.get("n-output-ports") if info.get("direction") == "output" else None
    return n if isinstance(n, int) and n > 0 else 2


def _rate_from(info: dict) -> int | None:
    props = info.get("props", {}) or {}
    v = props.get("audio.rate") or props.get("node.rate")
    if isinstance(v, int):
        return v
    if isinstance(v, str) and "/" in v:      # e.g. "1/48000"
        try:
            return int(v.split("/")[-1])
        except ValueError:
            return None
    for entry in (info.get("params", {}) or {}).get("Format") or []:
        if isinstance(entry, dict) and isinstance(entry.get("rate"), int):
            return entry["rate"]
    return None


def default_sink_name() -> str:
    return _run(["pactl", "get-default-sink"]).strip()


def default_source_name() -> str:
    return _run(["pactl", "get-default-source"]).strip()


def enumerate_nodes(dump_json: str | None = None) -> list[DeviceInfo]:
    """Parse `pw-dump`. Pass `dump_json` to parse a fixture instead of running it."""
    from ..routing.plan import OWNED_NODES

    raw = dump_json if dump_json is not None else _run(["pw-dump"])
    if not raw.strip():
        return []
    try:
        objects = json.loads(raw)
    except json.JSONDecodeError:
        return []

    d_sink, d_source = default_sink_name(), default_source_name()
    out: list[DeviceInfo] = []
    for o in objects:
        if o.get("type") != "PipeWire:Interface:Node":
            continue
        info = o.get("info") or {}
        props = info.get("props") or {}
        mc = props.get("media.class")
        if mc not in (SINK, SOURCE, VIRTUAL_SOURCE):
            continue
        name = props.get("node.name")
        if not name:
            continue
        out.append(DeviceInfo(
            node_name=name,
            description=props.get("node.description") or props.get("node.nick") or "",
            media_class=mc,
            channels=_channels_from(info),
            rate=_rate_from(info),
            node_id=o.get("id", -1),
            is_default=(name == d_sink or name == d_source),
            is_ours=name in OWNED_NODES,
        ))
    return out


def sinks(nodes: list[DeviceInfo] | None = None) -> list[DeviceInfo]:
    return [d for d in (nodes if nodes is not None else enumerate_nodes()) if d.is_sink]


def sources(nodes: list[DeviceInfo] | None = None) -> list[DeviceInfo]:
    return [d for d in (nodes if nodes is not None else enumerate_nodes()) if d.is_source]


def find(node_name: str, nodes: list[DeviceInfo] | None = None) -> DeviceInfo | None:
    for d in (nodes if nodes is not None else enumerate_nodes()):
        if d.node_name == node_name:
            return d
    return None


def normalise_target(node_name: str, nodes: list[DeviceInfo] | None = None) -> str:
    """Strip a PulseAudio `.monitor` suffix down to the real sink `node.name`.

    Users paste these, and older guides recommend them. Silently accepting one
    would make the app record the default device instead of the chosen one, so
    the suffix is stripped whenever doing so names a real sink.
    """
    if not node_name.endswith(".monitor"):
        return node_name
    bare = node_name[: -len(".monitor")]
    return bare if find(bare, nodes) else node_name


@dataclass(frozen=True)
class CaptureTarget:
    """Everything a `pipewiresrc` needs to capture one device."""

    node_name: str
    channels: int
    capture_sink: bool        # True => record a sink's output (its monitor ports)

    @property
    def stream_properties(self) -> dict[str, str]:
        """Props for `pipewiresrc`. Values are strings on purpose.

        `stream.capture.sink` must be the **string** `"true"`: the GStreamer
        element stringifies values with `g_value_transform`, and GLib renders a
        real boolean as `"TRUE"`, which SPA's strcmp-based parser rejects.
        """
        props = {
            "media.class": "Stream/Input/Audio",
            "node.name": "soundboard_rec",
        }
        if self.capture_sink:
            props["stream.capture.sink"] = "true"
        return props

    def caps(self, rate: int = 48000) -> str:
        """Caps string with the channel count pinned — see spike 1b."""
        return (f"audio/x-raw,format=F32LE,rate={rate},"
                f"channels={self.channels},layout=interleaved")


def capture_target(node_name: str,
                   nodes: list[DeviceInfo] | None = None) -> CaptureTarget:
    """Build a capture target for a mic *or* a sink, resolving both traps.

    Recording a sink means: bare sink name + `stream.capture.sink`, at the
    sink's own channel count.

    Raises `LookupError` when the node does not exist. This is deliberately
    **not** a graceful degradation: `pipewiresrc` aimed at a nonexistent node
    silently falls back to the default device, so guessing here means recording
    something the user did not choose and reporting success. An earlier version
    returned a stereo sink-capture guess, and it turned a broken end-to-end test
    into a passing one. Callers must catch this and say the device is gone.
    """
    nodes = nodes if nodes is not None else enumerate_nodes()
    name = normalise_target(node_name, nodes)
    dev = find(name, nodes)
    if dev is None:
        raise LookupError(
            f"no PipeWire node named {node_name!r} — refusing to capture, "
            "because PipeWire would silently record the default device instead")
    return CaptureTarget(name, max(1, dev.channels), capture_sink=dev.is_sink)
