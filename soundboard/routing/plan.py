"""Turn settings into the exact `pw-loopback` command lines. Pure function.

Kept deliberately free of subprocess, D-Bus and Qt so the argv can be tested
against golden output without touching the audio graph. `supervisor.py` is the
only thing that executes what this returns.

The graph being built (design §3.1, verified in spikes 1/1b/2):

    soundboard_out_bus (our appsrc) ──► soundboard_bus (Audio/Sink)
                                             │  bridge loopback
                                             ▼
                                       soundboard_mic (Audio/Source/Virtual) ──► Discord
    real mic ──── micmix loopback ─────► soundboard_bus

Two hard-won rules encoded here:

* The **global** `--channels/--channel-map` is load-bearing. `module-loopback`
  copies channels index-for-index and does not mix, so both ends must be told to
  converge on one layout — that is what upmixes the mono headset mic to FL+FR at
  unity instead of leaving the right channel silent.
* **Never** pass `stream.dont-remix`. The upstream man page's virtual-source
  example uses it to *defeat* remixing, which is the opposite of what a
  soundboard needs, and is the most likely cause of "sound in one ear only".
"""

from __future__ import annotations

from dataclasses import dataclass, field

BUS_NAME = "soundboard_bus"
MIC_NAME = "soundboard_mic"
BRIDGE_TAG = "soundboard-bridge"
MICMIX_TAG = "soundboard-micmix"

#: Node names the app owns. Used for orphan detection after a crash.
OWNED_NODES = (BUS_NAME, MIC_NAME, "soundboard_micmix_in", "soundboard_micmix_out")
#: `--name` values, used to find and kill leftovers.
OWNED_TAGS = (BRIDGE_TAG, MICMIX_TAG)


@dataclass(frozen=True)
class RoutingSettings:
    """Everything the routing layer needs. Serialised straight from settings.json."""

    enabled: bool = True
    #: Stereo is the default: an exact zero-conversion copy from the bus that
    #: preserves stereo content. Mono is one setting away for VoIP clients that
    #: only read channel 0.
    mic_channels: int = 2
    mic_description: str = "Soundboard Virtual Microphone"
    #: Named to warn, because this sink is visible in every app's output list
    #: and selecting it there silently swallows that app's audio.
    bus_description: str = "Soundboard Bus (internal — do not use as output)"
    #: Mix the real microphone into the virtual mic so the user can still talk.
    mix_mic: bool = True
    #: PipeWire `node.name` of the real capture device. Never an id or serial —
    #: both change across USB re-enumeration and suspend.
    mic_source: str | None = None
    #: Linear gain applied to the mic branch by PipeWire (1.0 == unity).
    mic_gain: float = 1.0


@dataclass(frozen=True)
class LoopbackSpec:
    """One `pw-loopback` child process."""

    tag: str
    argv: tuple[str, ...]
    provides: tuple[str, ...]      # node.names this process is expected to create
    requires: tuple[str, ...]      # node.names that must already exist

    def __str__(self) -> str:
        return " ".join(self.argv)


def _props(pairs: dict[str, str | int | float]) -> str:
    """Render a PipeWire props dict.

    Values containing spaces are quoted; everything else is bare. This is the
    format `pw-loopback --capture-props` expects, and it is *not* shell-quoted
    here because the argv is handed to exec without a shell.
    """
    out = []
    for k, v in pairs.items():
        s = str(v)
        out.append(f'{k}="{s}"' if (" " in s or not s) else f"{k}={s}")
    return "{ " + " ".join(out) + " }"


def bridge_spec(cfg: RoutingSettings) -> LoopbackSpec:
    """The virtual mic itself: a sink whose audio reappears as a source."""
    capture = {
        "media.class": "Audio/Sink",
        "node.name": BUS_NAME,
        "node.description": cfg.bus_description,
        "media.role": "Production",
        # The bus HAS to be a sink for our stream to play into, so it shows up
        # in every application's output list. A user who selects it there sends
        # that app's audio into the soundboard instead of their speakers — which
        # is exactly how "I cannot hear my friends in a call" happens.
        #
        # It cannot be hidden outright, so make it unattractive: a session
        # priority of 0 keeps WirePlumber from ever choosing it as the default
        # sink, and the description says plainly what it is for.
        "priority.session": 0,
        "priority.driver": 0,
        # Marks it as not a real device for UIs that respect the hint.
        "device.intended-roles": "Production",
    }
    playback = {
        # `Audio/Source`, NOT `Audio/Source/Virtual`.
        #
        # The design specified `Audio/Source/Virtual`, and it **segfaults
        # pw-loopback 1.6.8** — bisected in spikes: every argv containing it
        # dumps core, and removing just that suffix leaves a stable process
        # that creates both nodes. `Audio/Source` is the class real microphones
        # use, so applications list it as an input device, which is the point.
        "media.class": "Audio/Source",
        "node.name": MIC_NAME,
        "node.description": cfg.mic_description,
        "media.role": "Production",
    }
    if cfg.mic_channels == 1:
        # Keep the global layout stereo and downmix only on the playback side,
        # so SPA's channelmix does FL/FR -> MONO instead of dropping a channel.
        playback["audio.channels"] = 1
        playback["audio.position"] = "[MONO]"

    argv = (
        "pw-loopback",
        "--name", BRIDGE_TAG,
        "--channels", "2",
        "--channel-map", "[FL,FR]",
        f"--capture-props={_props(capture)}",
        f"--playback-props={_props(playback)}",
    )
    return LoopbackSpec(BRIDGE_TAG, argv, (BUS_NAME, MIC_NAME), ())


def micmix_spec(cfg: RoutingSettings) -> LoopbackSpec | None:
    """Feed the real (mono) microphone into the bus so the user can still talk."""
    if not cfg.mix_mic or not cfg.mic_source:
        return None
    capture = {
        "node.name": "soundboard_micmix_in",
        "node.description": "Soundboard Mic Mix",
    }
    playback = {"node.name": "soundboard_micmix_out"}
    argv = [
        "pw-loopback",
        "--name", MICMIX_TAG,
        "--channels", "2",
        "--channel-map", "[FL,FR]",
        "--capture", cfg.mic_source,
        "--playback", BUS_NAME,
    ]
    if abs(cfg.mic_gain - 1.0) > 1e-6:
        playback["channelmix.min-volume"] = 0.0
        playback["channelmix.max-volume"] = max(1.0, cfg.mic_gain)
    argv.append(f"--capture-props={_props(capture)}")
    argv.append(f"--playback-props={_props(playback)}")
    return LoopbackSpec(
        MICMIX_TAG, tuple(argv),
        ("soundboard_micmix_in", "soundboard_micmix_out"), (BUS_NAME,))


def build_plan(cfg: RoutingSettings) -> list[LoopbackSpec]:
    """Ordered list of child processes to run. Empty when the mic is disabled.

    Order matters: the bridge creates `soundboard_bus`, which micmix targets.
    """
    if not cfg.enabled:
        return []
    plan = [bridge_spec(cfg)]
    mm = micmix_spec(cfg)
    if mm:
        plan.append(mm)
    return plan


def validate(cfg: RoutingSettings) -> list[str]:
    """Human-readable problems with a config, for the settings UI."""
    problems = []
    if cfg.mic_channels not in (1, 2):
        problems.append(f"mic_channels must be 1 or 2, got {cfg.mic_channels}")
    if cfg.mix_mic and not cfg.mic_source:
        problems.append("mic mixing is on but no capture device is selected")
    if cfg.mic_source and cfg.mic_source.endswith(".monitor"):
        # Spike 1b: this name resolves to nothing and silently falls back to the
        # default device, so the user would capture something they did not pick.
        problems.append(
            f"{cfg.mic_source!r} looks like a PulseAudio monitor alias; use the "
            "bare sink node.name instead")
    if cfg.mic_source in OWNED_NODES:
        problems.append(
            f"{cfg.mic_source!r} is our own node — mixing it in would feed back")
    if not cfg.mic_description.strip():
        problems.append("mic_description must not be empty")
    if cfg.mic_gain < 0:
        problems.append("mic_gain must be >= 0")
    return problems
