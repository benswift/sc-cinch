"""The option -P, which keeps clients to the files in one folder."""

from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from sc.live import both
from sc.pair import Pair, loaded, quiet_definition, reset, same
from sc.synthdef import synthdef_file
from sc.wav import write_wav

# The servers take a while to start, so one process runs all of these.
pytestmark = pytest.mark.xdist_group("files")

INSIDE = ["in", "in/sub", "in/..x"]
OUTSIDE = ["other", "in-side", "."]


@pytest.fixture(scope="module")
def top(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Folders that each have a sound and a definition. The sound has the folder's number
    in it, and the definition has the folder's name."""
    top = tmp_path_factory.mktemp("places")
    for number, name in enumerate(INSIDE + OUTSIDE, 1):
        (top / name).mkdir(parents=True, exist_ok=True)
        write_wav(top / name / "a.wav", np.full((1, 1), number, np.float32), 48000)
        (top / name / "a.scsyndef").write_bytes(synthdef_file([quiet_definition(name)]))
    return top


@pytest.fixture(scope="module")
def kept(jack: str, top: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Pair]:
    """Servers whose clients are kept to the folder `in`."""
    with both(jack, tmp_path_factory.mktemp("kept"), "-P", str(top / "in")) as engines:
        for engine in engines:
            engine.ask(("/notify", 1))
        yield engines


def paths(*more: str) -> st.SearchStrategy[str]:
    """Where `TOP` stands for the folder that has all of them."""
    steps = st.sampled_from(["", ".", "..", "...", "..x", "in", "sub", "other", "a.wav", *more])
    start = st.sampled_from(["", "/", "TOP/", "TOP/in/", "TOP/in/../"])
    return st.builds("{}{}".format, start, st.lists(steps, max_size=5).map("/".join))


@given(paths())
@example("TOP/../in/a.wav")
@example("TOP/in/../a.wav")
@example("..//a.wav")
def test_paths(kept: Pair, top: Path, path: str) -> None:
    assume(path and path.split("/")[-1] != "..")
    reset(kept)
    path = path.replace("TOP", str(top))
    same(kept, [("/b_alloc", 0, 1, 1)], [("/b_read", 0, path)], [("/b_get", 0, 0)])
    for command in ("/d_load", f"{path}/a.scsyndef"), ("/d_loadDir", path):
        theirs, ours = loaded(kept, command, INSIDE + OUTSIDE)
        assert ours == theirs


def test_definitions_at_the_start(
    jack: str, top: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The option is about clients. Definitions in the usual folders still load."""
    monkeypatch.setenv("SC_SYNTHDEF_PATH", str(top / "other"))
    with both(jack, tmp_path, "-P", str(top / "in"), "-D", "1") as pair:
        for engine in pair:
            engine.ask(("/notify", 1))
        for _, found in loaded(pair, ("/status",), INSIDE + OUTSIDE):
            assert found == ["other"]


# Where sccinch differs from scsynth on purpose, as listed in the README.


@given(paths("in-side", ".*", ".?", "[.].", "\\.."))
@example("TOP/in-side")
@example("TOP/in/.*/other")
@example("")
def test_no_way_out(kept: Pair, top: Path, path: str) -> None:
    ours = kept[1]
    reset(kept)
    path = path.replace("TOP", str(top))
    ours.ask(("/b_alloc", 0, 1, 1))
    ours.ask(("/b_read", 0, f"{path}/a.wav"))
    [heard] = ours.ask(("/b_get", 0, 0))
    assert heard[3] in range(len(INSIDE) + 1)
    for command in ("/d_load", f"{path}/*.scsyndef"), ("/d_loadDir", path):
        [(_, found)] = loaded([ours], command, INSIDE + OUTSIDE)
        assert not set(found) & set(OUTSIDE)
    ours.ask(("/b_write", 0, f"{path}/new.wav", "wav", "float"))
    for name in INSIDE:
        (top / name / "new.wav").unlink(missing_ok=True)
    assert not list(top.rglob("new.wav"))


@pytest.mark.parametrize("path", ["", "..", "TOP/in/.."])
def test_path_with_nothing_at_the_end(kept: Pair, top: Path, path: str) -> None:
    """scsynth can put the end of an earlier path there."""
    for before in "missing", f"{top}/in/sub":
        kept[1].ask(("/d_loadDir", before))
        [(_, found)] = loaded(kept[1:], ("/d_loadDir", path.replace("TOP", str(top))), INSIDE)
        assert found == INSIDE
