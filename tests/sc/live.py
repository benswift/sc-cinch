"""Run scsynth and sccinch as servers, with a sound card that does not exist."""

import copy
import fcntl
import os
import socket
import struct
import subprocess
import tempfile
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

from sc.osc import Message, decode, message, string
from sc.render import LIBRARIES, PLUGINS, ROOT, SCCINCH, SCSYNTH

JACK_ROOT = ROOT / ".work/jack/usr" if (ROOT / ".work/jack").exists() else Path("/usr")
RATE = 48000
PERIOD = 64
"""Frames in each call from JACK. It is short so that the tests don't wait long."""

ANSWER_TIME = 10.0
"""How many seconds a server can take to answer."""

SINCE_1900 = 2208988800
"""Seconds from the start of OSC time to the start of Unix time."""


def jack_environment(name: str) -> dict[str, str]:
    return {
        **os.environ,
        "JACK_DEFAULT_SERVER": name,
        "JACK_NO_AUDIO_RESERVATION": "1",
        "JACK_DRIVER_DIR": str(JACK_ROOT / "lib/x86_64-linux-gnu/jack"),
        "LD_LIBRARY_PATH": f"{JACK_ROOT}/lib/x86_64-linux-gnu:{LIBRARIES}",
    }


@contextmanager
def alone() -> Generator[None]:
    """Keep other processes out of the same step."""
    with (Path(tempfile.gettempdir()) / f"sccinch-jack-{os.getuid()}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextmanager
def jack_server(period: int = PERIOD, priority: int = 0) -> Generator[str]:
    """A JACK server that keeps time without any hardware. Gives its name. With a priority,
    its thread and the audio threads of its clients are real-time threads.

    JACK has places for eight servers on a computer. One that was killed keeps its place
    until somebody deletes /dev/shm/jack-shm-registry, so this one gets a signal to stop if
    the tests are killed."""
    name = f"sccinch-test-{os.getpid()}-{period}"
    environment = jack_environment(name)
    real_time = ["-R", "-P", str(priority)] if priority else ["-r"]
    command = ["setpriv", "--pdeathsig", "TERM", JACK_ROOT / "bin/jackd", "-n", name, *real_time]
    # A client gets five seconds to answer, in case the machine is busy.
    command += ["-t", "5000", "-d", "dummy", "-r", str(RATE), "-p", str(period)]
    check = [JACK_ROOT / "bin/jack_wait", "-s", name, "-c"]
    log = Path(tempfile.gettempdir()) / f"{name}.log"
    # A server that starts disturbs others that are starting too, and their clients.
    with alone():
        with log.open("wb") as output:
            server = subprocess.Popen(
                command,
                env=environment,
                stdout=output,
                stderr=output,
            )
        end = time.monotonic() + ANSWER_TIME
        while subprocess.run(check, env=environment, capture_output=True).stdout != b"running\n":
            assert server.poll() is None, f"JACK stopped\n{log.read_text()}"
            assert time.monotonic() < end, f"JACK did not start\n{log.read_text()}"
            time.sleep(0.01)
    try:
        yield name
    finally:
        with alone():
            server.terminate()
            server.wait(10)
        log.unlink()


class Engine:
    """A server that is running, and a client of it."""

    def __init__(
        self, program: Path, log: Path, environment: Mapping[str, str], *options: str
    ) -> None:
        self.name = program.name
        self.log = log
        # Where it writes a file that has no folder in its name.
        self.folder = log.with_suffix("")
        self.folder.mkdir()
        self.syncs = 0
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.port = free_port()
        self.socket.connect(("127.0.0.1", self.port))
        with log.open("wb") as output:
            self.output = log.open("rb")
            self.process = subprocess.Popen(
                [
                    "stdbuf", "-oL", program, "-u", str(self.port), "-U", PLUGINS, "-D", "0",
                    "-R", "0", "-i", "2", "-o", "2", *options,
                ],
                cwd=self.folder,
                env=environment,
                stdout=output,
                stderr=output,
            )  # fmt: skip
        self.wait_until_ready()

    def wait_until_ready(self) -> None:
        for _ in range(100):
            assert self.process.poll() is None, f"{self.name} stopped\n{self.log.read_text()}"
            self.send(("/status",))
            if any(reply[0] == "/status.reply" for reply in self.receive(0.1)):
                self.receive(0.05)
                self.printed()
                return
            time.sleep(0.02)
        raise TimeoutError(f"{self.name} did not answer\n{self.log.read_text()}")

    def another(self) -> Engine:
        """Another client of the same server."""
        other = copy.copy(self)
        other.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        other.socket.connect(("127.0.0.1", self.port))
        other.output = self.log.open("rb")
        other.output.seek(0, os.SEEK_END)
        return other

    def send(self, *messages: Message) -> None:
        """Send messages one by one."""
        for m in messages:
            self.socket.send(message(*m))

    def send_bundle(self, seconds: float | None, *messages: Message) -> None:
        """Send messages to be carried out together, at a Unix time or straight away."""
        stamp = 1 if seconds is None else int((seconds + SINCE_1900) * 2**32)
        body = b"".join(struct.pack(">i", len(m)) + m for m in (message(*m) for m in messages))
        self.socket.send(string("#bundle") + struct.pack(">Q", stamp) + body)

    def receive(self, seconds: float) -> list[Message]:
        """What arrives within some time."""
        found: list[Message] = []
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self.socket.settimeout(left)
            try:
                found.append(decode(self.socket.recv(65536)))
            except TimeoutError, ConnectionRefusedError:
                break
        return found

    def sync(self) -> None:
        self.syncs += 1
        self.send(("/sync", self.syncs))

    def until_synced(self) -> list[Message]:
        """What arrives before the answer to the last sync."""
        found: list[Message] = []
        self.socket.settimeout(ANSWER_TIME)
        while (reply := decode(self.socket.recv(65536))) != ("/synced", self.syncs):
            found.append(reply)
        return found

    def replies(self) -> list[Message]:
        return all_replies(self)[0]

    def ask(self, *messages: Message) -> list[Message]:
        self.send(*messages)
        return self.replies()

    def printed(self) -> str:
        """What the server has printed since the last time."""
        return self.output.read().decode(errors="replace")

    def skip_printed(self) -> None:
        """Forget what the server prints about anything that it was sent before this. It
        prints from more than one thread, so one message makes each of them print a mark."""
        mark = 900000 + self.syncs
        self.ask(("/error", 1), ("/n_free", mark), ("/b_allocRead", 0, f"mark {mark}"))
        text, end = "", time.monotonic() + ANSWER_TIME
        while text.count(str(mark)) < 2:
            assert time.monotonic() < end, f"{self.name} did not print its marks\n{text}"
            text += self.printed()
            time.sleep(0.001)

    def quit(self, *before: Message) -> list[Message]:
        """Tell the server to stop, straight after some other messages, and return its
        last words."""
        self.send(*before, ("/quit",))
        self.process.wait(10)
        return self.receive(0.05)

    def close(self) -> None:
        if self.process.poll() is None:
            self.send(("/quit",))
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.socket.close()
        self.output.close()


def all_replies(*engines: Engine) -> list[list[Message]]:
    """Everything that each server has to say about what it was sent before this."""
    found: list[list[Message]] = [[] for _ in engines]
    # scsynth has more than one queue for what it sends, so its answer to the first can
    # overtake something.
    for _ in range(2):
        for engine in engines:
            engine.sync()
        for engine, heard in zip(engines, found, strict=True):
            heard += engine.until_synced()
    return found


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextmanager
def running(
    program: Path,
    jack: str,
    folder: Path,
    *options: str,
    libraries: Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> Generator[Engine]:
    """`libraries` is a folder to look in before any others."""
    variables = {**jack_environment(jack), **(environment or {})}
    if libraries:
        variables["LD_LIBRARY_PATH"] = f"{libraries}:{variables['LD_LIBRARY_PATH']}"
    log = folder / f"{program.name}-{time.time_ns()}.log"
    with alone():
        engine = Engine(program, log, variables, *options)
    try:
        yield engine
    finally:
        engine.close()


@contextmanager
def both(jack: str, folder: Path, *options: str) -> Generator[tuple[Engine, Engine]]:
    """scsynth and sccinch, connected to the same sound card."""
    with (
        running(SCSYNTH, jack, folder, *options) as theirs,
        running(SCCINCH, jack, folder, *options) as ours,
    ):
        yield theirs, ours
