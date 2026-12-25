"""Whole renders, compared with scsynth sample by sample."""

import itertools
from pathlib import Path

import numpy as np
import pytest

from sc.compare import same
from sc.osc import Message, Score, message
from sc.synthdef import AR, IR, KR, Output, SynthDef, synthdef_file

RATE = 48000


def envelope(d: SynthDef, sustain: float = 0.05) -> Output:
    """Fade out and free the synth."""
    levels = [0.0, 2.0, -99.0, -99.0, 1.0, 0.004, 1.0, 0.0, 0.0, sustain, 5.0, -4.0]
    return d.kr("EnvGen", 1.0, 1.0, 0.0, 1.0, 2.0, *levels)


def tone() -> SynthDef:
    d = SynthDef("tone", freq=440.0, amp=0.1, pan=0.0)
    signal = d.op("*", d.ar("SinOsc", d["freq"], 0.0), envelope(d))
    d.out(0.0, *d.many("Pan2", AR, 2, signal, d["pan"], d["amp"]))
    return d


def test_notes(tmp_path: Path) -> None:
    """Many short notes that overlap, start between samples and free themselves."""
    score = Score(0.4).at(0.0, ("/d_recv", tone().encode()), ("/g_new", 1, 0, 0))
    for i in range(60):
        note = ("/s_new", "tone", -1, i % 2, 1, "freq", 200 + 37.5 * i, "pan", (i % 5) / 2 - 1)
        score.at(0.001 + i * 0.0041, note)
    result = same(score, tmp_path)
    assert np.abs(result.samples).max() > 0.1


def test_version_1(tmp_path: Path) -> None:
    score = Score(0.05).at(0.0, ("/d_recv", tone().encode(version=1)), ("/s_new", "tone", 9, 0, 0))
    assert same(score, tmp_path).samples.any()


def test_variants(tmp_path: Path) -> None:
    d = tone()
    d.variants = {"high": [880.0, 0.2, -1.0], "low": [110.0, 0.3, 1.0]}
    score = Score(0.1).at(0.0, ("/d_recv", d.encode()))
    for i, name in enumerate(["tone", "tone.high", "tone.low", "tone.none"]):
        score.at(0.02 * i, ("/s_new", name, 1000 + i, 0, 0, "amp", 0.25))
    same(score, tmp_path)


def test_files(tmp_path: Path) -> None:
    """Load definitions from a file and from a folder, and then replace one."""
    folder = tmp_path / "defs"
    folder.mkdir()
    for name in ["one", "two"]:
        d = SynthDef(name, level=0.25)
        d.out(0.0, d.op("*", d.ar("LFSaw", 100.0 * len(name), 0.0), d["level"]))
        (folder / f"{name}.scsyndef").write_bytes(d.encode())
    (folder / "notes.txt").write_text("not a definition")
    (tmp_path / "tone.scsyndef").write_bytes(tone().encode())
    replacement = SynthDef("two", level=0.5)
    replacement.out(1.0, replacement.ar("LFTri", 333.0, 0.0))
    go = message("/s_new", "tone", 1000, 0, 0)
    score = (
        Score(0.1)
        .at(0.0, ("/d_load", str(tmp_path / "tone.scsyndef"), go), ("/d_loadDir", str(folder)))
        .at(0.02, ("/s_new", "one", 1001, 0, 0), ("/s_new", "two", 1002, 0, 0))
        .at(0.04, ("/d_recv", replacement.encode()), ("/s_new", "two", 1003, 0, 0))
        .at(0.06, ("/d_free", "one", "tone"), ("/s_new", "one", 1004, 0, 0), ("/n_free", 1001))
        .at(0.08, ("/d_freeAll",), ("/s_new", "two", 1005, 0, 0), ("/n_free", 1002))
    )
    same(score, tmp_path)


def test_buses(tmp_path: Path) -> None:
    """Route sound through groups, and controls through control and audio buses."""
    source = SynthDef("source", out=16.0, freq=300.0)
    source.out(source["out"], source.ar("SinOsc", source["freq"], 0.0))
    effect = SynthDef("effect", bus=16.0, gain=0.5, time=0.01)
    dry = effect.ar("In", effect["bus"])
    wet = effect.ar("CombL", dry, 0.05, effect["time"], 0.3)
    effect.out(0.0, effect.op("*", wet, effect["gain"]), dry)
    late = SynthDef("late")
    late.out(1.0, late.op("*", late.ar("InFeedback", 0.0), 0.5))
    control = SynthDef("control", bus=5.0)
    control.out(control["bus"], control.kr("LFTri", 30.0, 0.0), rate=KR)
    audible = SynthDef("audible")
    audible.many("AudioControl", AR, 1, special=0)
    defs = synthdef_file([source, effect, late, control])
    score = (
        Score(0.2)
        .at(0.0, ("/d_recv", defs), ("/g_new", 1, 0, 0, 2, 3, 1))
        .at(0.01, ("/s_new", "effect", 1000, 0, 2), ("/s_new", "late", 1001, 0, 0))
        .at(0.02, ("/s_new", "source", 1002, 0, 1), ("/s_new", "control", 1003, 0, 0))
        .at(0.05, ("/n_map", 1000, "gain", 5), ("/n_mapa", 1002, "freq", 0))
        .at(0.10, ("/n_map", 1000, "gain", -1), ("/n_order", 0, 1, 1000))
        .at(0.12, ("/s_new", "source", 1004, 0, 1, "freq", "c5", "out", 1))
        .at(0.15, ("/n_free", 1002), ("/n_set", 1, "freq", 777.0))
    )
    assert same(score, tmp_path).samples.any()


def test_audio_rate_controls(tmp_path: Path) -> None:
    """The kinds of control unit, all mapped to an audio bus in turn."""
    wave = SynthDef("wave")
    wave.out(20.0, wave.op("+", wave.ar("SinOsc", 200.0, 0.0), 2.0))
    d = SynthDef("controls", a=1.0, t=0.0, i=3.0, k=4.0)
    d.units.clear()
    k = d.control_unit("Control", KR, 0, 1)
    trigger = d.control_unit("TrigControl", KR, 1, 1)
    initial = d.control_unit("Control", IR, 2, 1)
    lagged = d.control_unit("LagControl", KR, 3, 1, 0.02)
    audio = d.control_unit("AudioControl", AR, 0, 1)
    sums = [d.op("+", d.ar("DC", 0.0), x[0]) for x in (k, trigger, initial, lagged, audio)]
    d.out(0.0, *sums)
    score = Score(0.1).at(0.0, ("/d_recv", synthdef_file([wave, d])), ("/s_new", "wave", 1, 0, 0))
    score.at(0.01, ("/s_new", "controls", 1000, 1, 0, "i", 5.0, "t", 1.0, "k", 9.0))
    score.at(0.03, ("/n_set", 1000, "t", 2.0, "k", 1.0, "i", 6.0), ("/n_mapa", 1000, "a", 20))
    score.at(0.05, ("/n_mapa", 1000, "k", 20), ("/n_mapa", 1000, "t", 20))
    score.at(0.07, ("/n_mapa", 1000, "a", -1), ("/n_map", 1000, "k", 3), ("/c_set", 3, 0.5))
    same(score, tmp_path, 5)


def test_starts_between_samples(tmp_path: Path) -> None:
    d = SynthDef("click")
    d.out(0.0, d.ar("Impulse", 0.0, 0.0))
    d.out(1.0, d.ar("Impulse", 0.0, 0.0), kind="OffsetOut")
    position = d.op("+", d.ir("SubsampleOffset"), d.ir("SubsampleOffset"))
    d.out(2.0, d.op("*", d.ar("Impulse", 0.0, 0.0), position), kind="OffsetOut")
    score = Score(0.2).at(0.0, ("/d_recv", d.encode()))
    for i in range(50):
        score.at(0.003 * i + 0.0007 * (i % 7), ("/s_new", "click", 1000 + i, 0, 0))
    same(score, tmp_path, 3)


def test_buffers(tmp_path: Path) -> None:
    """Fill buffers in every way there is, and play them."""
    d = SynthDef("play", buffer=0.0, rate=1.0)
    played = d.many("PlayBuf", AR, 1, d["buffer"], d["rate"], 1.0, 0.0, 1.0, 2.0)[0]
    d.out(0.0, played, d.ar("Osc", d["buffer"], 440.0, 0.0))
    d.out(2.0, d.op("+", d.ar("DC", 0.0), d.kr("BufRd", d["buffer"], 5.0, 0.0, 1.0)))
    ramp = [i / 64 for i in range(64)]
    fills = [
        ("/b_gen", 0, "sine1", 7, 1.0, 0.5, 0.25),
        ("/b_gen", 1, "sine2", 7, 1.0, 1.0, 2.5, 0.5),
        ("/b_gen", 2, "sine3", 7, 1.0, 1.0, 0.1, 3.0, 0.5, 0.2),
        ("/b_gen", 3, "cheby", 7, 1.0, 0.5, 0.25),
        ("/b_setn", 4, 0, 64, *ramp),
        ("/b_fill", 5, 0, 20, 0.5, 30, 9, -0.25, 510, 40, 0.75),
        ("/b_set", 6, 0, 1.0, 3, -1.0, 511, 0.5),
        ("/b_gen", 7, "copy", 10, 4, 0, 50),
        ("/b_gen", 7, "normalize", 0.7),
        ("/b_zero", 5),
    ]
    score = Score(0.3).at(0.0, ("/d_recv", d.encode()))
    score.at(0.0, *(("/b_alloc", n, 512, 1) for n in range(8)))
    score.at(0.01, *fills[:-1])
    for n in range(8):
        score.at(0.02 + n * 0.03, ("/s_new", "play", 1000 + n, 0, 0, "buffer", n))
    score.at(0.2, fills[-1], ("/b_alloc", 4, 100, 1), ("/b_free", 6))
    same(score, tmp_path, 3)


def test_completion_messages(tmp_path: Path) -> None:
    """A message to carry out when another is done, inside a third."""
    d = SynthDef("frames", buffer=0.0)
    d.out(0.0, d.op("+", d.ar("DC", 0.0), d.kr("BufFrames", d["buffer"])))
    go = message("/s_new", "frames", 1000, 0, 0, "buffer", 3)
    allocate = message("/b_alloc", 3, 77, 1, go)
    score = Score(0.02).at(0.0, ("/d_recv", d.encode(), allocate))
    assert same(score, tmp_path, 1).samples.max() == 77


def test_numbered_commands(tmp_path: Path) -> None:
    """Commands can be numbers. The address is then an integer."""
    data = (
        Score(0.05)
        .at(0.0, ("/d_recv", tone().encode()), ("/s_new", "tone", 1000, 0, 0))
        .at(0.02, ("/n_free", 1000))
        .encode()
    )
    for name, number in [("/s_new", 9), ("/n_free", 11)]:
        padded = name.encode() + bytes(8 - len(name))
        old = padded + b","
        assert data.count(old) == 1
        # The number is shorter than the name, so each size before it changes too.
        data = shorten(data, data.index(old), number)

    class Ready(Score):
        def encode(self) -> bytes:
            return data

    same(Ready(0.05), tmp_path)


def shorten(data: bytes, at: int, number: int) -> bytes:
    """Replace an eight-byte address by a four-byte number, and fix the sizes."""

    def size(position: int) -> int:
        return int.from_bytes(data[position : position + 4])

    start = 0
    while not start < at < start + 4 + size(start):
        start += 4 + size(start)
    inner = start + 20
    while not inner < at < inner + 4 + size(inner):
        inner += 4 + size(inner)
    out = bytearray(data[:at] + number.to_bytes(4) + data[at + 8 :])
    out[start : start + 4] = (size(start) - 4).to_bytes(4)
    out[inner : inner + 4] = (size(inner) - 4).to_bytes(4)
    return bytes(out)


def test_random_generators(tmp_path: Path) -> None:
    """Seeded noise is the same in both, on any of the generators."""
    d = SynthDef("noise", seed=1.0, id=0.0)
    d.ir("RandID", d["id"])
    d.ir("RandSeed", 1.0, d["seed"])
    kinds = ["WhiteNoise", "PinkNoise", "BrownNoise", "ClipNoise"]
    d.out(0.0, *[d.ar(kind) for kind in kinds])
    d.out(4.0, d.ar("Dust", 900.0), d.op("*", d.ar("DC", 1.0), d.ir("ExpRand", 1.0, 9.0)))
    score = Score(0.1).at(0.0, ("/d_recv", d.encode()))
    for i, (seed, number) in enumerate(itertools.product([5, 77777], [0, 3, 63])):
        score.at(0.015 * i, ("/s_new", "noise", 1000 + i, 0, 0, "seed", seed, "id", number))
        score.at(0.015 * i + 0.013, ("/n_free", 1000 + i))
    same(score, tmp_path, 6)


def test_paused_from_the_start(tmp_path: Path) -> None:
    """A paused synth is still set up in the first block that its group runs, so it takes
    its random numbers before the synths that come later."""
    seed = SynthDef("seed")
    seed.ir("RandSeed", 1.0, 99.0)
    d = SynthDef("random")
    d.out(0.0, d.op("+", d.ar("DC", 0.0), d.ir("Rand", 0.0, 1.0)))
    pause: list[Message] = [("/n_run", node, 0) for node in (1, 1001, 1002)]
    score = Score(0.07).at(0.0, ("/d_recv", synthdef_file([seed, d])), ("/g_new", 1, 0, 0))
    score.at(0.0, ("/s_new", "seed", 1000, 0, 0))
    score.at(0.01, ("/s_new", "random", 1001, 0, 1), ("/s_new", "random", 1002, 0, 0), *pause)
    score.at(0.02, ("/s_new", "random", 1003, 0, 0))
    score.at(0.03, ("/n_run", 1002, 1), ("/n_free", 1003))
    score.at(0.04, ("/n_run", 1, 1)).at(0.05, ("/s_new", "random", 1004, 0, 0))
    score.at(0.06, ("/n_run", 1001, 1))
    assert same(score, tmp_path, 1).samples.any()


def test_demand(tmp_path: Path) -> None:
    d = SynthDef("demand")
    d.ir("RandSeed", 1.0, 99.0)
    inner = d.dr("Dseq", 2.0, 1.0, 2.0, 3.0)
    steps = d.dr("Dseq", float("inf"), inner, d.dr("Dwhite", 2.0, 5.0, 9.0), 10.0)
    clock = d.ar("Impulse", 300.0, 0.0)
    pitch = d.ar("Demand", clock, 0.0, steps)
    duty = d.ar(
        "Duty", d.dr("Dseq", 100.0, 0.001, 0.002), 0.0, 0.0, d.dr("Dseries", 100.0, 0.0, 0.1)
    )
    d.out(0.0, pitch, duty)
    same(Score(0.1).at(0.0, ("/d_recv", d.encode()), ("/s_new", "demand", 1, 0, 0)), tmp_path)


def test_local_buses(tmp_path: Path) -> None:
    """Feedback inside a synth, and a buffer of its own."""
    d = SynthDef("local")
    back = d.many("LocalIn", AR, 2, 0.0, 0.0)
    source = d.ar("Impulse", 20.0, 0.0)
    first = d.op("+", source, d.op("*", back[1], 0.6))
    second = d.ar("DelayN", back[0], 0.02, 0.01)
    d.many("LocalOut", AR, 0, first, second)
    d.ir("MaxLocalBufs", 1.0)
    buffer = d.ir("LocalBuf", 1.0, 500.0)
    d.ir("ClearBuf", buffer)
    d.ar("BufWr", buffer, d.ar("Phasor", 0.0, 1.0, 0.0, 500.0, 0.0), 1.0, first)
    d.out(0.0, first, d.ar("BufRd", buffer, d.ar("Phasor", 0.0, 0.7, 0.0, 500.0, 0.0), 1.0, 2.0))
    same(Score(0.2).at(0.0, ("/d_recv", d.encode()), ("/s_new", "local", 1, 0, 0)), tmp_path)


def test_tiny_numbers(tmp_path: Path) -> None:
    """Numbers too small for full precision count as zero, both as inputs and results."""
    d = SynthDef("tiny")
    small = d.ar("DC", 1e-41)
    d.out(0.0, d.op("*", small, 1e20), d.op("*", d.ar("DC", 1e-20), 1e-21))
    result = same(
        Score(0.02).at(0.0, ("/d_recv", d.encode()), ("/s_new", "tiny", 1, 0, 0)), tmp_path
    )
    assert not result.samples.any()


@pytest.mark.parametrize("block", [1, 16, 256])
def test_block_sizes(tmp_path: Path, block: int) -> None:
    score = Score(0.1).at(0.0, ("/d_recv", tone().encode()))
    for i in range(10):
        score.at(0.0071 * i, ("/s_new", "tone", 1000 + i, 0, 0, "freq", 300 + 50 * i))
    same(score, tmp_path, 2, "-z", str(block))
