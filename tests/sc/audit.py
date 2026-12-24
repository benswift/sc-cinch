"""What a linked x86-64 program can do from some of its functions.

This follows every direct call and jump in the machine code, so it sees what the
compiler really produced, including code from the runtime.
"""

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

LABEL = re.compile(r"^[0-9a-f]+ <(.+)>:$")
BRANCH = re.compile(r"\t(call|jmp|j[a-z]+)\s+(.*)$")
TARGET = re.compile(r"<(.+?)(\+0x[0-9a-f]+)?>$")
FRAME = re.compile(r"\tsub\s+\$0x([0-9a-f]+),%rsp$")
PUSH = re.compile(r"\tpush\s")
TABLE = re.compile(
    r"\tmovslq \(%\w+,%\w+,4\),(%\w+)\n(.*\n)*.*\tadd\s+%\w+,\1\n(.*\n)*.*\tjmp\s+\*\1$"
)
"""A jump to one of the branches of a `case`, whose addresses are in a table."""


@dataclass
class Function:
    calls: set[str] = field(default_factory=set)
    """Functions that return here, so this one's stack frame is still in use."""
    jumps: set[str] = field(default_factory=set)
    """Functions that take this one's place on the stack."""
    indirect: list[str] = field(default_factory=list)
    """Calls through a pointer, which could go anywhere."""
    frame: int = 8
    """Bytes of stack, with the return address."""


def disassemble(program: Path) -> dict[str, Function]:
    listing = subprocess.run(
        ["objdump", "-d", "--no-show-raw-insn", "-w", program],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    functions: dict[str, Function] = {}
    name, current = "", Function()
    lines = listing.splitlines()
    for i, line in enumerate(lines):
        if label := LABEL.match(line):
            name = label[1]
            current = functions.setdefault(name, Function())
        elif PUSH.search(line):
            current.frame += 8
        elif frame := FRAME.search(line):
            current.frame += int(frame[1], 16)
        elif branch := BRANCH.search(line):
            kind, where = branch[1], branch[2]
            target = TARGET.search(where)
            if where.startswith("*"):
                if not TABLE.search("\n".join(lines[i - 8 : i + 1])):
                    current.indirect.append(f"{kind} {where}")
            elif target and kind == "call":
                current.calls.add(target[1])
            elif target and target[1] != name:
                current.jumps.add(target[1])
    return functions


def reachable(
    functions: dict[str, Function], roots: list[str], outside: re.Pattern[str]
) -> set[str]:
    """Everything that can run, not looking inside the functions that match `outside`."""
    found: set[str] = set()
    waiting = list(roots)
    while waiting:
        name = waiting.pop()
        if name in found:
            continue
        found.add(name)
        if name in functions and not outside.fullmatch(name):
            waiting += functions[name].calls | functions[name].jumps
    return found


def deepest(functions: dict[str, Function], root: str, outside: re.Pattern[str]) -> int:
    """The most stack that a function can use, not counting functions that match
    `outside`. Raises `RecursionError` if there is no limit."""
    known: dict[str, int] = {}
    active: list[str] = []

    def depth(name: str) -> int:
        if name in known:
            return known[name]
        if outside.fullmatch(name) or name not in functions:
            return 0
        if name in active:
            raise RecursionError(" > ".join([*active[active.index(name) :], name]))
        active.append(name)
        f = functions[name]
        below = max((depth(callee) for callee in f.calls), default=0)
        beside = max((depth(target) for target in f.jumps), default=0)
        active.pop()
        known[name] = max(f.frame + below, beside)
        return known[name]

    return depth(root)
