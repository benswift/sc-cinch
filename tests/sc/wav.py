"""Sound files for the engines to read."""

import struct
from pathlib import Path

from numpy.typing import NDArray


def write_wav(path: Path, samples: NDArray, rate: int) -> None:
    """Write frames by channels as 32-bit floating point."""
    channels = samples.shape[1]
    body = samples.astype("<f4").tobytes()
    kind = struct.pack("<HHIIHH", 3, channels, rate, 4 * rate * channels, 4 * channels, 32)
    chunks = (
        b"WAVEfmt " + struct.pack("<I", len(kind)) + kind + b"data" + struct.pack("<I", len(body))
    )
    path.write_bytes(b"RIFF" + struct.pack("<I", len(chunks) + len(body)) + chunks + body)
