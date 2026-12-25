"""Fourier transforms and the units that use them, compared with scsynth."""

import itertools
from collections.abc import Iterator, Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import given
from hypothesis import strategies as st

from sc.compare import same
from sc.osc import Message, Score
from sc.render import INSPECT, SCCINCH, render
from sc.synthdef import AR, KR, Output, Signal, SynthDef

SIZES = [2**power for power in range(3, 19)]
RECTANGLE, SINE, HANN = -1, 0, 1


def transforms(jobs: Sequence[tuple[int, ...]]) -> Score:
    """Have the plugin in tests/native do some transforms and print checksums."""
    score = Score(0.1).at(0.0, ("/b_alloc", 0, 1, 1))
    for job in jobs:
        score.at(0.01, ("/b_gen", 0, "transform", *job))
    return score


def possible() -> Iterator[tuple[int, ...]]:
    for size in SIZES:
        for window, shape in itertools.product({size, size // 4}, (RECTANGLE, SINE, HANN)):
            # scsynth crashes with a sine or Hann window of 8.
            if window >= 16 or (shape == RECTANGLE and window >= 8):
                yield from ((size, window, shape, forward) for forward in (0, 1))


def test_transforms(tmp_path: Path) -> None:
    jobs = [(*job, replace) for job in possible() for replace in (0, 1)]
    log = same(transforms(jobs), tmp_path, 1, "-U", INSPECT).log
    assert log.count("transform") == len(jobs)
    assert "none" not in log


SOUND = {"left": (700.0, 311.0), "right": (1033.0, 97.0)}


def sound(d: SynthDef, name: str = "left") -> Output:
    high, low = SOUND[name]
    return d.op("+", d.ar("SinOsc", high, 0.0), d.op("*", d.ar("LFSaw", low, 0.0), 0.3))


def spectrum(
    d: SynthDef, signal: Signal, size: float = 512.0, hop: float = 0.5, *more: float
) -> Output:
    """The transform of a signal, in a buffer of the synth's own."""
    buffer = d.ir("LocalBuf", 1.0, size, d.ir("MaxLocalBufs", 4.0))
    shape, active, window = (*more, *(0.0, 1.0, 0.0)[len(more) :])
    return d.kr("FFT", buffer, signal, hop, shape, active, window)


def play(folder: Path, d: SynthDef, *setup: Message, channels: int = 2) -> None:
    """Require the engines to agree about a synth that isn't silent."""
    score = Score(0.3).at(0.0, *setup, ("/d_recv", d.encode()), ("/s_new", d.name, 1000, 0, 0))
    assert same(score, folder, channels).samples.any()


@pytest.mark.parametrize("shape", [RECTANGLE, SINE, HANN])
@pytest.mark.parametrize("hop", [0.25, 0.5, 1.0])
def test_there_and_back(tmp_path: Path, shape: int, hop: float) -> None:
    d = SynthDef("back")
    plain = spectrum(d, sound(d), 1024.0, hop, shape)
    padded = spectrum(d, sound(d, "right"), 1024.0, hop, shape, 1.0, 256.0)
    slow = spectrum(d, d.kr("SinOsc", 70.0, 0.0), 128.0, hop, shape)
    d.out(0.0, d.ar("IFFT", plain, shape, 0.0), d.ar("IFFT", padded, shape, 256.0))
    d.out(2.0, d.ar("K2A", d.kr("IFFT", slow, shape, 0.0)))
    play(tmp_path, d, channels=3)


type Range = tuple[float, float]

TRIGGER: Range = (0.0, 0.0)
"""Stands for an input that changes."""

CHANGES: dict[str, list[Range]] = {
    "PV_BinScramble": [(0, 1), (0, 1), TRIGGER],
    "PV_BinShift": [(0.25, 4), (-20, 20), (0, 1)],
    "PV_BrickWall": [(-1, 1)],
    "PV_ConformalMap": [(-1, 1), (-1, 1)],
    "PV_Conj": [],
    "PV_Diffuser": [TRIGGER],
    "PV_LocalMax": [(0, 20)],
    "PV_MagAbove": [(0, 20)],
    "PV_MagBelow": [(0, 20)],
    "PV_MagClip": [(0, 20)],
    "PV_MagFreeze": [TRIGGER],
    "PV_MagNoise": [],
    "PV_MagShift": [(0.25, 4), (-20, 20)],
    "PV_MagSmear": [(0, 10)],
    "PV_MagSquared": [],
    "PV_PhaseShift": [(-4, 4), (0, 1)],
    "PV_PhaseShift90": [],
    "PV_PhaseShift270": [],
    "PV_RandComb": [(0, 1), TRIGGER],
    "PV_RectComb": [(0, 20), (0, 1), (0, 1)],
}
"""Units that change a spectrum, and the ranges of their other inputs. Some of them read
memory that isn't theirs if an input is out of its range."""

MIXES: dict[str, list[Range]] = {
    "PV_Add": [],
    "PV_BinWipe": [(-1, 1)],
    "PV_Copy": [],
    "PV_CopyPhase": [],
    "PV_Div": [],
    "PV_MagDiv": [(0.0001, 1)],
    "PV_MagMul": [],
    "PV_Max": [],
    "PV_Min": [],
    "PV_Mul": [],
    "PV_RandWipe": [(0, 1), TRIGGER],
    "PV_RectComb2": [(0, 20), (0, 1), (0, 1)],
}
"""Units that make one spectrum of two, and the ranges of their other inputs."""

ALL = {**CHANGES, **MIXES}


def between(d: SynthDef, limits: Range, share: float = 0.3) -> Signal:
    low, high = limits
    return d.kr("Impulse", 40.0, 0.0) if limits == TRIGGER else low + share * (high - low)


@pytest.mark.parametrize("name", ALL)
def test_changes(tmp_path: Path, name: str) -> None:
    d = SynthDef("change")
    d.ir("RandSeed", 1.0, 1234.0)
    chains = [spectrum(d, sound(d))]
    if name in MIXES:
        chains.append(spectrum(d, sound(d, "right")))
    changed = d.kr(name, *chains, *(between(d, limits) for limits in ALL[name]))
    d.out(0.0, *(d.ar("IFFT", chain, 0.0, 0.0) for chain in [changed, *chains[1:]]))
    play(tmp_path, d)


ANALYSES: dict[str, tuple[int, int, list[float]]] = {
    "BeatTrack": (4, 1024, [0.0]),
    "KeyTrack": (1, 4096, [2.0, 0.5]),
    "Loudness": (1, 1024, [0.25, 1.0]),
    "MFCC": (13, 1024, [13.0]),
    "Onsets": (1, 512, [0.5, 3.0, 1.0, 0.1, 10.0, 11.0, 1.0, 0.0]),
    "PV_HainsworthFoote": (1, 512, [1.0, 0.5, 0.1, 0.04]),
    "PV_JensenAndersen": (1, 512, [0.25, 0.25, 0.25, 0.25, 0.1, 0.04]),
    "SpecCentroid": (1, 512, []),
    "SpecFlatness": (1, 512, []),
    "SpecPcile": (1, 512, [0.5, 1.0, 0.0]),
}
"""Units that measure a spectrum: how many outputs they have, its size, and their other
inputs."""


@pytest.mark.parametrize("name", ANALYSES)
def test_analyses(tmp_path: Path, name: str) -> None:
    outputs, size, more = ANALYSES[name]
    d = SynthDef("analysis")
    found = d.many(name, KR, outputs, spectrum(d, sound(d), float(size)), *more)
    d.out(0.0, *(d.ar("K2A", x) for x in found))
    play(tmp_path, d, channels=outputs)


def test_single_bins(tmp_path: Path) -> None:
    """Take a spectrum apart with demand-rate units, and put part of it together again."""
    d = SynthDef("bins")
    chain = spectrum(d, sound(d))
    parts = [
        d.dr("Unpack1FFT", chain, 512.0, float(bin), float(part))
        for bin, part in itertools.product(range(2, 12), (0, 1))
    ]
    packed = d.kr("PackFFT", chain, 512.0, 2.0, 11.0, 1.0, float(len(parts)), *parts)
    alone = d.dr("Unpack1FFT", chain, 512.0, 9.0, 0.0)
    [level] = d.many("Demand", KR, 1, d.op(">", chain, -1.0), 0.0, alone)
    d.out(0.0, d.ar("IFFT", packed, 0.0, 0.0), d.ar("K2A", level))
    play(tmp_path, d)


KERNELS: list[Message] = [
    *(("/b_alloc", i, 512, 1) for i in range(2)),
    *(("/b_gen", i, name, 7, 1.0, 0.5, 0.25) for i, name in enumerate(["sine1", "cheby"])),
    ("/b_alloc", 2, 2048, 1),
    ("/b_gen", 2, "PreparePartConv", 0, 256),
]

CONVOLUTIONS: dict[str, list[float | Range]] = {
    "Convolution2": [0.0, TRIGGER, 512.0],
    "Convolution2L": [TRIGGER, TRIGGER, 512.0, 2.0],
    "Convolution3": [0.0, 0.0, 512.0],
    "PartConv": [256.0, 2.0],
    # After a trigger this one reads memory that it hasn't set.
    "StereoConvolution2L": [0.0, 1.0, 0.0, 512.0, 1.0],
}


@pytest.mark.parametrize("name", CONVOLUTIONS)
def test_convolutions(tmp_path: Path, name: str) -> None:
    d = SynthDef("convolution")
    outputs = 2 if name.startswith("Stereo") else 1
    more = [between(d, x) if isinstance(x, tuple) else x for x in CONVOLUTIONS[name]]
    d.out(0.0, *d.many(name, AR, outputs, sound(d), *more))
    d.out(0.0, d.ar("Convolution", sound(d), sound(d, "right"), 256.0))
    play(tmp_path, d, *KERNELS)


@st.composite
def chains(draw: st.DrawFn) -> SynthDef:
    """Some of the units one after the other."""
    d = SynthDef("chain")
    d.ir("RandSeed", 1.0, 99.0)
    size = float(draw(st.sampled_from([64, 128, 256, 1024, 4096])))
    hop = draw(st.sampled_from([0.1, 0.25, 0.5, 1.0]))
    shapes = st.sampled_from([RECTANGLE, SINE, HANN])
    window = draw(st.sampled_from([0.0, 64.0]))
    first, second = (
        spectrum(d, sound(d, name), size, hop, draw(shapes), 1.0, window) for name in SOUND
    )
    shares = st.sampled_from([0.0, 0.1, 0.5, 0.8, 1.0])
    for name in draw(st.lists(st.sampled_from([*ALL]), max_size=4)):
        used = [first, second] if name in MIXES else [first]
        first = d.kr(name, *used, *(between(d, limits, draw(shares)) for limits in ALL[name]))
    d.out(0.0, *(d.ar("IFFT", chain, draw(shapes), window) for chain in (first, second)))
    return d


@given(chains(), st.sampled_from([16, 64]))
def test_chains(d: SynthDef, block: int) -> None:
    score = Score(0.2).at(0.0, ("/d_recv", d.encode()), ("/s_new", d.name, 1000, 0, 0))
    with TemporaryDirectory() as folder:
        same(score, Path(folder), 2, "-z", str(block))


@pytest.mark.parametrize(
    ("size", "more"),
    [
        *((size, []) for size in (1, 32, 500, 65536, 524288)),
        *((512, [hop]) for hop in (0.0, -1.0, 0.3, 3.0)),
        *((512, [0.5, shape]) for shape in (0.7, 2.0, -2.0)),
        *((512, [0.5, 0.0, 1.0, window]) for window in (8.0, 100.0, 1024.0, -5.0)),
    ],
)
def test_odd_settings(tmp_path: Path, size: int, more: list[float]) -> None:
    d = SynthDef("odd")
    hop, *others = more or [0.5]
    d.out(0.0, d.ar("IFFT", spectrum(d, sound(d), float(size), hop, *others), 0.0, 0.0))
    same(Score(0.1).at(0.0, ("/d_recv", d.encode()), ("/s_new", "odd", 1, 0, 0)), tmp_path)


# Where sccinch differs from scsynth on purpose, as listed in the README.


def test_transforms_that_crash_scsynth(tmp_path: Path) -> None:
    """There is no such transform, or it works in spite of where the memory starts."""
    none = [(12, 12, RECTANGLE), (100, 100, SINE), (16, 12, SINE), (16, 64, SINE), (16, 16, 7)]
    fine = [(16, 8, HANN), (8, 8, SINE), (4096, 1024, HANN)]
    jobs = [
        (*job, forward, 0, start) for job in none + fine for forward in (0, 1) for start in (0, 3)
    ]
    log = render(SCCINCH, transforms(jobs), tmp_path, 1, "-U", INSPECT).log
    sums = [line.split(": ")[1] for line in log.splitlines() if line.startswith("transform")]
    assert sums[: 4 * len(none)] == ["none"] * (4 * len(none))
    aligned, moved = sums[4 * len(none) :: 2], sums[4 * len(none) + 1 :: 2]
    assert aligned == moved
    assert "none" not in aligned
