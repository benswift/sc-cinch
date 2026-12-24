"""OSC messages, bundles, and the score files that `scsynth -N` reads."""

import struct
from collections.abc import Sequence
from dataclasses import dataclass, field

type Arg = int | float | str | bytes | Sequence[Arg]
type Message = tuple[str, *tuple[Arg, ...]]


class Double(float):
    """A number to send with 64 bits. Others have 32."""


def pad(data: bytes) -> bytes:
    return data + bytes(-len(data) % 4)


def string(text: str) -> bytes:
    return pad(text.encode() + b"\0")


def encode_arg(arg: Arg) -> tuple[str, bytes]:
    match arg:
        case bool():
            raise TypeError("send booleans as integers")
        case int():
            return "i", struct.pack(">i", arg)
        case Double():
            return "d", struct.pack(">d", arg)
        case float():
            return "f", struct.pack(">f", arg)
        case str():
            return "s", string(arg)
        case bytes():
            return "b", struct.pack(">i", len(arg)) + pad(arg)
        case _:
            parts = [encode_arg(item) for item in arg]
            tags = "".join(tag for tag, _ in parts)
            return f"[{tags}]", b"".join(data for _, data in parts)


def message(address: str, *args: Arg) -> bytes:
    parts = [encode_arg(arg) for arg in args]
    tags = "".join(tag for tag, _ in parts)
    return string(address) + string("," + tags) + b"".join(data for _, data in parts)


def bundle(seconds: float, messages: Sequence[bytes]) -> bytes:
    """Scores count time from zero, in the usual 32.32 fixed point."""
    whole = int(seconds)
    fraction = round((seconds - whole) * 2**32)
    body = b"".join(struct.pack(">i", len(m)) + m for m in messages)
    return string("#bundle") + struct.pack(">Q", (whole << 32) + fraction) + body


def decode(packet: bytes) -> Message:
    """Read a message. There are no bundles or arrays in what a server sends."""

    def text(start: int) -> tuple[str, int]:
        end = packet.index(b"\0", start)
        return packet[start:end].decode(errors="replace"), (end // 4 + 1) * 4

    address, at = text(0)
    tags, at = text(at)
    args: list[Arg] = []
    for tag in tags[1:]:
        if tag == "s":
            word, at = text(at)
            args.append(word)
        else:
            code = {"i": ">i", "f": ">f", "d": ">d"}[tag]
            args += struct.unpack_from(code, packet, at)
            at += struct.calcsize(code)
    return address, *args


@dataclass
class Score:
    """Messages at times in seconds. `end` is when the render stops."""

    end: float
    events: list[tuple[float, list[Message]]] = field(default_factory=list)

    def at(self, seconds: float, *messages: Message) -> Score:
        self.events.append((seconds, list(messages)))
        return self

    def encode(self) -> bytes:
        ordered = sorted(self.events, key=lambda event: event[0])
        closing: list[Message] = [("/c_set", 0, 0.0)]
        packets = [
            bundle(seconds, [message(*m) for m in messages])
            for seconds, messages in [*ordered, (self.end, closing)]
        ]
        return b"".join(struct.pack(">i", len(p)) + p for p in packets)
