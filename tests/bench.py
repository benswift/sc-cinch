"""Time scsynth and sccinch side by side, and print the tables in CINCH.md.

Name the parts to run: renders, callbacks or delays. Without a name it runs them all,
which takes about five minutes. The callbacks part needs permission for real-time
priority (see `ulimit -r`).
"""

import os
import re
import resource
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Generator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from random import Random

import numpy as np
from numpy.typing import NDArray

from sc.live import JACK_ROOT, RATE, Engine, jack_server, running
from sc.osc import Message, Score, decode
from sc.render import BLOCK, ROOT, SCCINCH, SCSYNTH, render
from sc.synthdef import KR, SynthDef, synthdef_file

ENGINES = (SCSYNTH, SCCINCH)


def row(*cells: object) -> None:
    print("|", " | ".join(map(str, cells)), "|", flush=True)


def heading(*cells: str) -> None:
    row(*cells)
    row(*("---" for _ in cells))


# Renders: the processor time that each unit takes, on average


def light() -> SynthDef:
    """Four units, with the one that reads the controls."""
    d = SynthDef("light", freq=440.0)
    d.out(0.0, d.op("*", d.ar("LFSaw", d["freq"], 0.0), 0.001))
    return d


def heavy() -> SynthDef:
    """103 units that do very little."""
    d = SynthDef("heavy", freq=440.0)
    x = d.ar("DC", 0.0)
    for _ in range(100):
        x = d.op("+", x, 0.001)
    d.out(0.0, x)
    return d


def voice() -> SynthDef:
    """Eight units, some of which have more to do."""
    d = SynthDef("voice", freq=440.0, amp=0.0001)
    tone = d.op("+", d.ar("SinOsc", d["freq"], 0.0), d.ar("LFSaw", d["freq"], 0.0))
    d.out(0.0, d.op("*", d.ar("RLPF", tone, d.kr("LFNoise2", 3.0), 0.5), d["amp"]))
    return d


def newest_first(_: int) -> tuple[int, int]:
    """At the head of the root group, which is the default in SuperCollider."""
    return 0, 0


def mixed(i: int) -> tuple[int, int]:
    """After some node that was made before."""
    return (3, 1000 + Random(i).randrange(i)) if i else (0, 0)


@dataclass(frozen=True)
class Case:
    title: str
    definition: SynthDef
    synths: int
    block: int
    seconds: float
    place: Callable[[int], tuple[int, int]]

    def units(self) -> int:
        return self.synths * len(self.definition.units)

    def score(self, seconds: float) -> Score:
        name = self.definition.name
        synths: list[Message] = [
            ("/s_new", name, 1000 + i, *self.place(i), "freq", 100.0 + i)
            for i in range(self.synths)
        ]
        return Score(seconds).at(0.0, ("/d_recv", self.definition.encode()), *synths)


CASES = [
    Case("40 of 103 units", heavy(), 40, 64, 10.0, newest_first),
    Case("800 of 8 units, newest first", voice(), 800, 64, 5.0, newest_first),
    Case("800 of 8 units, in no order", voice(), 800, 64, 5.0, mixed),
    Case("1,000 of 4 units, newest first", light(), 1000, 64, 5.0, newest_first),
    Case("1,000 of 4 units, in no order", light(), 1000, 64, 5.0, mixed),
    Case("200 of 4 units", light(), 200, 1, 1.0, newest_first),
]


def processor_time(engine: Path, case: Case, seconds: float, folder: Path) -> float:
    def used() -> float:
        return resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime

    options = ("-z", str(case.block), "-n", "4096", "-m", "262144", "-w", "256")
    before = used()
    render(engine, case.score(seconds), folder, 2, *options)
    return used() - before


def renders(folder: Path) -> None:
    """Rendering for longer shows what a block costs without the cost of starting."""
    heading("Synths", "Block size", *(engine.name for engine in ENGINES))
    start = 0.1
    for case in CASES:
        times: dict[Path, list[float]] = {engine: [] for engine in ENGINES}
        blocks = case.seconds * RATE / case.block
        for _ in range(9):
            for engine in ENGINES:
                long = processor_time(engine, case, start + case.seconds, folder)
                short = processor_time(engine, case, start, folder)
                times[engine].append((long - short) / blocks / case.units() * 1e9)
        cells = (
            f"{statistics.median(t):.2f} ({min(t):.2f} to {max(t):.2f})" for t in times.values()
        )
        row(case.title, case.block, *cells)


# Callbacks: when the samples of each period are ready

NOTE = np.dtype(
    [("start", "f8"), ("ready", "f4"), ("dropouts", "u4"), ("waits", "u4"), ("faults", "u4")]
)
PRIORITY = 70
VOICES = 800
SECONDS = 15.0
"""How long to watch each engine for, on each of two cores."""


def ping() -> SynthDef:
    """A synth that ends after 50 ms."""
    d = SynthDef("ping", freq=880.0)
    d.out(0.0, d.op("*", d.ar("SinOsc", d["freq"], 0.0), d.kr("Line", 0.0001, 0.0, 0.05, 2.0)))
    return d


def definitions(name: str) -> bytes:
    """A hundred that differ only in their names."""
    controls: dict[str, float | list[float]] = {f"c{i}": 0.0 for i in range(20)}
    return synthdef_file([SynthDef(f"{name}{i}", **controls) for i in range(100)])


def stay_quiet(_: Engine, going: threading.Event) -> None:
    going.wait()


def send_commands(engine: Engine, stop: threading.Event) -> None:
    """Start 2,000 synths a second, and set a control of another with each."""
    node = 100_000
    while not stop.wait(0.002):
        for _ in range(4):
            node += 1
            engine.send_bundle(
                time.time() + 0.05,
                ("/s_new", "ping", node, 0, 0),
                ("/n_set", 1000 + node % VOICES, "freq", 100.0 + node % 1000),
            )


def send_jobs(engine: Engine, stop: threading.Event) -> None:
    file = definitions("other")
    while not stop.is_set():
        engine.ask(
            ("/d_recv", file),
            ("/b_alloc", 5, 2_621_440, 1),
            ("/b_gen", 5, "sine1", 7, 1.0, 0.5, 0.3),
            ("/b_zero", 5),
            ("/b_free", 5),
            ("/g_queryTree", 0, 0),
        )


SCENARIOS = {
    "no synths": stay_quiet,
    "800 synths": stay_quiet,
    "800 synths, and 2,000 more a second": send_commands,
    "800 synths, and slow jobs": send_jobs,
}


def some_cores(count: int) -> list[int]:
    """Processors on different cores."""
    files = Path("/sys/devices/system/cpu").glob("cpu[0-9]*/topology/thread_siblings_list")
    first = {int(re.split("[-,]", file.read_text())[0]) for file in files}
    return sorted(first & os.sched_getaffinity(0))[-count:]


@contextmanager
def busy(core: int) -> Generator[None]:
    """Another program that never stops, on a core."""
    program = subprocess.Popen(["taskset", "-c", str(core), "sh", "-c", "while :; do :; done"])
    try:
        yield
    finally:
        program.kill()
        program.wait()


def move_audio_thread(process: int, core: int) -> None:
    """Put the thread with the highest priority on a core, and the others somewhere else."""
    threads = [int(task.name) for task in Path(f"/proc/{process}/task").iterdir()]
    audio = max(threads, key=lambda thread: os.sched_getparam(thread).sched_priority)
    for thread in threads:
        os.sched_setaffinity(thread, {core} if thread == audio else os.sched_getaffinity(0))


def build_stopwatch() -> Path:
    """Compile the stand-in for JACK's library, beside a copy of the real one that has
    another name."""
    folder = ROOT / ".work/stopwatch"
    folder.mkdir(exist_ok=True)
    name, other = b"libjack.so.0", b"libjacq.so.0"
    places = [root / "lib/x86_64-linux-gnu" / name.decode() for root in (JACK_ROOT, Path("/usr"))]
    real = next(place for place in places if place.exists())
    (folder / other.decode()).write_bytes(real.read_bytes().replace(name, other))
    subprocess.run(
        [
            "clang++", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
            ROOT / "tests/native/stopwatch.cpp", "-o", folder / name.decode(),
            "-L", folder, "-Wl,--no-as-needed", f"-l:{other.decode()}",
        ],
        check=True,
    )  # fmt: skip
    return folder


def calls(
    program: Path, core: int, jack_core: int, others: set[int], scenario: str, stopwatch: Path
) -> NDArray[np.void]:
    """The calls of an engine's process callback while something is going on."""
    # JACK stays on the core that it starts on.
    os.sched_setaffinity(0, {jack_core})
    with (
        tempfile.TemporaryDirectory() as f,
        busy(core),
        busy(jack_core),
        jack_server(priority=PRIORITY) as jack,
    ):
        os.sched_setaffinity(0, others)
        notes = Path(f, "notes")
        environment = {"STOPWATCH_NOTES": str(notes)}
        options = ("-n", "8192", "-m", "262144")
        with running(
            program, jack, Path(f), *options, libraries=stopwatch, environment=environment
        ) as engine:
            engine.ask(("/d_recv", synthdef_file([voice(), ping()])))
            for i in range(0 if scenario == "no synths" else VOICES):
                engine.send(("/s_new", "voice", 1000 + i, 0, 0, "freq", 100.0 + i))
                if i % 50 == 0:
                    engine.replies()
            engine.replies()
            move_audio_thread(engine.process.pid, core)
            stop = threading.Event()
            work = threading.Thread(target=SCENARIOS[scenario], args=(engine, stop))
            work.start()
            # JACK's estimate of when a period starts takes a few seconds to settle.
            time.sleep(6.0)
            start = time.monotonic()
            time.sleep(SECONDS)
            end = time.monotonic()
            stop.set()
            work.join()
            engine.quit()
        found = np.fromfile(notes, dtype=NOTE)
    return found[(found["start"] >= start) & (found["start"] < end)]


def callbacks(_: Path) -> None:
    """The threads of the engines and of JACK share their cores with programs that never
    stop. Real-time priority puts them first, and a core that sleeps can take a
    millisecond to wake up."""
    limit = resource.getrlimit(resource.RLIMIT_RTPRIO)[1]
    assert limit == resource.RLIM_INFINITY or limit >= PRIORITY, "no real-time priority"
    stopwatch = build_stopwatch()
    heading("With", *(engine.name for engine in ENGINES))
    totals = np.zeros((2, 4), int)
    first, second, *jack_cores = cores = some_cores(4)
    others = os.sched_getaffinity(0) - set(cores)
    with ProcessPoolExecutor() as pool:
        for scenario in SCENARIOS:
            halves = []
            for own in ((first, second), (second, first)):
                jobs = [
                    pool.submit(calls, engine, core, jack_core, others, scenario, stopwatch)
                    for engine, core, jack_core in zip(ENGINES, own, jack_cores, strict=True)
                ]
                halves.append([job.result() for job in jobs])
            found = [np.concatenate(runs) for runs in zip(*halves, strict=True)]
            times = [np.percentile(c["ready"], [50, 99.9, 100]) for c in found]
            row(scenario, *(", ".join(f"{x:.0f}" for x in t) for t in times))
            counts = ("dropouts", "waits", "faults")
            totals += [[len(c), *(int(c[name].sum()) for name in counts)] for c in found]
    print()
    for name, total in zip(("calls", "dropouts", "waits", "page faults"), totals.T, strict=True):
        print(f"{name}: {total[0]}, {total[1]}")


# Delays: what happens to a synth that is sent while a slow job is going on

FRAMES = 20_000_000
JOBS: dict[str, list[Message]] = {
    "nothing": [],
    "`/b_alloc`, 20 million frames": [("/b_alloc", 6, FRAMES, 1)],
    "`/b_gen`, 20 million frames": [("/b_gen", 5, "sine1", 7, 1.0, 0.5, 0.3)],
    "`/b_free`, 20 million frames": [("/b_free", 6)],
    "`/d_recv`, 500 definitions": [("/d_recv", definitions(name)) for name in "abcde"],
}


def clock() -> SynthDef:
    """Count blocks on control bus 0."""
    d = SynthDef("clock")
    d.out(0.0, d.kr("Phasor", 0.0, 1.0, 0.0, 1e7, 0.0), rate=KR)
    return d


def mark() -> SynthDef:
    """Copy that count to bus 1, in the first block that the synth runs in."""
    d = SynthDef("mark")
    d.out(1.0, d.kr("Latch", d.kr("In", 0.0), d.kr("Impulse", 0.0, 0.0)), rate=KR)
    return d


def start(engine: Engine, node: int, jobs: list[Message], gap: float) -> tuple[float, float]:
    """Send a synth some time after the jobs. Returns the engine's time when it started,
    counted from when it was sent, and how long it took the client to hear of it. The
    engine's time has some other starting point."""
    engine.send(*jobs)
    time.sleep(gap)
    sent = time.monotonic()
    engine.send(("/s_new", "mark", node, 1, 0))
    engine.socket.settimeout(20.0)
    while decode(engine.socket.recv(65536))[:2] != ("/n_go", node):
        pass
    heard = time.monotonic() - sent
    engine.replies()
    blocks = next(reply[2] for reply in engine.ask(("/c_get", 1)) if reply[0] == "/c_set")
    assert isinstance(blocks, float)
    engine.ask(("/n_free", node))
    return blocks * BLOCK / RATE - sent, heard


def delays(folder: Path) -> None:
    """A synth that is sent when nothing else is going on shows how the clocks compare."""
    found: dict[str, list[str]] = {title: [] for title in JOBS}
    with jack_server() as jack:
        for program in ENGINES:
            with running(program, jack, folder) as engine:
                # There is a message for each definition that is replaced.
                engine.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2**22)
                engine.ask(("/notify", 1), ("/d_recv", synthdef_file([clock(), mark()])))
                engine.ask(("/s_new", "clock", 999, 0, 0), ("/b_alloc", 5, FRAMES, 1))
                for title, jobs in JOBS.items():
                    late, heard = [], []
                    for i in range(20):
                        engine.ask(("/b_alloc", 6, FRAMES, 1))
                        usual, _ = start(engine, 1000, [], 0.01)
                        started, answered = start(engine, 1000, jobs, 0.0005 * i)
                        late.append(1000 * (started - usual))
                        heard.append(1000 * answered)
                    for times in (late, heard):
                        found[title].append(
                            f"{statistics.median(times):.1f} (at most {max(times):.1f})"
                        )
    columns = [f"{engine.name} {what}" for engine in ENGINES for what in ("starts late", "tells")]
    heading("During", *columns)
    for title, cells in found.items():
        row(title, *cells)


PARTS = {"renders": renders, "callbacks": callbacks, "delays": delays}

if __name__ == "__main__":
    for part in sys.argv[1:] or PARTS:
        with tempfile.TemporaryDirectory() as f:
            print(f"\n{part}\n")
            PARTS[part](Path(f))
