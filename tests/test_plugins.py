"""Commands that plugins define, and what else they ask of their host.

The plugin in tests/native/commands.cpp notes what happens to it. In a score it prints that
at once, so the order of everything is compared.
"""

import itertools
from pathlib import Path

import pytest

from sc import pair as live
from sc.compare import messages, same
from sc.live import Engine
from sc.osc import Arg, Message, Score
from sc.osc import message as message_bytes
from sc.pair import Pair
from sc.render import INSPECT, SCCINCH, render
from sc.synthdef import SynthDef

BLOCK = 64 / 48000


def commanded() -> bytes:
    """A synth with two units that have commands. The controls come first, as unit 0."""
    d = SynthDef("commanded", n=1.0, action=0.0, asks=0.0)
    d.kr("Commanded", d["n"], d["action"], d["asks"])
    d.kr("Commanded", d.op("+", d["n"], 10.0), 0.0, 0.0)
    return d.encode()


NEW: Message = ("/s_new", "commanded", 1000, 0, 0)
SHOW = message_bytes("/cmd", "show", 5)


def play(folder: Path, *steps: tuple[Message, ...]) -> list[str]:
    """What both engines print. Each step comes in the middle of a block."""
    score = Score((len(steps) + 1) * BLOCK).at(0.0, ("/d_recv", commanded()))
    for i, step in enumerate(steps):
        score.at((i + 0.5) * BLOCK, *step)
    return messages(same(score, folder, 1, "-U", INSPECT))


def test_definitions(tmp_path: Path) -> None:
    """The first definition of anything is the one that counts."""
    fill = ("/b_alloc", 0, 8, 1), ("/b_gen", 0, "fill")
    heard = play(tmp_path, (("/cmd", "defined"), ("/cmd", "show"), *fill, NEW), (unit("show"),))
    assert not any("second" in line for line in heard)


ARGUMENTS: list[tuple[Arg, ...]] = [
    (), (1,), (-1, 2.5, "text"), (b"bytes", 1), (b"",), ([1, 2.0], "x"), ("", "abc", "abcd"),
]  # fmt: skip


def unit(name: str, *more: Arg, node: int = 1000, index: Arg = 1) -> Message:
    return ("/u_cmd", node, index, name, *more)


@pytest.mark.parametrize("arguments", ARGUMENTS)
def test_arguments(tmp_path: Path, arguments: tuple[Arg, ...]) -> None:
    commands = ("/cmd", "show", *arguments), unit("show", *arguments)
    assert sum(" rest" in line for line in play(tmp_path, (NEW,), commands)) == 2


def test_long_arguments(tmp_path: Path) -> None:
    long = "x" * 5000
    commands = unit("act", 0, long), ("/cmd", "relay", "a", 7, 0, 0, SHOW, long)
    play(tmp_path, (NEW, *commands), commands)


def test_order(tmp_path: Path) -> None:
    """Commands for plugins take their turn with the others."""
    set_n = ("/n_set", 1000, "n", 3.0)
    play(tmp_path, (NEW,), (unit("show"), set_n, unit("show"), ("/n_free", 1000), unit("show")))


WRONG: list[Message] = [
    ("/cmd",), ("/cmd", "missing"), ("/cmd", 1), ("/u_cmd",), ("/u_cmd", 1000), ("/u_cmd", 1000, 1),
    unit("show", node=77), unit("show", node=0), unit("show", index=-1), unit("show", index=9),
    unit("missing"), ("/u_cmd", 1000, 1, 2), unit("show", index=0), unit("show", index=1.9),
    ("/u_cmd", 1000.7, 1, "show"), unit("show", node=-1),
]  # fmt: skip


@pytest.mark.parametrize("is_new", [True, False])
@pytest.mark.parametrize("command", WRONG)
def test_wrong_commands(tmp_path: Path, command: Message, is_new: bool) -> None:
    """The errors are the same whether or not the synth has started."""
    play(tmp_path, *([(NEW, command)] if is_new else [(NEW,), (command,)]))


@pytest.mark.parametrize(
    "steps",
    [
        [(NEW, unit("show", 1), unit("show", index=2), unit("show", 2))],
        [(NEW, unit("show"), ("/n_set", 1000, "n", 3.0), unit("show"))],
        [(NEW, unit("show"), ("/n_free", 1000))],
        [(NEW, unit("show"), ("/s_new", "commanded", 1001, 4, 1000)), (unit("show", node=1001),)],
        [(NEW, unit("act", 2), unit("show")), (unit("show"),)],
        [(NEW, unit("act", 1), unit("show")), (unit("show"),), (("/n_run", 1000, 1),)],
        [(NEW, ("/n_run", 1000, 0), unit("show")), (unit("show"),), (("/n_run", 1000, 1),)],
        [(("/g_new", 1, 0, 0), ("/n_run", 1, 0), ("/s_new", "commanded", 1000, 0, 1), unit("show")),
         (unit("show"),), (("/n_run", 1, 1),)],
        [(NEW, *(unit("show", n) for n in range(50)))],
    ],
)  # fmt: skip
def test_commands_for_a_new_synth(tmp_path: Path, steps: list[tuple[Message, ...]]) -> None:
    """Its units aren't constructed yet, so the commands wait for that."""
    play(tmp_path, *steps, ())


@pytest.mark.parametrize("message", [(), (SHOW,)])
@pytest.mark.parametrize("answers", range(8))
def test_stages(tmp_path: Path, answers: int, message: tuple[bytes, ...]) -> None:
    play(tmp_path, (("/cmd", "relay", "a", answers, 0, 0, *message), ("/cmd", "show")))


@pytest.mark.parametrize("message", [(), (SHOW,)])
@pytest.mark.parametrize("omitted", range(1, 8))
def test_left_out_stages(tmp_path: Path, omitted: int, message: tuple[bytes, ...]) -> None:
    play(tmp_path, (("/cmd", "relay", "a", 7, omitted, 0, *message), ("/cmd", "show")))


@pytest.mark.parametrize("again", [2, 3, 4])
def test_stage_that_starts_another(tmp_path: Path, again: int) -> None:
    play(tmp_path, (("/cmd", "relay", "a", 7, 0, again), ("/cmd", "show")))


def test_formats(tmp_path: Path) -> None:
    headers = [
        "wav",
        "WAV",
        "aiff",
        "aifc",
        "sun",
        "next",
        "raw",
        "ircam",
        "w64",
        "caf",
        "flac",
        "",
    ]
    samples = [
        "int8",
        "int16",
        "INT24",
        "int32",
        "float",
        "double",
        "mulaw",
        "alaw",
        "uint8",
        "",
        "x",
    ]
    pairs = [("/cmd", "format", h, s) for h, s in itertools.product([*headers, "none"], samples)]
    play(tmp_path, (*pairs, ("/cmd", "format"), ("/cmd", "format", "wav")))


# Live servers. These share a process with the tests in test_live.py.

one_process = pytest.mark.xdist_group("live")
RELAY: Message = ("/cmd", "relay", "a", 7)


TOGETHER, BY_THREAD, UNORDERED = 1, 2, 0
"""Whether to compare the order of what happens, of what happens on each thread, or neither."""


def notes(pair: Pair, *steps: list[Message], order: int = TOGETHER) -> list[Message]:
    """Send both servers the same messages, and require the same replies and notes."""
    live.reset(pair)
    live.same(pair, [("/d_recv", commanded()), ("/cmd", "report")])
    return live.same(pair, *steps, [("/cmd", "report", order)])


@one_process
@pytest.mark.parametrize("message", [(), (message_bytes("/n_query", 0),)])
@pytest.mark.parametrize("answers", range(16))
def test_live_stages(pair: Pair, answers: int, message: tuple[bytes, ...]) -> None:
    """The host gets no client if there's an 8 in the number."""
    heard = notes(pair, [("/cmd", "relay", "a", answers, 0, 0, *message)])
    assert (("/done", "a") in heard) == (answers == 7)


@one_process
@pytest.mark.parametrize("omitted", range(1, 8))
def test_live_left_out_stages(pair: Pair, omitted: int) -> None:
    notes(pair, [("/cmd", "relay", "a", 7, omitted, 0, message_bytes("/n_query", 0))])


@one_process
def test_live_without_a_name(pair: Pair) -> None:
    assert ("/done", "") not in notes(pair, [("/cmd", "relay", "")])


@one_process
@pytest.mark.parametrize("again", [2, 3, 4])
def test_live_stage_that_starts_another(pair: Pair, again: int) -> None:
    """The first one's client hears about both."""
    heard = notes(pair, [(*RELAY, 0, again)], order=BY_THREAD)
    assert [reply for reply in heard if reply[0] == "/done"] == [("/done", "a"), ("/done", "inner")]


@one_process
@pytest.mark.parametrize("inner", [("/d_load", "/nowhere/tone.scsyndef"), ("/b_alloc", 0, 8, 1)])
def test_live_job_in_a_completion_message(pair: Pair, inner: Message) -> None:
    """The first of these fails before the last stage, and the second is done after it."""
    heard = notes(pair, [(*RELAY, 0, 0, message_bytes(*inner))])
    assert [reply[0] for reply in heard][-2:] in (["/fail", "/done"], ["/done", "/done"])


@one_process
def test_live_order_of_jobs(pair: Pair) -> None:
    """Plugins' commands take their turn with other jobs."""
    live.reset(pair)
    live.same(pair, [("/cmd", "report")])
    live.together(
        pair, RELAY, ("/b_alloc", 0, 8, 1), RELAY, ("/sync", -5), ("/b_alloc", 0, 9, 1),
        ("/cmd", "relay", "b"), ("/b_free", 0), RELAY, ("/sync", -6),
    )  # fmt: skip
    live.same(pair, [("/cmd", "report")])


@one_process
@pytest.mark.parametrize("omitted", range(4))
@pytest.mark.parametrize("number", [0, 1, 3])
def test_live_messages(pair: Pair, number: int, omitted: int) -> None:
    """A message can get to the other thread and be performed there before the function that
    sent it returns, so the order varies."""
    notes(pair, [("/cmd", "send", number, omitted)], [], order=UNORDERED)


@one_process
def test_live_burst_of_messages(pair: Pair) -> None:
    notes(pair, [("/cmd", "send", 0, 0, 1000)], [], order=BY_THREAD)


@one_process
def test_live_commands_from_synths(pair: Pair) -> None:
    for asks in (1, 2):
        notes(pair, [(*NEW, "asks", asks)], [("/n_free", 1000)], order=BY_THREAD)


@one_process
def test_live_wrong_commands(pair: Pair) -> None:
    notes(pair, [NEW], WRONG)


# Where sccinch differs from scsynth on purpose, as listed in the README.


def ours_in_a_score(folder: Path, *steps: tuple[Message, ...]) -> list[str]:
    """What sccinch prints. Each step comes in the middle of a block."""
    score = Score((len(steps) + 1) * BLOCK).at(0.0, ("/d_recv", commanded()))
    for i, step in enumerate(steps):
        score.at((i + 0.5) * BLOCK, *step)
    return messages(render(SCCINCH, score, folder, 1, "-U", INSPECT))


@pytest.mark.parametrize(("action", "blocks"), [(1, 3), (2, 1)])
def test_action_while_units_are_set_up(tmp_path: Path, action: int, blocks: int) -> None:
    """The synth still gets its first block. The score has five, and it's woken in the
    fourth."""
    heard = ours_in_a_score(tmp_path, ((*NEW, "action", action),), (), (), (("/n_run", 1000, 1),))
    assert heard.count(f"a unit goes after {blocks} blocks") == 2


def test_messages_in_a_score(tmp_path: Path) -> None:
    heard = ours_in_a_score(tmp_path, (("/cmd", "send", 1),))
    assert heard == ["perform 1", "perform 0", "free 1000", "sent 0: 1", "free 1001", "sent 1: 1"]


def test_nothing_to_clean_up_with(tmp_path: Path, ours: Engine) -> None:
    command: Message = ("/cmd", "relay", "a", 7, 8, 0, SHOW)
    assert any(line.startswith("show") for line in ours_in_a_score(tmp_path, (command,)))
    assert ours.ask(command) == [("/done", "a")]


test_nothing_to_clean_up_with = one_process(test_nothing_to_clean_up_with)


@pytest.mark.parametrize("asks", [1, 2])
def test_completion_message_from_a_synth(tmp_path: Path, asks: int) -> None:
    """In a score, scsynth carries it out while the unit waits."""
    heard = ours_in_a_score(tmp_path, ((*NEW, "asks", asks),), ())
    after = heard.index("unit 1 has asked")
    assert [line.split(":")[0].split(",")[0] for line in heard[after + 1 :]][-5:-2] == [
        "show", "stage 4 of unit", "clean up after unit",
    ]  # fmt: skip
