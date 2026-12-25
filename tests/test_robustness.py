"""What sccinch does that scsynth cannot be asked about."""

import re
import tempfile
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from sc.osc import Score
from sc.render import SCCINCH, Failure, render
from sc.synthdef import AR, KR, SynthDef


def drone() -> bytes:
    d = SynthDef("drone", freq=440.0)
    d.out(0.0, *d.many("Pan2", AR, 2, d.ar("SinOsc", d["freq"], 0.0), 0.0, 0.1))
    d.variants = {"low": [110.0]}
    return d.encode()


def spectral() -> bytes:
    d = SynthDef("spectral")
    buffer = d.ir("LocalBuf", 1.0, 512.0, d.ir("MaxLocalBufs", 1.0))
    chain = d.kr("FFT", buffer, d.ar("LFSaw", 311.0, 0.0), 0.5, 0.0, 1.0, 0.0)
    d.out(0.0, d.ar("IFFT", chain, 0.0, 0.0))
    return d.encode()


DRONE = drone()


def song(seconds: float) -> Score:
    start = ("/d_recv", DRONE), ("/g_new", 1, 0, 0), ("/b_alloc", 0, 64, 1)
    return (
        Score(seconds)
        .at(0.0, *start, ("/b_setn", 0, 0, 3, 0.1, 0.2, 0.3), ("/b_gen", 0, "sine1", 7, 1.0))
        .at(0.0, ("/s_new", "drone.low", 1000, 0, 1, "freq", ["c1", 2.0]))
        .at(0.0, ("/d_recv", spectral()), ("/s_new", "spectral", 1001, 0, 1))
        .at(0.005, ("/n_set", 1000, "freq", 220.0), ("/n_order", 0, 1, 1000))
    )


def heap_blocks(seconds: float, folder: Path) -> int:
    result = render(SCCINCH, song(seconds), folder, 2, environment={"CINCH_ALLOC_STATS": "1"})
    counted = re.search(r"cinch-alloc: blocks=(\d+)", result.log)
    assert counted, result.log
    return int(counted[1])


def test_blocks_need_no_heap(tmp_path: Path) -> None:
    """Rendering 100 times as much sound takes no more of Cinch's heap blocks."""
    assert heap_blocks(0.1, tmp_path) == heap_blocks(10.0, tmp_path)


def test_no_leaks(tmp_path: Path) -> None:
    result = render(SCCINCH, song(0.1), tmp_path, 2, environment={"CINCH_ALLOC_STATS": "1"})
    assert " live=0" in result.log


CHANGES = st.lists(st.tuples(st.integers(0, 2000), st.integers(0, 255)), min_size=1, max_size=6)
"""Positions in some data, and new bytes to put there."""


def damaged(data: bytes, changes: list[tuple[int, int]]) -> bytes:
    changed = bytearray(data)
    for position, value in changes:
        changed[position % len(changed)] = value
    return bytes(changed)


def survive(score: Score | bytes) -> None:
    """The engine either plays the score or gives a reason why it cannot."""
    with tempfile.TemporaryDirectory() as folder:
        try:
            render(SCCINCH, score, Path(folder), 2)
        except Failure as failure:
            assert "sccinch: " in str(failure)


@given(changes=CHANGES, end=st.none() | st.integers(0, 2000))
def test_damaged_scores(changes: list[tuple[int, int]], end: int | None) -> None:
    """Change some bytes of a score, but not of the definition in it, or cut it short."""
    data = song(0.01).encode()
    at = data.index(DRONE)
    rest = damaged(data[:at] + data[at + len(DRONE) :], changes)
    survive((rest[:at] + DRONE + rest[at:])[:end])


@given(changes=CHANGES, end=st.none() | st.integers(0, 2000))
def test_damaged_definitions(changes: list[tuple[int, int]], end: int | None) -> None:
    """Load a damaged definition. Playing it could crash the plugins that it names."""
    survive(Score(0.01).at(0.0, ("/d_recv", damaged(DRONE, changes)[:end])))


def test_slow_wire_into_fast_unit(tmp_path: Path) -> None:
    """Units that expect a block of samples get a single one."""
    d = SynthDef("slow", freq=440.0)
    d.out(0.0, *d.many("Pan2", AR, 2, d["freq"], 0.0, 0.1), d["freq"])
    start = ("/d_recv", d.encode()), ("/s_new", "slow", 1000, 0, 0)
    render(SCCINCH, Score(0.01).at(0.0, *start), tmp_path, 3)


def test_missing_controls(tmp_path: Path) -> None:
    d = SynthDef("missing", freq=440.0)
    d.out(0.0, d.control_unit("Control", KR, 1, 1)[0])
    result = render(SCCINCH, Score(0.01).at(0.0, ("/d_recv", d.encode())), tmp_path, 1)
    assert "reads controls that do not exist" in result.log


@pytest.mark.parametrize(
    "options",
    [
        ["-z", "0"],
        ["-z", "x"],
        ["-m"],
        ["-nope", "1"],
        ["-a", "-5"],
        ["-w", "99999999999999999999"],
        ["-P", ""],
    ],
)
def test_bad_options(tmp_path: Path, options: list[str]) -> None:
    with pytest.raises(Failure, match="sccinch: "):
        render(SCCINCH, song(0.01), tmp_path, 2, *options)
