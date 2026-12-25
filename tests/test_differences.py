"""Where sccinch differs from scsynth on purpose, as listed in the README.

`marks` plays synths that each scale the bus and add their own number, so the output
shows which nodes ran and in what order.
"""

from pathlib import Path

import pytest

from sc.osc import Message, Score
from sc.render import SCCINCH, render
from sc.synthdef import SynthDef, synthdef_file

BLOCK = 64 / 48000


def definitions() -> bytes:
    mark = SynthDef("mark", k=1.0, action=0.0, time=100.0)
    heard = mark.ar("In", 0.0)
    mark.out(0.0, mark.op("+", mark.op("*", heard, 10.0), mark["k"]), kind="ReplaceOut")
    mark.kr("Line", 0.0, 1.0, mark["time"], mark["action"])
    level = SynthDef("level", a=0.0, b=0.0, c=0.0)
    sums = [level.op("+", level.ar("DC", 0.0), level[name]) for name in "abc"]
    level.out(0.0, *sums)
    return synthdef_file([mark, level])


DEFINITIONS = definitions()


def synth(k: float, *more: float | str) -> Message:
    """Add a synth at the end of the root group. Its ID is 1000 + k."""
    return ("/s_new", "mark", 1000 + int(k), 1, 0, "k", k, *more)


def play(folder: Path, *steps: tuple[Message, ...], channels: int = 1) -> tuple[list[float], str]:
    """The first sample of each block, and what was printed. Each step starts a block."""
    score = Score((len(steps) - 0.5) * BLOCK).at(0.0, ("/d_recv", DEFINITIONS))
    for i, step in enumerate(steps):
        score.at((i + 0.5) * BLOCK if i else 0.0, *step)
    result = render(SCCINCH, score, folder, channels)
    return [float(x) for x in result.samples[::64].ravel()], result.log


ONE_TWO = (synth(1), synth(2))


@pytest.mark.parametrize(
    "command", [("/n_before", 1001, 0), ("/n_after", 1001, 0), ("/s_new", "mark", 1003, 4, 0)]
)
def test_beside_the_root(tmp_path: Path, command: Message) -> None:
    heard, log = play(tmp_path, ONE_TWO, (command,))
    assert heard == [12, 12]
    assert "nothing can go beside the root group or replace it" in log


@pytest.mark.parametrize("command", ["/n_before", "/n_after"])
def test_beside_itself(tmp_path: Path, command: str) -> None:
    heard, log = play(tmp_path, ONE_TWO, ((command, 1001, 1001),))
    assert heard == [12, 12]
    assert "FAILURE" not in log


@pytest.mark.parametrize("command", ["/g_head", "/g_tail"])
def test_group_inside_itself(tmp_path: Path, command: str) -> None:
    groups = ("/g_new", 100, 0, 0), ("/g_new", 101, 0, 100), ("/s_new", "mark", 1001, 0, 101)
    heard, log = play(tmp_path, groups, ((command, 100, 100),), ((command, 101, 100),))
    assert heard == [1, 1, 1]
    assert log.count("Node 100 cannot go inside or beside itself") == 2


def test_order_around_itself(tmp_path: Path) -> None:
    """Synth 2 is both where the others go and one of those to move."""
    after = ("/n_order", 3, 1002, 1003, 1002, 1001)
    before = ("/n_order", 2, 1002, 1002, 1003, 1001)
    heard, _ = play(tmp_path, (synth(1), synth(2), synth(3)), (after,), (before,))
    assert heard == [123, 321, 231]


def test_replace_with_taken_id(tmp_path: Path) -> None:
    replace = ("/s_new", "mark", 1002, 4, 1001, "k", 5.0)
    heard, log = play(tmp_path, ONE_TWO, (replace,), (("/n_free", 1001),))
    assert heard == [12, 12, 2]
    assert log.count("FAILURE") == 1
    assert "duplicate node ID" in log


def test_ending_the_root_group(tmp_path: Path) -> None:
    ending = synth(2, "action", 14.0, "time", 0.0)
    heard, log = play(tmp_path, (synth(1), ending), (), (), (synth(3),))
    assert heard == [12, 0, 0, 3]
    assert "FAILURE" not in log


PAUSE, WAKE = ("/n_run", 1001, 0), ("/n_run", 1001, 1)


def test_waking_before_the_first_block(tmp_path: Path) -> None:
    heard, _ = play(tmp_path, (synth(1), PAUSE, WAKE), ())
    assert heard == [1, 1]


def test_pausing_twice_before_the_first_block(tmp_path: Path) -> None:
    heard, _ = play(tmp_path, (synth(1), PAUSE, PAUSE), (WAKE,), ())
    assert heard == [0, 1, 1]


def test_fill(tmp_path: Path) -> None:
    start = ("/s_new", "level", 1000, 0, 0)
    heard, _ = play(tmp_path, (start, ("/n_fill", 1000, 0, 2, 5.0, 2, 1, 7.0)), channels=3)
    assert heard == [5, 5, 7]


@pytest.mark.parametrize("number", [-1, 1024, 5000])
def test_buffer_numbers(tmp_path: Path, number: int) -> None:
    _, log = play(tmp_path, (("/b_alloc", number, 10, 1),))
    assert "FAILURE IN SERVER /b_alloc buffer number out of range" in log


def test_argument_types(tmp_path: Path) -> None:
    heard, log = play(tmp_path, ONE_TWO, (("/n_free", "x"),))
    assert heard == [12, 12]
    assert "FAILURE IN SERVER /n_free wrong argument type" in log


def test_damaged_definition(tmp_path: Path) -> None:
    heard, log = play(tmp_path, ONE_TWO, (("/d_recv", DEFINITIONS[:100]),))
    assert heard == [12, 12]
    assert "cannot read a synth definition" in log
