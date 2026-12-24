"""Bundles with times, on live servers."""

import itertools
import re
import time

import numpy as np
import pytest
from numpy.typing import NDArray

from sc.live import RATE, Engine
from sc.osc import Arg, Message
from sc.pair import MISSING, Pair, reset, same
from sc.synthdef import SynthDef, synthdef_file

# The servers take a while to start, so one process runs all of these.
pytestmark = pytest.mark.xdist_group("timing")


def test_bundles_wait_for_their_time(timed_pair: Pair) -> None:
    """They run in order of time, and in the order that they came if that is the same."""
    reset(timed_pair)
    now = time.time()
    order = [(0.16, 1), (0.08, 2), (0.16, 3), (0.12, 4), (0.08, 5), (0.16, 6)]
    for engine in timed_pair:
        for delay, bus in order:
            engine.send_bundle(
                now + delay, ("/c_set", bus, 1.0), ("/c_get", bus), ("/n_free", MISSING)
            )
        engine.send(("/c_getn", 1, 6))
    time.sleep(0.25)
    heard = same(timed_pair, [])
    assert [reply[1] for reply in heard if reply[0] == "/c_set"] == [2, 5, 4, 1, 3, 6]


def recorded_clicks(engine: Engine, times: list[float]) -> NDArray[np.int64]:
    """Make a synth that clicks at each time, and return where the clicks are in a
    recording, in samples."""
    frames = round((times[-1] - time.time() + 0.1) * RATE)
    engine.ask(("/b_alloc", 0, frames, 1))
    engine.ask(("/s_new", "tape", 1000, 1, 0))
    for i, at in enumerate(times):
        engine.send_bundle(at, ("/s_new", "click", 1001 + i, 0, 0))
    time.sleep(times[-1] - time.time() + 0.2)
    samples: list[Arg] = []
    questions: list[Message] = [
        ("/b_getn", 0, start, min(1000, frames - start)) for start in range(0, frames, 1000)
    ]
    # The replies to all of them at once are more than a socket holds.
    for some in itertools.batched(questions, 8, strict=False):
        samples += [x for reply in engine.ask(*some) if reply[0] == "/b_setn" for x in reply[4:]]
    return np.flatnonzero(np.array(samples, dtype=np.float32))


def test_bundles_start_on_the_right_sample(timed_pair: Pair) -> None:
    """scsynth does this too, but its clock takes longer to settle after it starts."""
    _, ours = timed_pair
    click = SynthDef("click")
    click.out(8.0, click.ar("Impulse", 0.0, 0.0), kind="OffsetOut")
    click.kr("Line", 0.0, 0.0, 0.01, 2.0)
    tape = SynthDef("tape")
    tape.ar("RecordBuf", 0.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, tape.ar("In", 8.0))
    gaps = np.random.default_rng(1).uniform(0.005, 0.02, 60)
    worst = np.inf
    # JACK can still skip a period, and then it takes some seconds to work out again when
    # each one starts.
    for _ in range(12):
        reset(timed_pair)
        ours.ask(("/d_recv", synthdef_file([click, tape])))
        times = time.time() + 0.2 + np.cumsum(gaps)
        where = recorded_clicks(ours, list(times))
        if len(where) == len(times):
            error = where - (times - times[0]) * RATE
            worst = min(worst, np.abs(error - np.median(error)).max())
        if worst < 2.0:
            return
    raise AssertionError(f"at best, a click was {worst} samples out of place")


def test_clearing_the_schedule(timed_pair: Pair) -> None:
    reset(timed_pair)
    now = time.time()
    for engine in timed_pair:
        engine.send_bundle(now + 0.1, ("/c_set", 1, 1.0))
        engine.send(("/clearSched",))
    time.sleep(0.15)
    same(timed_pair, [("/c_get", 1)])


def test_late_bundles(timed_pair: Pair) -> None:
    """They run straight away, and the server says how late they were."""
    reset(timed_pair)
    for engine in timed_pair:
        engine.send_bundle(time.time() - 1.0, ("/c_get", 1))
        assert engine.replies() == [("/c_set", 1, 0.0)]
        text = engine.printed()
        while not text.endswith("\n"):
            time.sleep(0.01)
            text += engine.printed()
        late = re.fullmatch(r"late (\d+\.\d{9})\n", text)
        assert late and 0.98 < float(late[1]) < 1.1, text
