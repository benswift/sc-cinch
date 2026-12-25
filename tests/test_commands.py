"""Random sequences of commands, compared with scsynth.

Every synth changes the bus in a way that depends on what ran before it, so the
output shows which nodes ran and in what order.

The strategies stay away from what scsynth gets wrong, since sccinch does something
else there on purpose:

- placing a node beside the root group, or beside itself, takes it out of the tree
- placing a group inside itself crashes
- replacing a node by one with an ID that is taken makes the first node impossible
  to find
- a synth in the root group that frees its group takes the root group away
- a synth that is paused before its first block doesn't wake again in that block, and one
  that is paused twice crashes
- `/n_fill` reads its last value as zero
"""

import itertools
import tempfile
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from sc.compare import same
from sc.osc import Arg, Message, Score
from sc.osc import message as message_bytes
from sc.render import INSPECT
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
    # Unit 1 has commands. It's from the plugin in tests/native/commands.cpp.
    commanded = SynthDef("commanded", k=1.0, extra=0.0)
    commanded.kr("Commanded", commanded["k"], 0.0, 0.0)
    mark(commanded)
    return synthdef_file([plain, ending, remote, pauser, commanded])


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
    names = ["plain", "ending", "remote", "pauser", "commanded", "commanded", "unknown"]
    name = draw(st.sampled_from(names))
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


# The ones for a plugin print what they get. "act" does a done action, but not the one that
# frees the group, since that could be the root group.
for_units = st.one_of(
    message("/u_cmd", anything, st.sampled_from([1, 1, 1, 0, -1, 99]), st.just("show"), values),
    message("/u_cmd", synths, st.just(1), st.just("act"), st.sampled_from([*range(14), 15])),
    message("/u_cmd", anything, st.just(1), st.just("missing")),
)
inner = st.one_of(
    for_units, message("/n_free", anything), message("/n_set", anything, controls, values)
)
for_plugins = st.one_of(
    message("/cmd", st.sampled_from(["show", "missing"]), values),
    message("/cmd", st.just("relay"), st.just("a"), st.integers(0, 7), st.integers(0, 7)),
    message(
        "/cmd", st.just("relay"), st.just("a"), st.sampled_from([3, 7, 7]), st.just(0), st.just(0),
        inner.map(lambda m: message_bytes(*m)),
    ),
)  # fmt: skip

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
    for_units,
    for_plugins,
)  # fmt: skip

scripts = st.lists(
    st.tuples(st.integers(0, 24), st.lists(commands, min_size=1, max_size=5)), max_size=12
)


type Events = list[tuple[int, list[Message]]]


def number(script: Events) -> Events:
    """Give each new node that needs one an ID that nothing else has."""
    ids = itertools.count(5000)

    def fill_in(m: Message) -> Message:
        address, *args = m
        return (address, *(next(ids) if x == FRESH else x for x in args))

    ordered = sorted(script, key=lambda event: event[0])
    return [(step, [fill_in(m) for m in batch]) for step, batch in ordered]


def pause_once(events: Events) -> Events:
    """Leave out what would wake or pause a synth that has been paused before its first
    block. That comes later than usual if a group is paused."""
    born: dict[Arg, int] = {}
    paused: set[Arg] = set()
    last: Arg = 0
    is_group_paused = False
    kept: Events = []
    for step, batch in events:
        messages: list[Message] = []
        for m in batch:
            node = last if m[1] == -1 else m[1]
            if m[0] == "/s_new":
                last = m[2]
                born[last] = step // 2
                paused.discard(last)
            elif m[0] == "/n_run":
                if node in paused and (born[node] == step // 2 or is_group_paused):
                    continue
                if m[2] == 0 and node in born:
                    paused.add(node)
                elif m[2] == 0:
                    is_group_paused = True
            messages.append(m)
        kept.append((step, messages))
    return kept


@given(scripts)
def test_commands(script: Events) -> None:
    score = Score(32 * BLOCK).at(0.0, ("/d_recv", DEFINITIONS), ("/g_new", 100, 0, 0))
    for step, batch in pause_once(number(script)):
        score.at((step + 0.5) * BLOCK / 2, *batch)
    with tempfile.TemporaryDirectory() as folder:
        same(score, Path(folder), 2, "-U", INSPECT)
