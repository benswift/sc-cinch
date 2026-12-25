"""Build unit generator graphs and encode them as SynthDef files."""

import struct
from dataclasses import dataclass
from enum import IntEnum


class Rate(IntEnum):
    IR = 0
    KR = 1
    AR = 2
    DR = 3


IR, KR, AR, DR = Rate


@dataclass(frozen=True)
class Output:
    unit: int
    index: int


type Signal = float | Output


@dataclass(frozen=True)
class Unit:
    name: str
    rate: Rate
    inputs: tuple[Signal, ...]
    outputs: tuple[Rate, ...]
    special: int


BINARY = {
    "+": 0, "-": 1, "*": 2, "/": 4, "%": 5, "==": 6, "!=": 7, "<": 8, ">": 9, "<=": 10, ">=": 11,
    "min": 12, "max": 13, "**": 25,
}  # fmt: skip
UNARY = {"neg": 0, "abs": 5, "midicps": 17, "tanh": 36, "distort": 42, "softclip": 43}


class SynthDef:
    def __init__(self, name: str, **controls: float | list[float]) -> None:
        self.name = name
        self.units: list[Unit] = []
        self.values: list[float] = []
        self.names: dict[str, int] = {}
        self.variants: dict[str, list[float]] = {}
        for key, value in controls.items():
            self.names[key] = len(self.values)
            self.values += value if isinstance(value, list) else [value]
        self.controls = self.control_unit("Control", KR, 0, len(self.values)) if controls else []

    def __repr__(self) -> str:
        """Its units in order. An input like `u3.1` is the second output of unit 3."""

        def wire(signal: Signal) -> str:
            return f"u{signal.unit}.{signal.index}" if isinstance(signal, Output) else f"{signal:g}"

        return "; ".join(
            f"u{i} {u.name}.{u.rate.name}[{u.special}]({', '.join(map(wire, u.inputs))})"
            for i, u in enumerate(self.units)
        )

    def control_unit(self, kind: str, rate: Rate, first: int, count: int, *inputs: Signal):
        """A unit that reads `count` controls from index `first`."""
        return self.many(kind, rate, count, *inputs, special=first)

    def __getitem__(self, key: str) -> Output:
        return self.controls[self.names[key]]

    def add(self, unit: Unit) -> list[Output]:
        self.units.append(unit)
        return [Output(len(self.units) - 1, i) for i in range(len(unit.outputs))]

    def many(
        self, name: str, rate: Rate, outputs: int, *inputs: Signal, special: int = 0
    ) -> list[Output]:
        return self.add(Unit(name, rate, inputs, (rate,) * outputs, special))

    def ugen(self, name: str, rate: Rate, *inputs: Signal, special: int = 0) -> Output:
        return self.many(name, rate, 1, *inputs, special=special)[0]

    def ar(self, name: str, *inputs: Signal) -> Output:
        return self.ugen(name, AR, *inputs)

    def kr(self, name: str, *inputs: Signal) -> Output:
        return self.ugen(name, KR, *inputs)

    def ir(self, name: str, *inputs: Signal) -> Output:
        return self.ugen(name, IR, *inputs)

    def dr(self, name: str, *inputs: Signal) -> Output:
        return self.ugen(name, DR, *inputs)

    def rate_of(self, signal: Signal) -> Rate:
        if isinstance(signal, Output):
            return self.units[signal.unit].outputs[signal.index]
        return IR

    def op(self, symbol: str, a: Signal, b: Signal) -> Output:
        rate = max(self.rate_of(a), self.rate_of(b))
        return self.ugen("BinaryOpUGen", rate, a, b, special=BINARY[symbol])

    def fn(self, symbol: str, a: Signal) -> Output:
        return self.ugen("UnaryOpUGen", self.rate_of(a), a, special=UNARY[symbol])

    def out(self, bus: Signal, *channels: Signal, kind: str = "Out", rate: Rate = AR) -> None:
        self.add(Unit(kind, rate, (bus, *channels), (), 0))

    def encode(self, version: int = 2) -> bytes:
        return synthdef_file([self], version)

    def body(self, version: int) -> bytes:
        size = ">i" if version == 2 else ">h"
        constants: dict[float, int] = {}
        for unit in self.units:
            for signal in unit.inputs:
                if not isinstance(signal, Output):
                    constants.setdefault(float(signal), len(constants))

        def number(n: int) -> bytes:
            return struct.pack(size, n)

        def source(signal: Signal) -> bytes:
            if isinstance(signal, Output):
                return number(signal.unit) + number(signal.index)
            return number(-1) + number(constants[float(signal)])

        data = pstring(self.name)
        data += number(len(constants)) + floats(list(constants))
        data += number(len(self.values)) + floats(self.values)
        data += number(len(self.names))
        for key, index in self.names.items():
            data += pstring(key) + number(index)
        data += number(len(self.units))
        for unit in self.units:
            data += pstring(unit.name) + struct.pack(">b", unit.rate)
            data += number(len(unit.inputs)) + number(len(unit.outputs))
            data += struct.pack(">h", unit.special)
            data += b"".join(source(signal) for signal in unit.inputs)
            data += bytes(unit.outputs)
        data += struct.pack(">h", len(self.variants))
        for key, values in self.variants.items():
            data += pstring(f"{self.name}.{key}") + floats(values)
        return data


def pstring(text: str) -> bytes:
    raw = text.encode()
    return bytes([len(raw)]) + raw


def floats(values: list[float]) -> bytes:
    return b"".join(struct.pack(">f", value) for value in values)


def synthdef_file(defs: list[SynthDef], version: int = 2) -> bytes:
    header = b"SCgf" + struct.pack(">ih", version, len(defs))
    return header + b"".join(d.body(version) for d in defs)
