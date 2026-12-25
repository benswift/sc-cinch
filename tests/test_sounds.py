"""Sound files that buffers come from and go to, compared with scsynth."""

import re
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st
from numpy.typing import NDArray

from sc.compare import same as same_render
from sc.live import Engine, both, running
from sc.osc import Arg, Message, Score
from sc.osc import message as message_bytes
from sc.pair import Pair, reset, same
from sc.render import INSPECT, SCCINCH, read_wav
from sc.synthdef import AR, SynthDef, synthdef_file
from sc.wav import write_wav

# The servers take a while to start, so one process runs these and test_files.py.
pytestmark = pytest.mark.xdist_group("files")


def counting(frames: int, channels: int) -> NDArray[np.float32]:
    """Samples that say where they come from: 0.13 is from frame 1 of channel 3."""
    frame, channel = np.mgrid[:frames, :channels]
    return ((frame * 10 + channel) / 100).astype(np.float32)


SOUNDS = {"mono.wav": (10, 1), "stereo.wav": (8, 2), "three.wav": (9, 3), "none.wav": (0, 1)}


@pytest.fixture(scope="session")
def sounds(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("sounds")
    for name, (frames, channels) in SOUNDS.items():
        write_wav(folder / name, counting(frames, channels), 48000)
    write_wav(folder / "slow.wav", counting(10, 1), 22050)
    (folder / "text.wav").write_text("not a sound")
    return folder


type Shape = tuple[int, int]
"""How many frames and channels there are."""


@st.composite
def commands(draw: st.DrawFn, folder: Path, shapes: list[Shape]) -> Message:
    """A command for one of the buffers, which have these shapes now. It isn't one of those
    that scsynth can't cope with, which are in the README."""
    buffer = draw(st.integers(0, len(shapes) - 1))
    frames, channels = shapes[buffer]
    small = st.integers(-2, 12)
    flag = st.integers(0, 1)
    name = draw(st.sampled_from([*SOUNDS, "text.wav", "missing.wav"]))
    path = str(folder / name)
    length, width = SOUNDS.get(name, (0, 0))
    choices = st.integers(0, width)
    plain: list[Callable[[], Message]] = [
        lambda: ("/b_alloc", buffer, draw(st.integers(1, 12)), draw(st.integers(1, 3))),
        lambda: ("/b_free", buffer),
        lambda: ("/b_close", buffer),
        lambda: ("/b_zero", buffer),
    ]
    if length or not width:
        start = st.integers(-1, max(length - 1, 0))
        plain += 2 * [
            lambda: ("/b_allocRead", buffer, path, draw(start), draw(small)),
            lambda: (
                *("/b_allocReadChannel", buffer, path, draw(start), draw(small)),
                *draw(st.lists(choices, max_size=4)),
            ),
        ]
    if frames:
        place = st.integers(0, frames - 1)
        formats = st.sampled_from([
            ("wav", "float"), ("aiff", "int16"), ("WAV", "int24"), ("raw", "float"),
            ("caf", "alaw"), ("next", "double"), ("flac", "int16"),
        ])  # fmt: skip
        plain += 2 * [
            lambda: ("/b_read", buffer, path, draw(small), draw(small), draw(place), draw(flag)),
            lambda: (
                *(
                    "/b_readChannel",
                    buffer,
                    path,
                    draw(small),
                    draw(small),
                    draw(place),
                    draw(flag),
                ),
                *draw(st.lists(choices, min_size=channels, max_size=channels)),
            ),
            lambda: (
                *("/b_write", buffer, "out", *draw(formats)),
                *(draw(small), draw(st.integers(0, 12)), draw(flag)),
            ),
        ]
    return draw(st.sampled_from(plain))()


def contents(pair: Pair, count: int) -> list[Shape]:
    """Require the first buffers to be the same, and return their shapes."""
    shapes: list[Shape] = []
    for reply in same(pair, [("/b_query", *range(count))]):
        frames, channels = reply[2:4]
        assert isinstance(frames, int) and isinstance(channels, int)
        shapes.append((frames, channels))
    same(pair, [("/b_getn", i, 0, a * b) for i, (a, b) in enumerate(shapes) if a])
    return shapes


def written(engine: Engine) -> dict[str, bytes]:
    """The files that a server has written. Some have the time in them."""
    files = {file.name: file.read_bytes() for file in engine.folder.iterdir()}
    return {name: re.sub(rb"(?s)(PEAK.{8}).{4}", rb"\1", data) for name, data in files.items()}


def open_files(engine: Engine, *folders: Path) -> list[str]:
    links = Path(f"/proc/{engine.process.pid}/fd").iterdir()
    paths = [link.readlink() for link in links if link.is_symlink()]
    return sorted(path.name for path in paths if path.parent in (*folders, engine.folder))


@given(st.data())
def test_commands_for_sounds(pair: Pair, sounds: Path, data: st.DataObject) -> None:
    """What is in the buffers and the files, and which files are open."""
    reset(pair)
    for engine in pair:
        (engine.folder / "out").unlink(missing_ok=True)
    shapes = contents(pair, 2)
    for _ in range(data.draw(st.integers(1, 5))):
        same(pair, [data.draw(commands(sounds, shapes))])
        shapes = contents(pair, 2)
        theirs, ours = pair
        assert open_files(ours, sounds) == open_files(theirs, sounds)
        assert written(ours) == written(theirs)


def test_sample_rates(pair: Pair, sounds: Path) -> None:
    """A buffer has the rate of the file that was read last, whether or not there was
    anything to read."""
    reset(pair)
    slow, query = str(sounds / "slow.wav"), ("/b_query", 0)
    write: Message = ("/b_write", 0, "out", "wav", "float")
    heard = same(pair, [("/b_allocRead", 0, slow)], [query], [("/b_zero", 0)], [write], [query])
    assert heard.count(("/b_info", 0, 10, 1, 22050)) == 2
    assert written(pair[1]) == written(pair[0])
    same(pair, [("/b_alloc", 0, 5, 1)], [query])
    for start in 0, 10:
        same(pair, [("/b_alloc", 0, 5, 1)], [("/b_read", 0, slow, start)], [query])


@pytest.mark.parametrize("samples", ["int8", "uint8", "int16", "int24", "int32", "float", "double"])
def test_loud_samples(pair: Pair, samples: str) -> None:
    """Those beyond 1 and -1 are clipped if the file has integers."""
    reset(pair)
    loud = [0.0, 0.1, 0.9, 1.0, 1.0001, 1.5, 40000.0, -0.9, -1.0, -1.0001, -2.0, 1e-5]
    fill = message_bytes("/b_setn", 0, 0, len(loud), *loud)
    same(pair, [("/b_alloc", 0, len(loud), 1, fill)], [("/b_write", 0, "out", "aiff", samples)])
    assert written(pair[1]) == written(pair[0])


def test_writing_to_an_open_file(pair: Pair) -> None:
    """The same path twice, in one buffer or in two."""
    for buffer, frames, more in (0, 3, 5), (0, 5, 3), (1, 3, 5), (1, 5, 3):
        for stays in 0, 1:
            reset(pair)
            write: Message = ("/b_write", 0, "out", "wav", "float", frames, 0, 1)
            again: Message = ("/b_write", buffer, "out", "wav", "float", more, 0, stays)
            same(pair, [("/b_alloc", i, 9, 1) for i in range(2)], [write], [again])
            assert written(pair[1]) == written(pair[0])
            same(pair, [("/b_close", 0)], [("/b_close", 1)])
            assert written(pair[1]) == written(pair[0])


def test_replies(pair: Pair, sounds: Path) -> None:
    """Completion messages, and failures that a client hears about even if it has turned
    off reports of errors."""
    reset(pair)
    mono, missing = str(sounds / "mono.wav"), str(sounds / "missing.wav")
    then = message_bytes("/b_query", 0)
    same(pair, [("/b_allocRead", 0, mono, 2, 3, then)], [("/b_allocRead", 0, missing, 0, 0, then)])
    same(pair, [("/b_allocReadChannel", 0, mono, 0, 0, 0, then)], [("/b_read", 0)])
    same(pair, [("/b_read", 0, mono, 0, -1, 0, 1, then)], [("/b_close", 0, then)])
    same(pair, [("/b_write", 0, "then", "wav", "float", -1, 0, 0, then)])
    same(pair, [("/b_write", 0, "nowhere/out", "wav", "float", -1, 0, 0, then)])
    wrong: list[Message] = [("/b_read", 0, missing), ("/b_write", 0, "nowhere/out")]
    same(pair, [("/error", 0), *wrong], [("/error", 1)])
    for engine in pair:
        engine.send_bundle(None, ("/error", -1), *wrong)
    same(pair, [])


def players() -> bytes:
    """Synths that play a buffer, a file from the disk, and a file at another speed."""
    whole = SynthDef("whole")
    whole.out(
        0.0, *whole.many("PlayBuf", AR, 2, 0.0, whole.kr("BufRateScale", 0.0), 1.0, 0.0, 1.0, 0.0)
    )
    disk = SynthDef("disk", buffer=1.0, loop=0.0)
    disk.out(2.0, *disk.many("DiskIn", AR, 2, disk["buffer"], disk["loop"]))
    speed = SynthDef("speed", buffer=2.0, rate=0.75)
    speed.out(4.0, speed.ar("VDiskIn", speed["buffer"], speed["rate"], 1.0, 9.0))
    return synthdef_file([whole, disk, speed])


@pytest.mark.parametrize("loop", [0.0, 1.0])
def test_playing(tmp_path: Path, loop: float) -> None:
    """Files that are longer than the buffers that they are played through."""
    noise = np.random.default_rng(1).uniform(-1, 1, (30000, 2))
    write_wav(tmp_path / "stereo.wav", noise, 44100)
    write_wav(tmp_path / "mono.wav", noise[:, :1], 48000)
    stereo, mono = str(tmp_path / "stereo.wav"), str(tmp_path / "mono.wav")

    def cue(buffer: int, channels: int, path: str, start: int) -> Message:
        read = message_bytes("/b_read", buffer, path, start, 8192, 0, 1)
        return ("/b_alloc", buffer, 8192, channels, read)

    score = Score(1.0).at(0.0, ("/d_recv", players()), ("/b_allocRead", 0, stereo, 100, 20000))
    score.at(0.0, cue(1, 2, stereo, 0), cue(2, 1, mono, 500))
    score.at(0.01, ("/s_new", "whole", 1000, 0, 0), ("/s_new", "disk", 1001, 0, 0, "loop", loop))
    score.at(0.02, ("/s_new", "speed", 1002, 0, 0)).at(0.9, ("/n_free", 1001), ("/b_close", 1))
    heard = same_render(score, tmp_path, 5).samples
    assert heard.any(axis=0).all()


def record(engine: Engine, copy: SynthDef, file: Path, samples: str, seconds: float) -> None:
    """Play a definition that writes buffer 1 to a file."""
    engine.ask(("/d_recv", copy.encode()), ("/b_alloc", 1, 8192, 1))
    engine.ask(("/b_write", 1, str(file), "wav", samples, 0, 0, 1))
    engine.ask(("/s_new", copy.name, 1000, 0, 0))
    time.sleep(seconds)
    engine.ask(("/n_free", 1000))
    # DiskOut has a thread of its own that does the writing.
    time.sleep(0.05)
    engine.ask(("/b_close", 1), ("/d_free", copy.name))


def test_recording(ours: Engine, tmp_path: Path) -> None:
    """A file goes through DiskIn and DiskOut at the same time, without a sample missing."""
    count = np.arange(1, 60001)[:, None]
    write_wav(tmp_path / "count.wav", count, 48000)
    copy = SynthDef("copy")
    copy.ar("DiskOut", 1.0, copy.ar("DiskIn", 0.0, 0.0))
    cue = message_bytes("/b_read", 0, str(tmp_path / "count.wav"), 0, 8192, 0, 1)
    ours.ask(("/b_alloc", 0, 8192, 1, cue))
    record(ours, copy, tmp_path / "copy.wav", "float", 0.6)
    recorded = read_wav(tmp_path / "copy.wav")
    assert len(recorded) > 16384
    assert np.array_equal(recorded, count[: len(recorded)])


def test_loud_recording(ours: Engine, tmp_path: Path) -> None:
    loud = SynthDef("loud")
    loud.ar("DiskOut", 1.0, loud.ar("DC", 1.5))
    record(ours, loud, tmp_path / "loud.wav", "int16", 0.1)
    ours.ask(("/b_allocRead", 1, str(tmp_path / "loud.wav")))
    assert ours.ask(("/b_getn", 1, 0, 1000))[0][4:] == (32767 / 32768,) * 1000


def test_lock(jack: str, tmp_path: Path) -> None:
    """DiskIO has the host's lock while it uses the control side's record of a buffer, so
    the record can't change then. The server still answers its clients."""
    with running(SCCINCH, jack, tmp_path, "-U", INSPECT) as engine:
        engine.ask(("/b_alloc", 0, 100, 1))
        engine.ask(("/b_gen", 0, "hold", 0.3))
        start = time.monotonic()
        engine.send(("/b_alloc", 0, 200, 1), ("/b_query", 0))
        assert engine.receive(0.1) == [("/b_info", 0, 100, 1, 48000)]
        assert engine.replies() == [("/done", "/b_alloc", 0)]
        assert time.monotonic() - start > 0.25
        assert shape(engine)[:2] == (200, 1)
        assert "the record stayed the same" in engine.printed()


def test_open_files_are_finished(pair: Pair, jack: str, tmp_path: Path) -> None:
    """A server that quits closes its files, so that they say how long they are."""
    with both(jack, tmp_path) as engines:
        for engine in engines:
            engine.ask(("/b_alloc", 0, 100, 1), ("/b_write", 0, "out", "wav", "float", -1, 0, 1))
            engine.quit()
            assert len(read_wav(engine.folder / "out")) == 100


# Where sccinch differs from scsynth on purpose, as listed in the README.


def shape(engine: Engine) -> tuple[Arg, ...]:
    return engine.ask(("/b_query", 0))[0][2:]


def test_nothing_to_read(ours: Engine, sounds: Path) -> None:
    ours.ask(("/b_alloc", 0, 5, 1))
    assert ours.ask(("/b_allocRead", 0, str(sounds / "mono.wav"), 10)) == [
        ("/done", "/b_allocRead", 0)
    ]
    assert shape(ours)[:2] == (0, 0)


@pytest.mark.parametrize("place", [-1, 5, 6])
def test_read_to_nowhere(ours: Engine, sounds: Path, place: int) -> None:
    ours.ask(("/b_alloc", 0, 5, 1, message_bytes("/b_fill", 0, 0, 5, 0.5)))
    read: Message = ("/b_read", 0, str(sounds / "mono.wav"), 0, -1, place, 1)
    assert ours.ask(read) == [("/done", "/b_read", 0)]
    assert shape(ours) == (5, 1, 48000)
    assert ours.ask(("/b_getn", 0, 0, 5))[0][4:] == (0.5,) * 5
    assert open_files(ours, sounds) == []


@pytest.mark.parametrize(
    "command",
    [
        ("/b_read", 1, "mono.wav"),
        ("/b_readChannel", 0, "stereo.wav", 0, -1, 0, 0, 0, 1),
        ("/b_allocReadChannel", 0, "stereo.wav", 0, 0, -1),
    ],
)
def test_channels_that_do_not_fit(ours: Engine, sounds: Path, command: Message) -> None:
    """The first of these is for a buffer that has no memory."""
    ours.ask(("/b_alloc", 0, 5, 1), ("/b_free", 1))
    name, buffer, file, *more = command
    ((fail, *what),) = ours.ask((name, buffer, str(sounds / str(file)), *more))
    assert (fail, *what[:1], *what[2:]) == ("/fail", name, buffer)
    assert "hannel" in str(what[1])
    assert shape(ours) == (5, 1, 48000)


def test_channel_as_float(ours: Engine, sounds: Path) -> None:
    ours.ask(("/b_allocReadChannel", 0, str(sounds / "three.wav"), 0, 0, 1.0))
    assert shape(ours) == (9, 1, 48000)
    channel = ours.ask(("/b_getn", 0, 0, 9))[0][4:]
    assert channel == tuple(counting(9, 3)[:, 1].tolist())


def test_failing_to_write(ours: Engine, tmp_path: Path) -> None:
    """A file that is there already isn't emptied."""
    file = tmp_path / "out"
    file.write_text("precious")
    ours.ask(("/b_alloc", 0, 5, 1))
    ((_, _, reason, _),) = ours.ask(("/b_write", 0, str(file), "aiff", "vorbis"))
    assert "Format not recognised" in str(reason)
    assert file.read_text() == "precious"
    assert ours.ask(("/b_write", 0, str(file), "mp4", "float")) == [
        ("/fail", "/b_write", "unknown sound file format mp4 with samples float")
    ]


def test_full_disk(ours: Engine) -> None:
    ours.ask(("/b_alloc", 0, 5, 1))
    reason = "File '/dev/full' could not be written: System error : No space left on device.\n"
    assert ours.ask(("/b_write", 0, "/dev/full", "raw", "float")) == [
        ("/fail", "/b_write", reason, 0)
    ]


def test_rate_of_a_written_file(ours: Engine, sounds: Path) -> None:
    ours.ask(("/b_alloc", 0, 10, 1), ("/b_read", 0, str(sounds / "slow.wav")))
    ours.ask(("/b_write", 0, "out", "wav", "float"), ("/b_allocRead", 0, "out"))
    assert shape(ours) == (10, 1, 22050)


@pytest.mark.parametrize("samples", ["mulaw", "alaw"])
def test_loud_samples_from_a_table(ours: Engine, samples: str) -> None:
    files = []
    for loud, quiet in (1.0, -1.0), (1.5, -2.0), (40000.0, -1e30), (np.inf, -np.inf):
        fill = message_bytes("/b_setn", 0, 0, 3, loud, quiet, 0.25)
        ours.ask(("/b_alloc", 0, 3, 1, fill))
        ours.ask(("/b_write", 0, "out", "wav", samples))
        files.append(written(ours)["out"])
    assert len(set(files)) == 1


def test_write_from_before_the_start(ours: Engine, tmp_path: Path) -> None:
    ours.ask(("/b_alloc", 0, 5, 1, message_bytes("/b_fill", 0, 0, 5, 0.5)))
    ours.ask(("/b_write", 0, str(tmp_path / "out"), "wav", "float", -1, -3))
    assert read_wav(tmp_path / "out").ravel().tolist() == [0.5] * 5


def test_completion_message_early(ours: Engine, sounds: Path) -> None:
    """The arguments before it can all be left out."""
    file, then = str(sounds / "mono.wav"), message_bytes("/b_query", 0)
    for command in ("/b_allocRead", 0, file, then), ("/b_read", 0, file, 0, then):
        assert ("/b_info", 0, 10, 1, 48000) in ours.ask(command)


def test_sample_rate_of_an_empty_buffer(ours: Engine) -> None:
    ours.ask(("/b_alloc", 0, 5, 1, b"", 22050.0))
    assert shape(ours) == (5, 1, 22050)
