"""Definitions from files, compared with scsynth."""

from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from sc.live import Engine, all_replies
from sc.osc import Message
from sc.osc import message as message_bytes
from sc.pair import DEFINITIONS, FORGET, OTHER, Pair, quiet_definition, reset, same
from sc.synthdef import synthdef_file

# The servers take a while to start, so one process runs all of these.
pytestmark = pytest.mark.xdist_group("files")


def test_definitions_from_files(pair: Pair, tmp_path: Path) -> None:
    (tmp_path / "one.scsyndef").write_bytes(DEFINITIONS)
    (tmp_path / "other.txt").write_text("not a definition")
    done = message_bytes("/s_new", "tone", 1000, 0, 0)
    for command in ("/d_load", str(tmp_path / "one.scsyndef")), ("/d_loadDir", str(tmp_path)):
        reset(pair)
        same(pair, [FORGET], [("/status",)], [(*command, done)], [("/status",)])


# Each file has a definition with the same name as its path.
FILES = [
    *("a", "ab", "b", "B", "ba", "a-b", "a]", "[a]", "[!a]", "*", "a b", ".a", "\\a", "^"),
    *("in/a", "in/ab", "in/deep/b", "inn/a", ".in/a", "in.scsyndef/a", "[in]/b"),
]


@pytest.fixture(scope="session")
def folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Files of definitions, and others that servers have to pass over."""
    root = tmp_path_factory.mktemp("definitions")
    for name in FILES:
        file = root / f"{name}.scsyndef"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(synthdef_file([quiet_definition(name)]))
    (root / "a.txt").write_bytes(synthdef_file([quiet_definition("text")]))
    (root / "nonsense.scsyndef").write_text("not a definition")
    (root / "none.scsyndef").write_bytes(synthdef_file([]))
    (root / "empty").mkdir()
    (root / "link").symlink_to(root / "in")
    unusable = [
        quiet_definition("good"),
        quiet_definition("bad", "Unknown"),
        quiet_definition("fine"),
    ]
    (root / "bad.scsyndef").write_bytes(synthdef_file(unusable))
    return root


def loaded(pair: Pair, command: Message) -> list[tuple[list[Message], list[str]]]:
    """What each server says to a command, and which definitions it has afterwards."""
    names = [*FILES, "text", "good", "bad", "fine"]

    def ask(*messages: Message) -> list[list[Message]]:
        for engine in pair:
            engine.send(*messages)
        return all_replies(*pair)

    # scsynth reads the files of a folder in no particular order.
    said = [sorted(replies, key=str) for replies in ask(command)]
    made = ask(*(("/s_new", name, 1000 + i, 0, 0) for i, name in enumerate(names)))
    started = [{reply[1] for reply in replies if reply[0] == "/n_go"} for replies in made]
    found = [[name for i, name in enumerate(names) if 1000 + i in ids] for ids in started]
    ask(("/g_freeAll", 0), ("/d_free", *names))
    # They explain differently what is wrong with a file.
    for engine in pair:
        engine.printed()
    return list(zip(said, found, strict=True))


pieces = st.sampled_from(["a", "b", "*", "?", "[", "]", "!", "^", "-", "\\", "/", "in", ".", " "])


@given(st.lists(pieces, max_size=7).map("".join))
@example("a")
@example("*")
@example("*/*")
@example("[ab]*")
@example("[!a]")
@example("[]a]")
@example("in/deep/../a")
@example("in\\/\\a")
@example(".*/a")
@example("nonsense")
@example("none")
@example("bad")
def test_patterns(pair: Pair, folder: Path, pattern: str) -> None:
    """A path can be a pattern for the names of files."""
    reset(pair)
    theirs, ours = loaded(pair, ("/d_load", f"{folder}/{pattern}.scsyndef"))
    assert ours == theirs


@pytest.mark.parametrize(
    "path", ["", "/", "/in", "/link", "/.in", "/empty", "/a.txt", "/none", "/i*"]
)
def test_folders(pair: Pair, folder: Path, path: str) -> None:
    """Definitions come from every folder inside the one that was named."""
    reset(pair)
    theirs, ours = loaded(pair, ("/d_loadDir", f"{folder}{path}"))
    assert ours == theirs


def test_unusable_definition_among_others(pair: Pair, folder: Path) -> None:
    reset(pair)
    theirs, ours = loaded(pair, ("/d_recv", (folder / "bad.scsyndef").read_bytes()))
    assert ours == theirs


# Where sccinch differs from scsynth on purpose, as listed in the README.


def test_folder_with_a_broken_link(ours: Engine, tmp_path: Path) -> None:
    (tmp_path / "other.scsyndef").write_bytes(OTHER)
    (tmp_path / "gone").symlink_to(tmp_path / "nowhere")
    (tmp_path / "gone.scsyndef").symlink_to(tmp_path / "nowhere")
    assert ours.ask(("/d_loadDir", str(tmp_path))) == [("/done", "/d_loadDir")]
    assert ours.ask(("/s_new", "other", 1000, 0, 0)) == [("/n_go", 1000, 0, -1, -1, 0)]
    ours.ask(("/d_free", "other"))
