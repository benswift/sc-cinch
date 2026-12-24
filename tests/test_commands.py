"""Random sequences of commands, compared with scsynth.

Every synth changes the bus in a way that depends on what ran before it, so the
output shows which nodes ran and in what order.

The strategies stay away from what scsynth gets wrong, since sc-cinch does something
else there on purpose:

- placing a node beside the root group, or beside itself, takes it out of the tree
- placing a group inside itself crashes
- replacing a node by one with an ID that is taken makes the first node impossible
  to find
- a synth in the root group that frees its group takes the root group away
- `/n_fill` reads its last value as zero
"""

import itertools
import tempfile
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from sc.compare import same
from sc.osc import Message, Score
from sc.synthdef import SynthDef, synthdef_file

BLOCK = 64 / 48000


def mark(d: SynthDef) -> None:
    """Scale the bus and add this synth's own number."""
    heard = d.ar("In", 0.0)
    level = d.op("+", d["k"], d["extra"])
    d.out(0.0, d.op("+", d.op("*", heard, 0.75), level), kind="ReplaceOut")


def definitions() -> bytes:
    plain = SynthDef("plain", k=1.0, extra=0.0)
    mark(plain)
    # Ends after some time, with any done action.
    ending = SynthDef("ending", k=1.0, extra=0.0, time=0.005, action=2.0)
    mark(ending)
    ending.kr("Line", 0.0, 1.0, ending["time"], ending["action"])
    # Acts on another node by its ID, which is out of reach of the commands that set
    # ranges of controls.
    remote = SynthDef("remote", k=1.0, extra=0.0, gap=[0.0, 0.0], node=1000.0, time=0.4)
    late = remote.op(">", remote.kr("Line", 0.0, 1.0, 0.01, 0.0), remote["time"])
    mark(remote)
    remote.kr("Free", late, remote["node"])
    pauser = SynthDef("pauser", k=1.0, extra=0.0, gap=[0.0, 0.0], node=1000.0, time=0.4)
    early = pauser.op("<", pauser.kr("Line", 0.0, 1.0, 0.01, 0.0), pauser["time"])
    mark(pauser)
    pauser.kr("Pause", early, pauser["node"])
    return synthdef_file([plain, ending, remote, pauser])


DEFINITIONS = definitions()

# A group only goes into groups with a lower ID, and only beside nodes with a lower
# ID, so there can be no group inside itself.
GROUPS = [100, 101, 102, 103]
SYNTHS = [1000, 1001, 1002, 1003, 1004]
FREEING_GROUPS = [2000, 2001]
MISSING = 77
FRESH = -99

synths = st.sampled_from(SYNTHS)
groups = st.sampled_from(GROUPS)
anything = st.sampled_from([*GROUPS, *SYNTHS, *FREEING_GROUPS, 0, -1, MISSING])
values = st.integers(-8, 8).map(lambda n: n / 4)
times = st.integers(1, 12).map(lambda n: n * BLOCK / 2)
controls = st.sampled_from(["k", "extra", 0, 1, "missing", 99, -5])
buses = st.sampled_from([0, 1, 2, -1])
pairs = st.lists(st.tuples(controls, values), max_size=2).map(lambda ps: [x for p in ps for x in p])


def message(address: str, *parts: st.SearchStrategy) -> st.SearchStrategy[Message]:
    return st.tuples(*parts).map(lambda values: (address, *values))


@st.composite
def places(draw: st.DrawFn, node: int) -> tuple[int, int, int]:
    """An ID for a new node, an add action and a target."""
    lower = [n for n in [*GROUPS, *SYNTHS] if n < node or (node >= 1000 and n != node)]
    action = draw(st.integers(0, 4 if lower else 1))
    if action < 2:
        return node, action, draw(st.sampled_from([0, *(n for n in GROUPS if n < node), MISSING]))
    target = draw(st.sampled_from([*lower, MISSING]))
    if action == 4 and node >= 1000 and target >= 1000:
        return draw(st.sampled_from([FRESH, target])), action, target
    return (FRESH if action == 4 else node), min(action, 4 if node >= 1000 else 3), target


@st.composite
def new_synths(draw: st.DrawFn) -> Message:
    name = draw(st.sampled_from(["plain", "ending", "remote", "pauser", "unknown"]))
    action = draw(st.integers(0, 16))
    if name == "ending" and action == 14:
        node = draw(st.sampled_from(FREEING_GROUPS))
        place = (node, draw(st.integers(0, 1)), draw(groups))
    else:
        place = draw(places(draw(synths)))
    extra: list = []
    if name == "ending":
        extra = ["action", action, "time", draw(times)]
    elif name in ("remote", "pauser"):
        extra = ["node", draw(st.sampled_from([*GROUPS, *SYNTHS, -1, MISSING]))]
    return ("/s_new", name, *place, *draw(pairs), *extra)


@st.composite
def moves(draw: st.DrawFn) -> Message:
    node = draw(st.sampled_from([*GROUPS, *SYNTHS, MISSING]))
    _, action, target = draw(places(node))
    address = ["/g_head", "/g_tail", "/n_before", "/n_after", "/n_after"][action]
    return (address, target, node) if action < 2 else (address, node, target)


@st.composite
def orders(draw: st.DrawFn) -> Message:
    action = draw(st.integers(0, 3))
    targets = [0, *GROUPS, MISSING] if action < 2 else [*GROUPS, MISSING]
    nodes = draw(st.lists(st.sampled_from([*SYNTHS, MISSING]), min_size=1, max_size=4, unique=True))
    return ("/n_order", action, draw(st.sampled_from(targets)), *nodes)


commands = st.one_of(
    new_synths(),
    new_synths(),
    groups.flatmap(places).map(lambda place: ("/g_new", *place)),
    moves(),
    orders(),
    message("/n_free", anything),
    message("/n_run", anything, st.integers(0, 1)),
    st.builds(lambda node, more: ("/n_set", node, *more), anything, pairs),
    message("/n_setn", anything, controls, st.just(2), values, values),
    st.builds(
        lambda node, control, count, value: (
            "/n_fill", node, control, count, value, "missing", 1, 0.0,
        ),
        anything, controls, st.integers(0, 3), values,
    ),
    message("/n_map", anything, controls, buses),
    message("/n_mapn", anything, controls, buses, st.integers(0, 3)),
    message("/s_noid", anything),
    message("/g_freeAll", anything),
    message("/g_deepFree", anything),
    message("/c_set", st.integers(0, 2), values),
)  # fmt: skip

scripts = st.lists(
    st.tuples(st.integers(0, 24), st.lists(commands, min_size=1, max_size=5)), max_size=12
)


def number(script: list[tuple[int, list[Message]]]) -> list[tuple[int, list[Message]]]:
    """Give each new node that needs one an ID that nothing else has."""
    ids = itertools.count(5000)

    def fill_in(m: Message) -> Message:
        address, *args = m
        return (address, *(next(ids) if x == FRESH else x for x in args))

    ordered = sorted(script, key=lambda event: event[0])
    return [(step, [fill_in(m) for m in batch]) for step, batch in ordered]


@given(scripts)
def test_commands(script: list[tuple[int, list[Message]]]) -> None:
    score = Score(32 * BLOCK).at(0.0, ("/d_recv", DEFINITIONS), ("/g_new", 100, 0, 0))
    for step, batch in number(script):
        score.at((step + 0.5) * BLOCK / 2, *batch)
    with tempfile.TemporaryDirectory() as folder:
        same(score, Path(folder))
