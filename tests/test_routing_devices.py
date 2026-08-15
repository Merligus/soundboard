"""Headless tests for routing argv generation and device resolution.

The routing tests are golden-argv tests: they assert the exact flags that spikes
1b and 2 proved necessary, so a future refactor cannot quietly drop one.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from soundboard.audio import devices as dv  # noqa: E402
from soundboard.routing import plan as rp  # noqa: E402

FAILS = []


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        FAILS.append(msg)


# A trimmed pw-dump fixture modelled on the real machine: USB headset (stereo
# sink + MONO source) and an HDMI sink.
FIXTURE = json.dumps([
    {"id": 34, "type": "PipeWire:Interface:Node",
     "info": {"props": {"media.class": "Audio/Sink",
                        "node.name": "alsa_output.usb-headset.analog-stereo",
                        "node.description": "ATK Mercury Analog Stereo",
                        "audio.channels": 2, "audio.rate": 48000}}},
    {"id": 57, "type": "PipeWire:Interface:Node",
     "info": {"props": {"media.class": "Audio/Sink",
                        "node.name": "alsa_output.pci-hdmi-stereo",
                        "node.description": "HDMI Stereo",
                        "audio.channels": 2}}},
    {"id": 46, "type": "PipeWire:Interface:Node",
     "info": {"props": {"media.class": "Audio/Source",
                        "node.name": "alsa_input.usb-headset.mono-fallback",
                        "node.description": "ATK Mercury Mono",
                        "audio.channels": 1, "audio.rate": 48000}}},
    {"id": 81, "type": "PipeWire:Interface:Node",
     "info": {"props": {"media.class": "Stream/Output/Audio",
                        "node.name": "Firefox"}}},
    {"id": 12, "type": "PipeWire:Interface:Device",
     "info": {"props": {"device.name": "not-a-node"}}},
])

MIC = "alsa_input.usb-headset.mono-fallback"
SINK = "alsa_output.usb-headset.analog-stereo"
HDMI = "alsa_output.pci-hdmi-stereo"


def test_plan_bridge():
    print("\nrouting: bridge argv")
    spec = rp.bridge_spec(rp.RoutingSettings())
    a = spec.argv
    check(a[0] == "pw-loopback", "invokes pw-loopback")
    check("--name" in a and rp.BRIDGE_TAG in a, "tagged so leftovers can be found")
    # The channel flags are what upmix the mono mic instead of silencing a side.
    check("--channels" in a and a[a.index("--channels") + 1] == "2",
          "global --channels 2 present (load-bearing)")
    check("--channel-map" in a and a[a.index("--channel-map") + 1] == "[FL,FR]",
          "global --channel-map [FL,FR] present")
    cap = next(x for x in a if x.startswith("--capture-props="))
    play = next(x for x in a if x.startswith("--playback-props="))
    check("media.class=Audio/Sink" in cap, "capture side is an Audio/Sink")
    check(f"node.name={rp.BUS_NAME}" in cap, "capture side named soundboard_bus")
    check("media.class=Audio/Source" in play,
          "playback side is an Audio/Source (appears as a mic)")
    # Regression: this exact string segfaults pw-loopback 1.6.8. Bisected in
    # spikes; the design specified it and it dumps core every time.
    check("Audio/Source/Virtual" not in " ".join(a),
          "NEVER emits Audio/Source/Virtual (segfaults pw-loopback 1.6.8)")
    check(f"node.name={rp.MIC_NAME}" in play, "playback side named soundboard_mic")
    check('node.description="Soundboard Virtual Microphone"' in play,
          "friendly description is quoted (contains spaces)")
    # The single most likely cause of "audio in one ear only".
    check("dont-remix" not in " ".join(a), "stream.dont-remix is NEVER set")
    check(spec.provides == (rp.BUS_NAME, rp.MIC_NAME), "declares the nodes it creates")
    check(spec.requires == (), "bridge depends on nothing")


def test_plan_mono():
    print("\nrouting: mono virtual mic option")
    spec = rp.bridge_spec(rp.RoutingSettings(mic_channels=1))
    play = next(x for x in spec.argv if x.startswith("--playback-props="))
    check("audio.channels=1" in play, "playback downmixes to 1 channel")
    check("audio.position=[MONO]" in play, "playback position is [MONO]")
    a = spec.argv
    check(a[a.index("--channels") + 1] == "2",
          "global layout stays STEREO so channelmix downmixes rather than drops")


def test_plan_micmix():
    print("\nrouting: mic mix argv")
    cfg = rp.RoutingSettings(mic_source=MIC)
    spec = rp.micmix_spec(cfg)
    check(spec is not None, "micmix produced when a source is set")
    a = spec.argv
    check(a[a.index("--capture") + 1] == MIC, "captures the real mic by node.name")
    check(a[a.index("--playback") + 1] == rp.BUS_NAME, "plays into soundboard_bus")
    check(a[a.index("--channels") + 1] == "2",
          "stereo layout upmixes the MONO mic to FL+FR at unity")
    check(spec.requires == (rp.BUS_NAME,), "declares its dependency on the bus")

    check(rp.micmix_spec(rp.RoutingSettings(mic_source=None)) is None,
          "no micmix without a source")
    check(rp.micmix_spec(rp.RoutingSettings(mix_mic=False, mic_source=MIC)) is None,
          "no micmix when mixing is disabled")


def test_plan_order_and_toggle():
    print("\nrouting: plan assembly")
    p = rp.build_plan(rp.RoutingSettings(mic_source=MIC))
    check(len(p) == 2, "two children when mixing the mic")
    check(p[0].tag == rp.BRIDGE_TAG, "bridge starts FIRST (micmix targets its bus)")
    check(rp.build_plan(rp.RoutingSettings(enabled=False)) == [],
          "disabled virtual mic yields no processes")
    check(len(rp.build_plan(rp.RoutingSettings(mix_mic=False))) == 1,
          "bridge only when mic mixing is off")


def test_plan_validation():
    print("\nrouting: validation")
    check(rp.validate(rp.RoutingSettings(mic_source=MIC)) == [], "valid config is clean")
    check(any("1 or 2" in m for m in rp.validate(rp.RoutingSettings(mic_channels=3))),
          "rejects a nonsense channel count")
    check(any("no capture device" in m for m in rp.validate(rp.RoutingSettings())),
          "flags mic mixing with no source selected")
    # Spike 1b's trap, refused at the config layer.
    msgs = rp.validate(rp.RoutingSettings(mic_source=SINK + ".monitor"))
    check(any("monitor alias" in m for m in msgs), "rejects a '.monitor' alias")
    msgs = rp.validate(rp.RoutingSettings(mic_source=rp.BUS_NAME))
    check(any("feed back" in m for m in msgs), "refuses to mix our own bus in")


def test_device_parsing():
    print("\ndevices: pw-dump parsing")
    nodes = dv.enumerate_nodes(FIXTURE)
    check(len(nodes) == 3, f"only Audio/Sink+Source nodes parsed (got {len(nodes)})")
    check(all(n.node_name for n in nodes), "every node has a node.name")
    check({n.node_name for n in dv.sinks(nodes)} == {SINK, HDMI}, "sinks identified")
    check([n.node_name for n in dv.sources(nodes)] == [MIC], "sources identified")

    mic = dv.find(MIC, nodes)
    check(mic.channels == 1, "MONO mic reports 1 channel")
    check(mic.rate == 48000, "rate parsed")
    sink = dv.find(SINK, nodes)
    check(sink.channels == 2, "stereo sink reports 2 channels")
    check(dv.find("nope", nodes) is None, "unknown name -> None")
    check(dv.enumerate_nodes("not json") == [], "malformed dump -> empty, not a crash")
    check(dv.enumerate_nodes("[]") == [], "empty dump -> empty")


def test_capture_target():
    print("\ndevices: capture target (spike 1b rules)")
    nodes = dv.enumerate_nodes(FIXTURE)

    t = dv.capture_target(SINK, nodes)
    check(t.node_name == SINK, "sink target uses the BARE name")
    check(not t.node_name.endswith(".monitor"), "no '.monitor' suffix is ever appended")
    check(t.capture_sink is True, "recording a sink sets capture_sink")
    check(t.stream_properties["stream.capture.sink"] == "true",
          "property is the lowercase STRING 'true'")
    check(isinstance(t.stream_properties["stream.capture.sink"], str),
          "property is a str, not a bool (GLib would render 'TRUE')")
    check("channels=2" in t.caps(), "caps pin the sink's 2 channels")

    # The exact mistake spike 1b caught: a pasted monitor alias.
    t2 = dv.capture_target(SINK + ".monitor", nodes)
    check(t2.node_name == SINK, "'.monitor' alias is normalised to the bare sink")
    check(t2.channels == 2, "normalised target keeps the right channel count")

    t3 = dv.capture_target(MIC, nodes)
    check(t3.capture_sink is False, "a real source does NOT set capture_sink")
    check("stream.capture.sink" not in t3.stream_properties,
          "mic capture omits the property entirely")
    check("channels=1" in t3.caps(), "caps pin the mic's single channel")

    # An unknown node must RAISE, not guess. pipewiresrc silently falls back to
    # the default device, so a guess here records the wrong thing and reports
    # success — which is exactly how the first slice E2E run produced a false pass.
    raised = False
    try:
        dv.capture_target("ghost-node", nodes)
    except LookupError:
        raised = True
    check(raised, "unknown node raises LookupError instead of silently guessing")

    check(dv.normalise_target("something.monitor", nodes) == "something.monitor",
          "a '.monitor' name with no matching sink is left alone")


def main():
    test_plan_bridge()
    test_plan_mono()
    test_plan_micmix()
    test_plan_order_and_toggle()
    test_plan_validation()
    test_device_parsing()
    test_capture_target()
    print("\n" + "=" * 60)
    if FAILS:
        print(f"{len(FAILS)} FAILURES:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
