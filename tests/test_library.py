"""Headless tests for the library model, persistence and import/remove.

Runs against a temporary XDG root so it never touches the real library. The
destructive paths get the most attention here: losing a user's sounds to a
mis-click or a corrupt file is the worst thing this layer could do.
"""

import json
import os
import sys
import tempfile
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402

FAILS = []
_ROOT = Path(tempfile.mkdtemp(prefix="sb-lib-test-"))
os.environ["XDG_CONFIG_HOME"] = str(_ROOT / "config")
os.environ["XDG_DATA_HOME"] = str(_ROOT / "data")
os.environ["XDG_CACHE_HOME"] = str(_ROOT / "cache")

from soundboard import paths  # noqa: E402
from soundboard.audio.format import RATE, AudioBuffer  # noqa: E402
from soundboard.audio.mixer import Retrigger  # noqa: E402
from soundboard.library import store  # noqa: E402
from soundboard.library.model import (  # noqa: E402
    ALL_SOUNDS, RECENT, UNGROUPED, Group, Library, Sound,
)


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        FAILS.append(msg)


def make_wav(path: Path, seconds=0.5, hz=440.0, ch=2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(RATE * seconds)
    t = np.arange(n) / RATE
    m = (0.4 * np.sin(2 * np.pi * hz * t) * 32767).astype("<i2")
    frames = np.column_stack([m] * ch).ravel() if ch > 1 else m
    with wave.open(str(path), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(frames.tobytes())
    return path


def test_paths():
    print("\npaths")
    check(str(paths.config_dir()).startswith(str(_ROOT)),
          "XDG_CONFIG_HOME is honoured (test isolation works)")
    check(paths.config_dir().name == "soundboard", "config dir is namespaced")
    check(paths.safe_name("a/b:c*?.wav") == "a-b-c--.wav", "safe_name strips separators")
    check(paths.safe_name("") == "unnamed", "safe_name never returns empty")
    check(paths.safe_name("  ..  ") == "unnamed", "safe_name rejects dots-only names")
    check(len(paths.safe_name("x" * 500)) <= 120, "safe_name bounds the length")

    p = paths.config_dir() / "t.json"
    paths.write_json(p, {"a": 1})
    check(paths.read_json(p) == {"a": 1}, "write_json/read_json round-trip")

    # A corrupt file must degrade to the default, not crash the app at startup.
    p.write_text("{not json")
    check(paths.read_json(p, {"fallback": True}) == {"fallback": True},
          "corrupt JSON falls back to the default")
    check(paths.read_json(paths.config_dir() / "nope.json", {}) == {},
          "missing file falls back to the default")
    p.write_text("[1,2,3]")
    check(paths.read_json(p, {}) == {}, "a JSON array where a dict was expected falls back")

    # Atomicity: a failed write must leave the previous content intact.
    paths.write_json(p, {"good": 1})
    try:
        paths.write_json(p, {"bad": {1, 2}})     # a set is not JSON-serialisable
    except TypeError:
        pass
    check(paths.read_json(p) == {"good": 1},
          "a failed write leaves the old file untouched (atomic replace)")
    leftovers = list(paths.config_dir().glob(".t.json.*"))
    check(not leftovers, f"no temp files left behind ({leftovers})")

    a = paths.unique_path(_ROOT / "u", "x", ".wav")
    a.write_bytes(b"")
    b = paths.unique_path(_ROOT / "u", "x", ".wav")
    check(a != b and b.name == "x-2.wav", "unique_path avoids clobbering")


def test_groups():
    print("\nlibrary: groups")
    lib = Library()
    g1 = lib.add_group("Memes")
    g2 = lib.add_group("Music")
    check(len(lib.groups) == 2, "groups added")
    check(g1.id != g2.id, "group ids are unique")
    check(g2.order > g1.order, "order increments")
    check(lib.group(g1.id) is g1, "lookup by id")
    check(lib.group("nope") is None, "unknown id -> None")

    check(lib.rename_group(g1.id, "  Funny  ") and g1.name == "Funny",
          "rename trims whitespace")
    check(not lib.rename_group(g1.id, "   "), "empty rename refused")
    check(lib.add_group("").name == "New group", "an empty group name gets a default")

    lib.reorder_groups([g2.id, g1.id])
    check(lib.sorted_groups()[0].id == g2.id, "reorder_groups changes display order")


def test_group_removal_keeps_sounds():
    print("\nlibrary: group removal does not lose sounds")
    lib = Library()
    g = lib.add_group("Temp")
    s = lib.add_sound(Sound(path=Path("/tmp/a.wav"), name="a", group_id=g.id))
    lib.remove_group(g.id)
    check(len(lib.sounds) == 1, "the sound survives its group being deleted")
    check(s.group_id is None, "it becomes ungrouped")
    check(lib.in_group(UNGROUPED) == [s], "and shows under Ungrouped")

    g2 = lib.add_group("Doomed")
    s2 = lib.add_sound(Sound(path=Path("/tmp/b.wav"), name="b", group_id=g2.id))
    dropped = lib.remove_group(g2.id, delete_sounds=True)
    check(dropped == [s2] and s2 not in lib.sounds,
          "delete_sounds=True removes members and reports them")


def test_sound_queries():
    print("\nlibrary: sound queries")
    lib = Library()
    g = lib.add_group("G")
    a = lib.add_sound(Sound(path=Path("/tmp/b.wav"), name="beta", group_id=g.id,
                            added_at=100))
    b = lib.add_sound(Sound(path=Path("/tmp/a.wav"), name="alpha", group_id=g.id,
                            added_at=200))
    c = lib.add_sound(Sound(path=Path("/tmp/c.wav"), name="gamma", added_at=300))

    check([s.name for s in lib.in_group(g.id)] == ["alpha", "beta"],
          "group listing is sorted by name")
    check(len(lib.in_group(ALL_SOUNDS)) == 3, "All Sounds includes everything")
    check(lib.in_group(UNGROUPED) == [c], "Ungrouped finds sounds with no group")
    check([s.name for s in lib.in_group(RECENT)][0] == "gamma",
          "Recent is newest-first")
    check(lib.count_in(g.id) == 2, "count_in counts group members")

    check(lib.sound(a.id) is a, "lookup by id")
    check(lib.by_path(Path("/tmp/c.wav")) is c, "lookup by path")
    check(lib.move_to_group([c.id], g.id) == 1 and c.group_id == g.id,
          "move_to_group reassigns")
    check(lib.move_to_group([b.id], UNGROUPED) == 1 and b.group_id is None,
          "moving to the virtual Ungrouped clears the group")
    check(lib.remove_sound(a.id) is a and lib.sound(a.id) is None, "remove_sound")


def test_slots():
    print("\nlibrary: hotkey slots")
    lib = Library()
    a = lib.add_sound(Sound(path=Path("/tmp/a.wav"), name="a"))
    b = lib.add_sound(Sound(path=Path("/tmp/b.wav"), name="b"))
    lib.assign_slot(a.id, "pad-01")
    check(lib.for_slot("pad-01") is a, "slot bound")
    # A pad can only fire one sound, so reassigning must steal it.
    lib.assign_slot(b.id, "pad-01")
    check(lib.for_slot("pad-01") is b and a.slot is None,
          "reassigning a slot clears it from the previous sound")
    lib.assign_slot(b.id, None)
    check(lib.for_slot("pad-01") is None, "slot can be unbound")


def test_persistence():
    print("\nlibrary: persistence")
    lib = Library()
    g = lib.add_group("Memes")
    s = lib.add_sound(Sound(path=Path("/tmp/x.wav"), name="airhorn", group_id=g.id,
                            duration=1.25, channels=2, gain=0.5, speed=2.0,
                            preserve_pitch=True, retrigger=Retrigger.OVERLAP,
                            slot="pad-03", added_at=1234.5))
    store.save(lib)
    check(paths.library_file().exists(), "library.json written")

    back = store.load()
    check(len(back.groups) == 1 and back.groups[0].name == "Memes", "group survived")
    r = back.sounds[0]
    check(r.id == s.id, "sound id is stable across a save/load")
    check(r.name == "airhorn" and r.path == Path("/tmp/x.wav"), "name and path survived")
    check(r.duration == 1.25 and r.channels == 2, "cached metadata survived")
    check(r.gain == 0.5 and r.speed == 2.0 and r.preserve_pitch is True,
          "per-sound playback settings survived")
    check(r.retrigger is Retrigger.OVERLAP, "retrigger mode survived")
    check(r.slot == "pad-03", "hotkey slot survived")
    check(r.group_id == g.id, "group membership survived")
    check(not r.loaded, "a loaded sound is NOT decoded (lazy by design)")

    # Robustness against hand-edited or partially-written files.
    check(len(Library.from_dict({}).sounds) == 0, "empty dict -> empty library")
    check(len(Library.from_dict({"sounds": [{"name": "no path"}]}).sounds) == 0,
          "a sound with no path is skipped, not crashed on")
    check(len(Library.from_dict({"groups": [{}]}).groups) == 0,
          "a group with no name is skipped")
    orphan = Library.from_dict(
        {"sounds": [{"path": "/tmp/o.wav", "name": "o", "group_id": "ghost"}]})
    check(orphan.sounds[0].group_id is None,
          "a sound pointing at a missing group becomes ungrouped, not invisible")
    weird = Library.from_dict(
        {"sounds": [{"path": "/tmp/w.wav", "name": "w", "retrigger": "nonsense"}]})
    check(weird.sounds[0].retrigger is Retrigger.RESTART,
          "an unknown retrigger value falls back to the default")


def test_import():
    print("\nstore: import")
    src_dir = _ROOT / "src"
    src = make_wav(src_dir / "airhorn.wav", seconds=0.4)
    lib = Library()
    g = lib.add_group("Memes")

    s = store.import_file(lib, src, group_id=g.id, copy=True)
    check(s.path != src, "copy=True copies rather than referencing")
    check(s.path.exists(), "the copy exists")
    check(paths.library_dir() in s.path.parents, "the copy lands in the library dir")
    check("Memes" in str(s.path), "grouped imports go into a per-group subfolder")
    check(src.exists(), "the original is left alone")
    check(s.name == "airhorn", "name comes from the filename")
    check(abs(s.duration - 0.4) < 0.05,
          f"duration read via ffprobe without decoding ({s.duration:.3f}s)")
    check(not s.loaded, "import does not decode by default")

    s2 = store.import_file(lib, src, copy=False)
    check(s2.path == src, "copy=False references in place")

    # Two imports of the same name must not clobber each other.
    s3 = store.import_file(lib, src, group_id=g.id, copy=True)
    check(s3.path != s.path and s3.path.exists(), "a second import gets a unique path")

    s4 = store.import_file(lib, src, copy=True, decode_now=True)
    check(s4.loaded and s4.buffer.frames > 0, "decode_now populates the buffer")
    check(s4.channels == 2, "channels filled in from the decode")

    try:
        store.import_file(lib, src_dir / "nope.wav")
        check(False, "importing a missing file raises")
    except Exception:
        check(True, "importing a missing file raises")


def test_ensure_loaded_and_adopt():
    print("\nstore: lazy load and adopt")
    src = make_wav(_ROOT / "src" / "lazy.wav", seconds=0.3)
    lib = Library()
    s = store.import_file(lib, src, copy=True)
    check(not s.loaded, "starts unloaded")
    buf = store.ensure_loaded(s)
    check(s.loaded and buf.frames > 0, "ensure_loaded decodes and caches")
    check(store.ensure_loaded(s) is buf, "a second call reuses the cache")
    s.release()
    check(not s.loaded, "release() frees the buffer")

    rec_path = _ROOT / "data" / "rec" / "take.wav"
    rec_path.parent.mkdir(parents=True, exist_ok=True)
    make_wav(rec_path, seconds=0.2)
    b = AudioBuffer(np.zeros((RATE // 5, 2), np.float32))
    adopted = store.adopt_buffer(lib, b, rec_path, "take")
    check(adopted.loaded and adopted.name == "take", "adopt_buffer registers with audio")
    again = store.adopt_buffer(lib, b, rec_path, "take-edited")
    check(again is adopted and adopted.name == "take-edited",
          "re-adopting the same path updates in place instead of duplicating")


def test_remove():
    print("\nstore: remove (the destructive path)")
    inside = make_wav(paths.library_dir() / "del-me.wav", seconds=0.2)
    outside = make_wav(_ROOT / "elsewhere" / "keep-me.wav", seconds=0.2)
    lib = Library()
    a = lib.add_sound(Sound(path=inside, name="inside"))
    b = lib.add_sound(Sound(path=outside, name="outside"))

    n, errs = store.remove(lib, [a.id], delete_files=False)
    check(n == 1 and lib.sound(a.id) is None, "remove drops the entry")
    check(inside.exists(), "delete_files=False leaves the file on disk")
    check(not errs, "no errors for a plain removal")

    a2 = lib.add_sound(Sound(path=inside, name="inside again"))
    n, errs = store.remove(lib, [a2.id], delete_files=True)
    check(n == 1 and not inside.exists(), "delete_files=True unlinks a library file")

    # The important guard: a referenced-in-place file belongs to the user.
    n, errs = store.remove(lib, [b.id], delete_files=True)
    check(n == 1 and lib.sound(b.id) is None, "the entry is still removed")
    check(outside.exists(),
          "a file OUTSIDE the library folder is never unlinked, even on delete")
    check(any("outside the library" in e for e in errs),
          "and the user is told why it was kept")

    n, errs = store.remove(lib, ["ghost"], delete_files=True)
    check(n == 0 and not errs, "removing an unknown id is a no-op")


def test_prune_missing():
    print("\nstore: missing files")
    lib = Library()
    gone = lib.add_sound(Sound(path=_ROOT / "nowhere" / "x.wav", name="gone"))
    here = make_wav(_ROOT / "src" / "here.wav", seconds=0.1)
    kept = lib.add_sound(Sound(path=here, name="here"))
    check(gone.missing and not kept.missing, "missing is detected per sound")
    check(lib.missing_sounds == [gone], "missing_sounds lists only the absent")
    dropped = store.prune_missing(lib)
    check(dropped == [gone] and lib.sound(kept.id) is kept,
          "prune_missing drops only the absent entries")


def main():
    test_paths()
    test_groups()
    test_group_removal_keeps_sounds()
    test_sound_queries()
    test_slots()
    test_persistence()
    test_import()
    test_ensure_loaded_and_adopt()
    test_remove()
    test_prune_missing()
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
