"""What the live servers print, compared with scsynth."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from sc.live import Engine
from sc.osc import Double
from sc.pair import Pair, quiet_definition, reset, same
from sc.synthdef import synthdef_file

# The servers take a while to start, so one process runs all of these.
pytestmark = pytest.mark.xdist_group("text")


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


WIDE = synthdef_file([quiet_definition("wide", values=[0.0] * 32)])

singles = st.floats(width=32)
doubles = st.floats().map(Double)


@given(st.lists(singles, min_size=32, max_size=32), st.lists(doubles, max_size=32))
def test_numbers_as_text(
    pair: Pair, given_singles: list[float], given_doubles: list[Double]
) -> None:
    reset(pair)
    same(
        pair,
        [("/d_recv", WIDE)],
        [("/s_new", "wide", 1000, 0, 0), ("/n_setn", 1000, 0, 32, *given_singles)],
        [("/g_dumpTree", 0, 1)],
        [("/dumpOSC", 1)],
        [("/clearSched", *given_singles, *given_doubles)],
        [("/dumpOSC", 0)],
    )


# Where sccinch differs from scsynth on purpose, as listed in the README.


def test_trees_while_nothing_runs(ours: Engine) -> None:
    ours.ask(("/n_run", 0, 0), ("/g_new", 100, 0, 0))
    ours.ask(("/g_dumpTree", 0, 0), ("/g_dumpTree", 100, 0))
    assert ours.printed() == "NODE TREE Group 0\n   100 group\nNODE TREE Group 100\n"
