"""The server with live audio, compared with scsynth.

Both run at the same time, on a sound card that isn't real, and get the same
messages. They have to send the same replies and print the same things.
"""

import itertools
import re
import time
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st
from numpy.typing import NDArray

from sc.live import RATE, Engine, both, jack_server
from sc.osc import Arg, Message, bundle
from sc.osc import message as message_bytes
from sc.synthdef import SynthDef, synthdef_file

# The servers take a second to start, so one process runs all of these.
pytestmark = pytest.mark.xdist_group("live")

NODES = [1000, 1001, 1002, 1003]
GROUPS = [100, 101, 102]
MISSING = 77


def definitions() -> bytes:
    tone = SynthDef("tone", freq=440.0, amp=0.0, pan=[0.0, 1.0, 2.0])
    tone.out(0.0, tone.op("*", tone.ar("SinOsc", tone["freq"], 0.0), tone["amp"]))
    tone.variants = {"low": [110.0, 0.0, 0.0, 1.0, 2.0]}
    bare = SynthDef("bare")
    bare.out(0.0, bare.ar("DC", 0.0))
    ending = SynthDef("ending", action=2.0)
    ending.kr("Line", 0.0, 1.0, 0.0, ending["action"])
    talker = SynthDef("talker")
    talker.kr("SendTrig", talker.kr("Impulse", 0.0, 0.0), 3.0, 1.5)
    name = [float(ord(letter)) for letter in "/hey"]
    talker.kr("SendReply", talker.kr("Impulse", 0.0, 0.0), 12.0, 4.0, *name, 1.5, 2.5)
    return synthdef_file([tone, bare, ending, talker])


DEFINITIONS = definitions()


def quiet_definition(name: str) -> bytes:
    definition = SynthDef(name)
    definition.out(0.0, definition.ar("DC", 0.0))
    return synthdef_file([definition])


OTHER = quiet_definition("other")

# scsynth uses memory after freeing it if it gets /d_freeAll, and crashes later.
FORGET: Message = ("/d_free", "tone", "bare", "ending", "talker")

type Pair = tuple[Engine, Engine]


@pytest.fixture(scope="session")
def jack() -> Iterator[str]:
    with jack_server() as name:
        yield name


@pytest.fixture(scope="session")
def pair(jack: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Pair]:
    with both(jack, tmp_path_factory.mktemp("live")) as engines:
        for engine in engines:
            engine.ask(("/notify", 1))
        yield engines


@pytest.fixture(scope="session")
def timed_pair(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Pair]:
    """Servers for the tests of timing. With a longer period, JACK doesn't have to skip
    any when the computer is busy."""
    with jack_server(512) as jack, both(jack, tmp_path_factory.mktemp("timed")) as engines:
        yield engines


def reset(pair: Pair) -> None:
    """Go back to a server with nothing in it but the definitions."""
    for engine in pair:
        engine.send(("/n_run", 0, 1), ("/g_freeAll", 0), ("/c_fill", 0, 16, 0.0), FORGET)
        engine.send(("/d_recv", DEFINITIONS), *(("/b_free", i) for i in range(3)))
    for engine in pair:
        engine.replies()
        engine.printed()


def steady(reply: Message) -> Message:
    """Leave out the parts of a reply that are never the same twice."""
    return (*reply[:6], reply[8]) if reply[0] == "/status.reply" else reply


def queue(reply: Message) -> str:
    """What kind of thing a server sent. Each kind is in order, but there is no telling
    how the kinds will be mixed."""
    if re.fullmatch(r"/n_(go|end|on|off|move|info)", reply[0]):
        return "nodes"
    return {"/done": "jobs", "/d_removed": "jobs", "/tr": "synths", "/hey": "synths"}.get(
        reply[0], "answers"
    )


def sort_out(replies: list[Message]) -> dict[str, list[Message]]:
    kinds: dict[str, list[Message]] = {}
    for reply in replies:
        kinds.setdefault(queue(reply), []).append(steady(reply))
    return kinds


def lines(text: str) -> list[str]:
    """What a server printed. scsynth prints from more than one thread, so the order
    varies."""
    # sccinch says which node was missing.
    plain = re.sub(r"^Warning Node -?\d+ not found$", "Warning Node not found", text, flags=re.M)
    # The tests send these to find out when a server has finished.
    return sorted(line for line in plain.splitlines() if not line.startswith('[ "/sync"'))


def printed(pair: Pair) -> tuple[list[str], list[str]]:
    """What the servers have printed, once they agree or enough time has passed."""
    theirs, ours = "", ""
    for _ in range(50):
        theirs, ours = theirs + pair[0].printed(), ours + pair[1].printed()
        if lines(theirs) == lines(ours):
            break
        time.sleep(0.02)
    return lines(theirs), lines(ours)


def same(pair: Pair, *steps: list[Message]) -> list[Message]:
    """Send the messages of each step, and require the same answers. What a server does
    in its own time is only in order when a step is over."""
    heard: list[Message] = []
    for step in steps:
        for engine in pair:
            engine.send(*step)
        theirs, ours = (engine.replies() for engine in pair)
        assert sort_out(ours) == sort_out(theirs), step
        heard += theirs
    theirs_said, ours_said = printed(pair)
    assert ours_said == theirs_said
    return heard


def together(pair: Pair, *messages: Message) -> list[Message]:
    """Send some messages for a server to carry out at one moment, and require the same
    answers."""
    for engine in pair:
        engine.send_bundle(None, *messages)
    return same(pair, [])


def message(address: str, *parts: st.SearchStrategy) -> st.SearchStrategy[Message]:
    return st.tuples(*parts).map(lambda values: (address, *values))


synths = st.sampled_from(NODES)
groups = st.sampled_from([0, *GROUPS])
anything = st.sampled_from([0, *GROUPS, *NODES, -1, MISSING])
values = st.integers(-8, 8).map(lambda n: n / 4)
controls = st.sampled_from(["freq", "amp", "pan", 0, 1, 3, 99, -5, "missing"])
buses = st.integers(0, 5)
small = st.integers(0, 3)
buffers = st.sampled_from([0, 1, 2])


@st.composite
def new_nodes(draw: st.DrawFn) -> Message:
    """Synths and groups. A group only goes into or beside a node with a lower ID."""
    node = draw(st.sampled_from([*GROUPS, *NODES]))
    lower = [n for n in [*GROUPS, *NODES] if n < node]
    action = draw(st.integers(0, 3 if lower else 1))
    parents = [0, *(n for n in GROUPS if n < node), MISSING]
    target = draw(st.sampled_from(parents if action < 2 else [*lower, MISSING]))
    if node in GROUPS:
        return ("/g_new", node, action, target)
    name = draw(st.sampled_from(["tone", "tone.low", "bare", "ending", "talker", "unknown"]))
    settings: list[Arg] = (
        ["freq", draw(values), "pan", [draw(values), "c2"]] if name == "tone" else []
    )
    return ("/s_new", name, draw(st.sampled_from([node, node, -1])), action, target, *settings)


@st.composite
def moves(draw: st.DrawFn) -> Message:
    node = draw(st.sampled_from([*GROUPS, *NODES]))
    group = draw(st.sampled_from([0, *(n for n in GROUPS if n < node), MISSING]))
    beside = draw(st.sampled_from([*(n for n in [*GROUPS, *NODES] if n < node), MISSING]))
    return draw(
        st.sampled_from([
            ("/g_head", group, node), ("/g_tail", group, node),
            ("/n_before", node, beside), ("/n_after", node, beside),
        ])
    )  # fmt: skip


questions = st.one_of(
    message("/n_query", anything),
    message("/s_get", anything, controls, controls),
    message("/s_getn", anything, controls, st.integers(0, 4)),
    message("/c_get", buses, buses),
    message("/c_getn", buses, small, buses, small),
    message("/b_get", buffers, st.integers(0, 9)),
    message("/b_getn", buffers, st.integers(0, 9), small),
    message("/b_query", buffers, buffers),
    message("/g_queryTree", anything, st.integers(0, 1)),
    st.just(("/nonsense",)),
)

commands = st.one_of(
    new_nodes(),
    new_nodes(),
    moves(),
    message("/n_free", anything),
    message("/n_run", anything, st.integers(0, 1)),
    message("/n_set", anything, controls, values),
    message("/n_setn", anything, controls, st.just(2), values, values),
    message("/n_map", anything, controls, st.integers(-1, 5)),
    message("/n_mapa", anything, controls, st.integers(-1, 5)),
    message("/n_mapn", anything, controls, st.integers(-1, 5), small),
    message("/s_noid", synths),
    message("/g_freeAll", anything),
    message("/g_deepFree", anything),
    message("/c_set", buses, values),
    message("/c_fill", buses, small, values),
    message("/b_set", buffers, st.integers(0, 9), values),
    message("/b_setn", buffers, st.integers(0, 6), st.just(2), values, values),
    questions,
    questions,
)

# What a server does in its own time. scsynth counts nodes for /status like that too.
jobs = st.one_of(
    st.just(("/status",)),
    message("/b_alloc", buffers, st.integers(1, 8), st.integers(1, 2)),
    message("/b_free", buffers),
    message("/b_zero", buffers),
    message("/b_gen", buffers, st.sampled_from(["sine1", "unknown"]), st.just(2), values),
    st.lists(st.sampled_from(["tone", "tone.low", "bare", "unknown"]), min_size=1, max_size=3).map(
        lambda names: ("/d_free", *names)
    ),
    st.just(("/d_recv", DEFINITIONS)),
)

steps = st.one_of(
    st.lists(commands, min_size=1, max_size=8),
    st.lists(commands, min_size=1, max_size=8),
    jobs.map(lambda job: [job]),
)


@given(st.lists(steps, min_size=1, max_size=5))
def test_commands(pair: Pair, script: list[list[Message]]) -> None:
    reset(pair)
    same(pair, *script)


def build_tree(pair: Pair) -> None:
    """Groups inside groups, and synths with arrays, buses and hidden IDs."""
    same(
        pair,
        [
            ("/g_new", 99, 0, 0, 100, 0, 99, 101, 1, 100, 102, 1, 99),
            ("/s_new", "tone", 1000, 0, 101, "freq", 0.1, "pan", [3.0, "c2", "a1"]),
            ("/s_new", "tone.low", 1001, 1, 101),
            ("/s_new", "bare", -1, 1, 101),
            ("/s_new", "tone", 1002, 1, 100, "freq", 1e-7, "amp", 123456.789),
            ("/s_new", "bare", 1003, 1, 99),
            ("/n_map", 1002, "pan", 7),
        ],
    )


@pytest.mark.parametrize("controls", [0, 1])
@pytest.mark.parametrize("group", [0, 99, 100, 101, 102, 1000, MISSING])
def test_trees(pair: Pair, group: int, controls: int) -> None:
    reset(pair)
    build_tree(pair)
    same(pair, [("/g_queryTree", group, controls)], [("/g_dumpTree", group, controls)])


@pytest.mark.parametrize("action", range(16))
def test_done_actions(pair: Pair, action: int) -> None:
    """What clients hear when a synth ends and does something to the nodes around it."""
    reset(pair)
    build_tree(pair)
    # Pausing and waking are only news when they change something.
    paused = [("/n_run", 102, 0)] if action == 15 else []
    same(pair, [*paused, ("/s_new", "ending", 1004, 2, 102, "action", action)])
    time.sleep(0.02)
    same(pair, [("/g_queryTree", 0, 0)])


@pytest.mark.parametrize(
    "command",
    [
        ("/b_alloc", 0, 8, 1, message_bytes("/b_query", 0)),
        ("/b_alloc", 0, 8, 1, message_bytes("/b_free", 0, message_bytes("/b_alloc", 0, 4))),
        ("/b_alloc", 0, 8, 1, message_bytes("/b_alloc", 1, 4, 1, message_bytes("/sync", 9))),
        ("/b_alloc", 0, 8, 1, message_bytes("/nonsense")),
        ("/b_alloc", 0, 8, 1, message_bytes("/n_free", MISSING)),
        ("/b_alloc", 0, 8, 1, b""),
        ("/b_free", 0, message_bytes("/b_query", 0)),
        ("/b_zero", 0, message_bytes("/b_query", 0)),
        ("/d_recv", DEFINITIONS, message_bytes("/s_new", "tone", 1000, 0, 0)),
        ("/d_load", "/nowhere/tone.scsyndef", message_bytes("/c_get", 0)),
        ("/d_loadDir", "/nowhere", message_bytes("/c_get", 0)),
        ("/b_gen", 0, "nothing", 1.0),
    ],
    ids=lambda command: " ".join(str(part)[:20] for part in command),
)
def test_jobs(pair: Pair, command: Message) -> None:
    """Commands that a server carries out in its own time, with what comes after them."""
    reset(pair)
    same(pair, [command], [("/b_query", 0, 1)])


def test_definitions_from_files(pair: Pair, tmp_path: Path) -> None:
    (tmp_path / "one.scsyndef").write_bytes(DEFINITIONS)
    (tmp_path / "other.txt").write_text("not a definition")
    done = message_bytes("/s_new", "tone", 1000, 0, 0)
    for command in ("/d_load", str(tmp_path / "one.scsyndef")), ("/d_loadDir", str(tmp_path)):
        reset(pair)
        same(pair, [FORGET], [("/status",)], [(*command, done)], [("/status",)])


def test_removing_definitions(pair: Pair) -> None:
    """Clients hear that a definition has gone once its last synth has ended."""
    reset(pair)
    same(
        pair,
        [("/s_new", "tone", 1000, 0, 0), ("/s_new", "tone.low", 1001, 0, 0)],
        [("/d_free", "tone")],
        [("/n_free", 1001)],
        [("/n_free", 1000)],
        [("/s_new", "tone", 1002, 0, 0)],
    )


ONE_OF_EACH: list[Message] = [
    ("/s_new", name, 1000 + i, 0, 0) for i, name in enumerate(["tone", "tone.low", "bare"])
]


@pytest.mark.parametrize(
    "names",
    [
        "tone",
        "tone.low",
        "tone tone",
        "tone.low tone",
        "tone tone.low",
        "bare unknown",
        "tone.loud",
    ],
)
def test_freeing_variants(pair: Pair, names: str) -> None:
    """A definition takes its variants with it, and a variant can go by itself."""
    reset(pair)
    together(pair, ("/d_free", *names.split()), *ONE_OF_EACH)
    same(
        pair,
        [("/status",)],
        [("/g_freeAll", 0)],
        ONE_OF_EACH,
        [("/g_freeAll", 0)],
        [("/d_recv", DEFINITIONS)],
        [("/status",)],
        ONE_OF_EACH,
    )


@pytest.mark.parametrize("is_new", [True, False])
def test_freeing_a_definition_as_another_arrives(pair: Pair, is_new: bool) -> None:
    """The one that goes is the one that the server had at that moment."""
    reset(pair)
    if is_new:
        same(pair, [("/d_free", "tone")])
    together(pair, ("/d_recv", DEFINITIONS), ("/d_free", "tone"))
    same(pair, ONE_OF_EACH, [("/status",)])


def test_freed_definitions_stay_away(pair: Pair) -> None:
    """The list of definitions that brings in a new one was made before the other was
    freed."""
    reset(pair)
    then = message_bytes("/s_new", "tone", 1000, 0, 0)
    heard = together(pair, ("/d_recv", OTHER, then), ("/d_free", "tone"))
    assert ("/fail", "/s_new", "SynthDef not found") in heard
    same(pair, [("/s_new", "other", 1001, 0, 0)], [("/d_free", "other")])


def test_members(pair: Pair) -> None:
    """Which clients hear about nodes, and by what ID the server knows them."""
    reset(pair)
    extra = [(theirs.another(), ours.another()) for theirs, ours in [pair] * 3]
    a, b, c = extra
    same(a, [("/notify", 1)], [("/notify", 1)], [("/g_new", 100, 0, 0)])
    same(b, [("/notify", 1, 9)], [("/notify", 0)], [("/notify", 0)], [("/notify", 1, 0)])
    same(c, [("/notify", 1, 500)], [("/n_query", 100)], [("/notify",)], [("/n_query", 100)])
    same(a, [("/notify", 0)])
    same(b, [("/notify", 0)])


def test_errors_turned_off(pair: Pair) -> None:
    reset(pair)
    wrong: Message = ("/n_free", MISSING)
    same(pair, [("/error", 0), wrong], [wrong], [("/error", 1), wrong])
    for messages in (
        [("/error", -1), wrong, ("/c_get", 1)],
        [("/error", -1), wrong, ("/error", -2), wrong],
    ):
        for engine in pair:
            engine.send_bundle(None, *messages, wrong)
        same(pair, [wrong])


def test_messages_as_text(pair: Pair) -> None:
    reset(pair)
    same(
        pair,
        [("/dumpOSC", 1)],
        [
            ("/c_set", 1, 2.5),
            ("/c_get",),
            ("/n_set", 0, "freq", [1e-7, "c1", 2], 123456789.0, b"abc"),
        ],
    )
    for engine in pair:
        engine.send_bundle(None, ("/c_set", 1, 1), ("/c_get", 1))
    same(pair, [("/dumpOSC", 0)])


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
    # JACK can still skip a period, and then everything after that is out of place.
    for _ in range(4):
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


def test_quitting(jack: str, tmp_path: Path) -> None:
    with both(jack, tmp_path) as engines:
        for engine in engines:
            engine.ask(("/notify", 1), ("/d_recv", DEFINITIONS))
            engine.ask(
                ("/g_new", 100, 0, 0),
                ("/s_new", "tone", 1000, 0, 100),
                ("/s_new", "bare", 1001, 1, 0),
            )
        theirs, ours = (sort_out(engine.quit()) for engine in engines)
        assert ours == theirs
        assert [engine.process.returncode for engine in engines] == [0, 0]


# Where sccinch differs from scsynth on purpose, as listed in the README.


@pytest.fixture
def ours(pair: Pair) -> Engine:
    reset(pair)
    return pair[1]


def test_trees_while_nothing_runs(ours: Engine) -> None:
    ours.ask(("/n_run", 0, 0), ("/g_new", 100, 0, 0))
    ours.ask(("/g_dumpTree", 0, 0), ("/g_dumpTree", 100, 0))
    assert ours.printed() == "NODE TREE Group 0\n   100 group\nNODE TREE Group 100\n"


def test_replaced_nodes_end(ours: Engine) -> None:
    ours.ask(("/s_new", "tone", 1000, 0, 0))
    heard = ours.ask(("/s_new", "tone", 1001, 4, 1000))
    assert [reply[:2] for reply in heard] == [("/n_end", 1000), ("/n_go", 1001)]


def test_each_node_moves(ours: Engine) -> None:
    ours.ask(("/g_new", 100, 1, 0, 101, 1, 0, 102, 1, 0))
    heard = ours.ask(("/n_order", 0, 0, 102, 101, 100))
    assert [reply[:2] for reply in heard] == [("/n_move", n) for n in (102, 101, 100)]


def test_forgetting_all_definitions(ours: Engine) -> None:
    """The synths that are playing carry on."""
    ours.ask(("/s_new", "tone", 1000, 0, 0, "amp", 0.5), ("/s_new", "bare", 1001, 0, 0))
    ours.ask(("/d_freeAll",))
    assert ours.ask(("/s_get", 1000, "amp")) == [("/n_set", 1000, "amp", 0.5)]
    assert ours.ask(("/s_new", "tone", 1002, 0, 0)) == [("/fail", "/s_new", "SynthDef not found")]
    ours.ask(("/d_recv", DEFINITIONS))
    heard = ours.ask(("/n_free", 1000), ("/s_new", "tone", 1000, 0, 0))
    assert [reply[:2] for reply in heard] == [("/n_end", 1000), ("/n_go", 1000)]


def test_forgetting_all_definitions_as_another_arrives(ours: Engine) -> None:
    then = message_bytes("/s_new", "tone", 1000, 0, 0)
    ours.send_bundle(None, ("/d_recv", OTHER, then), ("/d_freeAll",))
    missing = ("/fail", "/s_new", "SynthDef not found")
    assert ours.replies() == [missing, ("/done", "/d_recv")]
    assert ours.ask(("/s_new", "tone", 1001, 0, 0)) == [missing]
    assert ours.ask(("/s_new", "other", 1002, 0, 0)) == [("/n_go", 1002, 0, -1, -1, 0)]
    ours.ask(("/d_free", "other"))


def test_bundle_inside_a_bundle(ours: Engine) -> None:
    first, second, third = (message_bytes("/c_set", bus, float(bus)) for bus in (1, 2, 3))
    ours.socket.send(bundle(0.0, [first, bundle(0.0, [second]), third]))
    assert ours.ask(("/c_getn", 1, 3)) == [("/c_setn", 1, 3, 1.0, 2.0, 3.0)]


def test_buffer_that_is_too_big(ours: Engine) -> None:
    heard = ours.ask(("/b_alloc", 0, 2**31 - 1, 2**20))
    assert heard == [("/fail", "/b_alloc", "memory allocation failed")]


def test_fewer_than_no_controls(ours: Engine) -> None:
    ours.ask(("/s_new", "tone", 1000, 0, 0))
    assert ours.ask(("/s_getn", 1000, 0, -1)) == [("/fail", "/s_getn", "index out of range")]
