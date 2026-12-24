"""Run scsynth and sc-cinch as servers, with a sound card that does not exist."""

import copy
import os
import socket
import struct
import subprocess
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from sc.osc import Message, decode, message, string
from sc.render import LIBRARIES, PLUGINS, ROOT, SC_CINCH, SCSYNTH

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
def jack_server(period: int = PERIOD) -> Generator[str]:
    """A JACK server that keeps time without any hardware. Gives its name."""
    name = f"sc-cinch-test-{os.getpid()}-{period}"
    environment = jack_environment(name)
    # A client gets five seconds to answer, in case the machine is busy.
    command = [JACK_ROOT / "bin/jackd", "-n", name, "-r", "-t", "5000", "-d", "dummy"]
    quiet = subprocess.DEVNULL
    server = subprocess.Popen(
        [*command, "-r", str(RATE), "-p", str(period)], env=environment, stdout=quiet, stderr=quiet
    )
    wait = [JACK_ROOT / "bin/jack_wait", "-s", name, "-w", "-t", "1"]
    end = time.monotonic() + ANSWER_TIME
    try:
        # This fails at once if it finds the server half started, so ask again.
        while subprocess.run(wait, env=environment, stdout=quiet, stderr=quiet).returncode != 0:
            assert server.poll() is None, "JACK stopped"
            assert time.monotonic() < end, "JACK did not start"
        yield name
    finally:
        server.terminate()
        server.wait(10)


class Engine:
    """A server that is running, and a client of it."""

    def __init__(self, program: Path, jack: str, log: Path, *options: str) -> None:
        self.name = program.name
        self.log = log
        self.read = 0
        self.syncs = 0
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.port = free_port()
        self.socket.connect(("127.0.0.1", self.port))
        with log.open("wb") as output:
            self.process = subprocess.Popen(
                [
                    "stdbuf", "-oL", program, "-u", str(self.port), "-U", PLUGINS, "-D", "0",
                    "-R", "0", "-i", "2", "-o", "2", *options,
                ],
                env=jack_environment(jack),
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
        other.read = len(self.log.read_text(errors="replace"))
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

    def replies(self) -> list[Message]:
        """Everything that the server has to say about what it was sent before this."""
        found: list[Message] = []
        # scsynth has more than one queue for what it sends, so its answer to the first
        # can overtake something.
        for _ in range(2):
            self.syncs += 1
            self.send(("/sync", self.syncs))
            self.socket.settimeout(ANSWER_TIME)
            while (reply := decode(self.socket.recv(65536))) != ("/synced", self.syncs):
                found.append(reply)
        return found

    def ask(self, *messages: Message) -> list[Message]:
        self.send(*messages)
        return self.replies()

    def printed(self) -> str:
        """What the server has printed since the last time."""
        text = self.log.read_text(errors="replace")
        new, self.read = text[self.read :], len(text)
        return new

    def quit(self) -> list[Message]:
        """Tell the server to stop, and return its last words."""
        self.send(("/quit",))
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


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextmanager
def running(program: Path, jack: str, folder: Path, *options: str) -> Generator[Engine]:
    engine = Engine(program, jack, folder / f"{program.name}-{time.time_ns()}.log", *options)
    try:
        yield engine
    finally:
        engine.close()


@contextmanager
def both(jack: str, folder: Path, *options: str) -> Generator[tuple[Engine, Engine]]:
    """scsynth and sc-cinch, connected to the same sound card."""
    with (
        running(SCSYNTH, jack, folder, *options) as theirs,
        running(SC_CINCH, jack, folder, *options) as ours,
    ):
        yield theirs, ours
