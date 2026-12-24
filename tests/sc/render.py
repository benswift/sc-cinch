"""Render a score with scsynth or with sc-cinch, and read the result."""

import os
import struct
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from sc.osc import Score

ROOT = Path(__file__).resolve().parents[2]
SC_ROOT = Path(os.environ.get("SC_ROOT", ROOT / ".work/sc/usr"))
SCSYNTH = SC_ROOT / "bin/scsynth"
PLUGINS = SC_ROOT / "lib/SuperCollider/plugins"
SC_CINCH = ROOT / ".work/sc-cinch"
INSPECT = f"{PLUGINS}:{ROOT}/.work/inspect"
"""The plugins, and the one in tests/native that looks at the engine."""
SAMPLE_RATE = 48000
BLOCK = 64
LIBRARIES = f"{SC_ROOT}/lib:{SC_ROOT}/lib/x86_64-linux-gnu"


class Crash(Exception):
    """An engine died of a signal or did not finish."""


class Failure(Exception):
    """An engine stopped and gave a reason."""


@dataclass(frozen=True)
class Render:
    samples: NDArray[np.float32]
    """Frames by channels."""
    log: str


def read_wav(path: Path) -> NDArray[np.float32]:
    data = path.read_bytes()
    channels, position = 0, 12
    while position < len(data):
        kind = data[position : position + 4]
        (size,) = struct.unpack("<I", data[position + 4 : position + 8])
        body = data[position + 8 : position + 8 + size]
        if kind == b"fmt ":
            tag, channels = struct.unpack("<HH", body[:4])
            assert tag in (3, 0xFFFE), "expected floating point samples"
        if kind == b"data":
            return np.frombuffer(body, dtype="<f4").reshape(-1, channels)
        position += 8 + size + size % 2
    raise ValueError(f"no samples in {path}")


def render(
    engine: Path,
    score: Score | bytes,
    folder: Path,
    channels: int,
    *options: str,
    rate: int = SAMPLE_RATE,
    environment: Mapping[str, str] | None = None,
) -> Render:
    """Raises `Crash` if the engine dies, and `Failure` if it reports an error."""
    folder.mkdir(parents=True, exist_ok=True)
    commands, output = folder / "score.osc", folder / f"{engine.name}.wav"
    commands.write_bytes(score if isinstance(score, bytes) else score.encode())
    output.unlink(missing_ok=True)
    try:
        done = subprocess.run(
            [
                engine, "-N", commands, "_", output, str(rate), "WAV", "float", "-i", "0",
                "-o", str(channels), "-z", str(BLOCK), "-U", PLUGINS, "-D", "0", *options,
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=20,
            env={**os.environ, "LD_LIBRARY_PATH": LIBRARIES, **(environment or {})},
        )  # fmt: skip
    except subprocess.TimeoutExpired as error:
        raise Crash(f"{engine.name} did not finish") from error
    log = done.stdout + done.stderr
    if done.returncode < 0:
        raise Crash(f"{engine.name} died of signal {-done.returncode}\n{log}")
    if done.returncode != 0:
        raise Failure(f"{engine.name} exited with {done.returncode}\n{log}")
    return Render(read_wav(output), log)
