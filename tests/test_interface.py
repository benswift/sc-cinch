"""What a plugin can see of its host, compared field by field.

The plugin in tests/native/inspect.cpp prints every public field of the world, its
own synth and a buffer, once when it is constructed and once when it first runs.
"""

from pathlib import Path

import pytest

from sc.compare import messages, same
from sc.osc import Score
from sc.render import INSPECT
from sc.synthdef import AR, SynthDef

RATE = 48000


def busy_synth() -> SynthDef:
    """A synth with units of every rate, more outputs than wires, and shared inputs."""
    d = SynthDef("busy", a=1.0, b=2.5, c=[3.0, 4.0], unused=9.0)
    d.kr("Inspect", 0.0)
    d.ir("RandSeed", 1.0, 56.0)
    noise = d.ir("Rand", 0.0, 1.0)
    tone = d.ar("SinOsc", d["a"], noise)
    slow = d.kr("LFSaw", d["b"], 0.0)
    pair = d.many("Pan2", AR, 2, d.op("*", tone, slow), d["b"], 1.0)
    again = d.op("+", pair[0], tone)
    steps = d.dr("Dseq", 1.0, 3.0, 4.0)
    demanded = d.kr("Demand", d.kr("Impulse", 10.0, 0.0), 0.0, steps)
    d.out(0.0, d.op("*", again, demanded), pair[1])
    d.kr("Inspect", 0.0)
    return d


def after(blocks: float) -> float:
    return blocks * 64 / RATE


def test_synth(tmp_path: Path) -> None:
    score = (
        Score(after(8))
        .at(0.0, ("/b_alloc", 0, 1000, 2), ("/d_recv", busy_synth().encode()))
        .at(after(2.3), ("/g_new", 1, 0, 0), ("/s_new", "busy", 1000, 0, 1, "a", 440.0))
        .at(after(4.7), ("/s_new", "busy", 1001, 1, 1, "b", "c3", "c", ["a5", 7.0]))
        .at(after(5.0), ("/s_new", "busy", 1002, 2, 1000))
    )
    result = same(score, tmp_path, 2, "-U", INSPECT)
    assert sum(line == "-- run" for line in messages(result)) == 6


@pytest.mark.parametrize("block", [1, 2, 16, 64, 100, 512])
@pytest.mark.parametrize("rate", [44100, 96000])
def test_rates(tmp_path: Path, block: int, rate: int) -> None:
    score = Score(0.05).at(0.0, ("/d_recv", busy_synth().encode()))
    score.at(0.013, ("/s_new", "busy", 1000, 0, 0))
    same(score, tmp_path, 2, "-U", INSPECT, "-z", str(block), rate=rate)


def test_options(tmp_path: Path) -> None:
    score = Score(0.01).at(0.0, ("/d_recv", busy_synth().encode()), ("/s_new", "busy", 9, 0, 0))
    sizes = ["-a", "100", "-c", "50", "-b", "7", "-r", "5", "-w", "9", "-n", "30"]
    same(score, tmp_path, 4, "-U", INSPECT, *sizes)


@pytest.mark.parametrize(
    ("frames", "channels"),
    [(1, 1), (2, 1), (3, 1), (4, 1), (7, 1), (8, 1), (1000, 2), (1024, 2), (512, 3), (65536, 1)],
)
def test_buffers(tmp_path: Path, frames: int, channels: int) -> None:
    d = SynthDef("look", buffer=0.0)
    d.kr("Inspect", d["buffer"])
    allocate = [("/b_alloc", 0, frames, channels), ("/b_alloc", 1, frames, channels, 0, 32000.0)]
    score = Score(after(3)).at(0.0, ("/d_recv", d.encode()), *allocate)
    score.at(after(1), ("/s_new", "look", 1000, 0, 0), ("/s_new", "look", 1001, 0, 0, "buffer", 1))
    score.at(after(2), ("/b_free", 0), ("/s_new", "look", 1002, 0, 0))
    same(score, tmp_path, 1, "-U", INSPECT)


def test_tables(tmp_path: Path) -> None:
    d = SynthDef("tables")
    d.ir("InspectTables")
    score = Score(0.01).at(0.0, ("/d_recv", d.encode()), ("/s_new", "tables", 1000, 0, 0))
    result = same(score, tmp_path, 1, "-U", INSPECT)
    assert any(line.startswith("tables: size 8192") for line in messages(result))
