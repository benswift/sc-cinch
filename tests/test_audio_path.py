"""What the audio thread can do, read from the machine code of the program.

Cinch's effects keep files and locks out of audio code. They say nothing about
memory from the heap, about C functions behind another `Foreign` label, or about
recursion that the compiler did not turn into a loop.
"""

import re

import pytest

from sc.audit import deepest, disassemble, reachable
from sc.render import SCCINCH

FUNCTIONS = disassemble(SCCINCH)

MODULES = [
    "audio", "block", "callbacks", "event", "execute", "fourier", "held", "index", "lifecycle",
    "lookup", "memory", "nodes", "parcel", "plugin", "pool", "record", "returns", "ring",
    "schedule", "state", "synth", "template", "tree", "word",
]  # fmt: skip
OURS = re.compile(rf"({'|'.join(MODULES)}|data/bool|data/machine)\..*|engine_\w+")

ELSEWHERE = re.compile(
    r"unit_(construct|calculate|destroy|command)|plugin_command|stage_(run|clean_up)"
    r"|mem(cpy|set|move)(@plt)?|fftwf_execute_dft_(r2c|c2r)@plt"
)
"""Calls into plugins, into the C library for copying and clearing, and into FFTW for
transforms, which take no memory from the heap once they're planned."""

ROOTS = sorted(name for name in FUNCTIONS if re.fullmatch(r"engine_\w+", name))


def test_there_are_roots() -> None:
    """The linker drops functions that nothing uses, and those would not be checked."""
    assert {"engine_period", "engine_done", "engine_print"} <= set(ROOTS)


@pytest.mark.parametrize("root", ROOTS)
def test_reaches_nothing_else(root: str) -> None:
    names = reachable(FUNCTIONS, [root], ELSEWHERE)
    strangers = [
        name for name in names if not OURS.fullmatch(name) and not ELSEWHERE.fullmatch(name)
    ]
    assert not strangers


@pytest.mark.parametrize("root", ROOTS)
def test_no_unknown_calls(root: str) -> None:
    names = reachable(FUNCTIONS, [root], ELSEWHERE)
    ours = [name for name in names if OURS.fullmatch(name)]
    assert not {name: FUNCTIONS[name].indirect for name in ours if FUNCTIONS[name].indirect}


@pytest.mark.parametrize("root", ROOTS)
def test_stack_is_limited(root: str) -> None:
    """There is no recursion, and it all fits in a small part of a thread's stack."""
    assert deepest(FUNCTIONS, root, ELSEWHERE) < 4096
