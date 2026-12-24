"""Definitions from files, compared with scsynth."""

from pathlib import Path

import pytest

from sc.osc import message as message_bytes
from sc.pair import DEFINITIONS, FORGET, Pair, reset, same

# The servers take a while to start, so one process runs all of these.
pytestmark = pytest.mark.xdist_group("files")


def test_definitions_from_files(pair: Pair, tmp_path: Path) -> None:
    (tmp_path / "one.scsyndef").write_bytes(DEFINITIONS)
    (tmp_path / "other.txt").write_text("not a definition")
    done = message_bytes("/s_new", "tone", 1000, 0, 0)
    for command in ("/d_load", str(tmp_path / "one.scsyndef")), ("/d_loadDir", str(tmp_path)):
        reset(pair)
        same(pair, [FORGET], [("/status",)], [(*command, done)], [("/status",)])
