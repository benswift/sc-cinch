"""The server with live audio, compared with scsynth.

Both run at the same time, on a sound card that isn't real, and get the same
messages. They have to send the same replies and print the same things.
"""

import time
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from sc.live import ANSWER_TIME, Engine, both
from sc.osc import Arg, Message, bundle
from sc.osc import message as message_bytes
from sc.pair import (
    DEFINITIONS,
    GROUPS,
    MISSING,
    NODES,
    OTHER,
    Pair,
    reset,
    same,
    sort_out,
    together,
)
from sc.synthdef import SynthDef, synthdef_file

# The servers take a while to start, so one process runs all of these.
pytestmark = pytest.mark.xdist_group("live")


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
    message("/u_cmd", anything, st.sampled_from([0, 1, -1, 99]), st.just("missing")),
    message("/cmd", st.sampled_from(["show", "missing"]), values),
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


# Jobs that can have a completion message.
parents = st.one_of(
    message("/b_alloc", buffers, st.sampled_from([8, 30_000]), st.just(1)),
    message("/b_free", buffers),
    message("/b_zero", buffers),
    st.just(("/d_recv", OTHER)),
    st.just(("/d_load", "/nowhere/tone.scsyndef")),
    st.just(("/d_loadDir", "/nowhere")),
    # From the plugin in tests/native/commands.cpp. The first number says which of its stages
    # are to go on.
    message(
        "/cmd", st.just("relay"), st.just("a"), st.integers(0, 7), st.integers(0, 7), st.just(0)
    ),
)
# The numbers are below those that the tests use to find out when a server has finished.
mixes = st.recursive(
    st.one_of(
        parents,
        message("/sync", st.integers(-99, -1)),
        message("/b_gen", buffers, st.sampled_from(["sine1", "unknown"]), st.just(2), values),
        message("/d_free", st.sampled_from(["tone", "tone.low", "bare"])),
    ),
    lambda inner: st.tuples(parents, inner).map(lambda two: (*two[0], message_bytes(*two[1]))),
    max_leaves=3,
)


@given(st.lists(mixes, min_size=1, max_size=5))
def test_jobs_in_jobs(pair: Pair, script: list[Message]) -> None:
    """Every reply about a job comes in its turn, and so do those about the jobs in
    completion messages. The order would vary if these were sent one by one, since an
    audio block can start between two of them."""
    reset(pair)
    together(pair, *script)


def test_sync_waits_for_a_job_in_a_job(pair: Pair) -> None:
    """After one /sync, a client can use what a completion message put in a buffer."""
    reset(pair)
    frames = 4_000_000
    fill = message_bytes("/b_gen", 0, "sine1", 0, 1.0)
    for engine in pair:
        engine.send(("/b_alloc", 0, frames, 1, fill))
        engine.sync()
        engine.until_synced()
        heard = engine.ask(("/b_get", 0, frames // 4))
        assert [reply for reply in heard if reply[0] == "/b_set"] == [
            ("/b_set", 0, frames // 4, 1.0)
        ]
    same(pair, [("/b_free", 0)])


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
        (
            "/b_alloc",
            0,
            8,
            1,
            message_bytes("/b_alloc", 1, 1_000_000, 1, message_bytes("/sync", 9)),
        ),
        ("/b_alloc", 0, 8, 1, message_bytes("/sync", 9)),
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


@pytest.mark.parametrize("frames", [8, 100_000])
def test_tiny_numbers_in_a_buffer(pair: Pair, frames: int) -> None:
    """They count as zero, whichever thread fills the buffer."""
    reset(pair)
    fill: Message = ("/b_gen", 0, "sine1", 0, 1e-40)
    same(pair, [("/b_alloc", 0, frames, 1)], [fill], [("/b_getn", 0, 0, 8)])


def test_slow_jobs(pair: Pair) -> None:
    """A command doesn't wait for a job that is going on."""
    reset(pair)
    same(pair, [("/b_alloc", 0, 20_000_000, 1)])
    for engine in pair:
        engine.send(("/b_gen", 0, "sine1", 7, 1.0, 0.5, 0.3))
        time.sleep(0.02)
        engine.send(("/g_new", 100, 0, 0))
        assert [reply[0] for reply in engine.replies()] == ["/n_go", "/done"]
    same(pair, [("/b_get", 0, 5_000_000, 19_999_999)], [("/b_free", 0)])


def test_transforms(pair: Pair) -> None:
    """A unit asks for these on the audio thread, which has no time to plan them."""
    reset(pair)
    d = SynthDef("spectral")
    buffer = d.ir("LocalBuf", 1.0, 1024.0, d.ir("MaxLocalBufs", 1.0))
    chain = d.kr("FFT", buffer, d.ar("LFSaw", 700.0, 0.0), 0.5, 0.0, 1.0, 0.0)
    back = d.ar("IFFT", d.kr("PV_MagAbove", chain, 3.0), 0.0, 0.0)
    d.ar("RecordBuf", 0.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 2.0, back)
    same(pair, [("/b_alloc", 0, 4096, 1)], [("/d_recv", d.encode())])
    for engine in pair:
        engine.send(("/s_new", "spectral", 1000, 0, 0))
        end = time.monotonic() + ANSWER_TIME
        while not any(reply[:2] == ("/n_end", 1000) for reply in engine.receive(0.02)):
            assert time.monotonic() < end, f"{engine.name} is still recording"
    [(_, _, _, _, *samples)] = same(pair, [("/b_getn", 0, 0, 4096)])
    assert any(samples)


def test_controls_with_the_same_name(pair: Pair) -> None:
    """The name stands for the first of them."""
    reset(pair)
    controls = {name: float(i) for i, name in enumerate(["aa", "freq", "bb", "fre2", "aa_2"])}
    file = synthdef_file([SynthDef("twins", **controls)])
    file = file.replace(b"\x04fre2", b"\x04freq").replace(b"\x04aa_2", b"\x04freq")
    same(
        pair,
        [("/d_recv", file)],
        [("/s_new", "twins", 1000, 0, 0, "freq", 9.0, "bb", 8.0)],
        [("/s_get", 1000, "freq"), ("/s_getn", 1000, 0, 5), ("/g_queryTree", 0, 1)],
    )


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
    # These are reported all the same.
    always: list[Message] = [("/nothing",), ("/s_new", "none", 1000, 0, 0), ("/d_load", "/none")]
    always += [("/d_loadDir", "/none"), ("/notify", 1)]
    same(pair, [("/error", 0), wrong], [wrong, *always], [("/error", 1), wrong])
    for messages in (
        [("/error", -1), wrong, ("/c_get", 1), *always],
        [("/error", -1), wrong, ("/error", -2), wrong],
    ):
        for engine in pair:
            engine.send_bundle(None, *messages, wrong)
        same(pair, [wrong])


@pytest.mark.parametrize(
    "jobs",
    [
        [],
        [
            ("/b_alloc", 0, 2_000_000, 1),
            ("/b_gen", 0, "sine1", 7, 1.0),
            ("/sync", 5),
            ("/b_zero", 0),
        ],
    ],
)
def test_quitting(jack: str, tmp_path: Path, jobs: list[Message]) -> None:
    """The jobs that were sent before are done first."""
    with both(jack, tmp_path) as engines:
        for engine in engines:
            engine.ask(("/notify", 1), ("/d_recv", DEFINITIONS))
            engine.ask(
                ("/g_new", 100, 0, 0),
                ("/s_new", "tone", 1000, 0, 100),
                ("/s_new", "bare", 1001, 1, 0),
            )
        theirs, ours = (sort_out(engine.quit(*jobs)) for engine in engines)
        assert ours == theirs
        assert [engine.process.returncode for engine in engines] == [0, 0]


# Where sccinch differs from scsynth on purpose, as listed in the README.


@pytest.mark.parametrize("is_first", [True, False])
def test_definition_named_like_a_variant(pair: Pair, is_first: bool) -> None:
    """The definition is the one to play. In sccinch the variant is still there after it."""
    reset(pair)
    other = synthdef_file([SynthDef("tone.low", freq=3.0)])
    ask: list[Message] = [("/s_new", "tone.low", 1000, 0, 0), ("/s_get", 1000, "freq")]
    for engine in pair:
        for file in [other, DEFINITIONS] if is_first else [DEFINITIONS, other]:
            engine.ask(("/d_recv", file))
        assert ("/n_set", 1000, "freq", 3.0) in engine.ask(*ask)
        engine.ask(("/n_free", 1000), ("/d_free", "tone.low"))
    assert ("/n_set", 1000, "freq", 110.0) in pair[1].ask(*ask)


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


def test_memory_of_a_big_buffer(ours: Engine) -> None:
    """It goes back to the system when the buffer is freed or gets a new size."""

    def used() -> int:
        return int(Path(f"/proc/{ours.process.pid}/statm").read_text().split()[1]) * 4096

    before = used()
    for last in ("/b_free", 0), ("/b_alloc", 0, 8, 1):
        ours.ask(("/b_alloc", 0, 20_000_000, 1))
        assert used() - before > 70_000_000
        # The memory goes in a job of its own, after this one.
        ours.ask(last)
        ours.ask(("/b_alloc", 1, 8, 1))
        assert used() - before < 10_000_000


def test_buffer_that_is_too_big(ours: Engine) -> None:
    heard = ours.ask(("/b_alloc", 0, 2**31 - 1, 2**20))
    assert heard == [("/fail", "/b_alloc", "memory allocation failed")]


def test_fewer_than_no_controls(ours: Engine) -> None:
    ours.ask(("/s_new", "tone", 1000, 0, 0))
    assert ours.ask(("/s_getn", 1000, 0, -1)) == [("/fail", "/s_getn", "index out of range")]
