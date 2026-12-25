"""Send scsynth and sccinch the same messages, and compare what they say."""

import re
import time
from collections.abc import Sequence

from sc.live import Engine, all_replies
from sc.osc import Message
from sc.synthdef import SynthDef, synthdef_file

NODES = [1000, 1001, 1002, 1003]
GROUPS = [100, 101, 102]
MISSING = 77


def definitions() -> bytes:
    tone = SynthDef("tone", freq=440.0, amp=0.0, pan=[0.0, 1.0, 2.0])
    tone.out(0.0, tone.op("*", tone.ar("SinOsc", tone["freq"], 0.0), tone["amp"]))
    tone.variants = {"low": [110.0, 0.0, 0.0, 1.0, 2.0]}
    bare = SynthDef("bare")
    bare.out(0.0, bare.ar("DC", 0.0))
    ending = SynthDef("ending", action=2.0)
    ending.kr("Line", 0.0, 1.0, 0.0, ending["action"])
    talker = SynthDef("talker")
    talker.kr("SendTrig", talker.kr("Impulse", 0.0, 0.0), 3.0, 1.5)
    name = [float(ord(letter)) for letter in "/hey"]
    talker.kr("SendReply", talker.kr("Impulse", 0.0, 0.0), 12.0, 4.0, *name, 1.5, 2.5)
    return synthdef_file([tone, bare, ending, talker])


DEFINITIONS = definitions()


def quiet_definition(name: str, unit: str = "DC", **controls: list[float]) -> SynthDef:
    definition = SynthDef(name, **controls)
    definition.out(0.0, definition.ar(unit, 0.0))
    return definition


OTHER = synthdef_file([quiet_definition("other")])

# scsynth uses memory after freeing it if it gets /d_freeAll, and crashes later.
FORGET: Message = ("/d_free", "tone", "bare", "ending", "talker")

type Pair = tuple[Engine, Engine]


def reset(pair: Pair) -> None:
    """Go back to a server with nothing in it but the definitions."""
    for engine in pair:
        engine.send(("/n_run", 0, 1), ("/g_freeAll", 0), ("/c_fill", 0, 16, 0.0), FORGET)
        engine.send(("/d_recv", DEFINITIONS), *(("/b_free", i) for i in range(3)))
    all_replies(*pair)
    for engine in pair:
        engine.skip_printed()


def steady(reply: Message) -> Message:
    """Leave out the parts of a reply that are never the same twice."""
    return (*reply[:6], reply[8]) if reply[0] == "/status.reply" else reply


SLOW = [
    *("/b_alloc", "/b_allocRead", "/b_allocReadChannel", "/b_read", "/b_readChannel", "/b_write"),
    *("/b_gen", "/d_load", "/d_loadDir", "/notify"),
]
"""Commands that can fail in a server's own time."""


def queue(reply: Message) -> str:
    """What kind of thing a server sent. Each kind is in order, but there is no telling
    how the kinds will be mixed."""
    if re.fullmatch(r"/n_(go|end|on|off|move|info)", reply[0]):
        return "nodes"
    if reply[0] in ("/done", "/synced", "/d_removed"):
        return "jobs"
    if reply[0] == "/fail" and reply[1] in SLOW:
        return "jobs"
    return "synths" if reply[0] in ("/tr", "/hey") else "answers"


def sort_out(replies: list[Message]) -> dict[str, list[Message]]:
    kinds: dict[str, list[Message]] = {}
    for reply in replies:
        kinds.setdefault(queue(reply), []).append(steady(reply))
    return kinds


def lines(text: str) -> list[str]:
    """What a server printed. scsynth prints from more than one thread, so the order
    varies."""
    # sccinch says which node was missing.
    plain = re.sub(r"^Warning Node -?\d+ not found$", "Warning Node not found", text, flags=re.M)
    # The tests send these to find out when a server has finished.
    return sorted(line for line in plain.splitlines() if not line.startswith('[ "/sync"'))


def printed(pair: Pair) -> tuple[list[str], list[str]]:
    """What the servers have printed, once they agree or enough time has passed."""
    theirs, ours = "", ""
    for _ in range(50):
        theirs, ours = theirs + pair[0].printed(), ours + pair[1].printed()
        if lines(theirs) == lines(ours):
            break
        time.sleep(0.02)
    return lines(theirs), lines(ours)


def same(pair: Pair, *steps: list[Message]) -> list[Message]:
    """Send the messages of each step, and require the same answers. What a server does
    in its own time is only in order when a step is over."""
    heard: list[Message] = []
    for step in steps:
        for engine in pair:
            engine.send(*step)
        theirs, ours = all_replies(*pair)
        assert sort_out(ours) == sort_out(theirs), step
        heard += theirs
    theirs_said, ours_said = printed(pair)
    assert ours_said == theirs_said, f"scsynth: {theirs_said}\nsccinch: {ours_said}"
    return heard


def together(pair: Pair, *messages: Message) -> list[Message]:
    """Send some messages for a server to carry out at one moment, and require the same
    answers."""
    for engine in pair:
        engine.send_bundle(None, *messages)
    return same(pair, [])


def loaded(
    engines: Sequence[Engine], command: Message, names: list[str]
) -> list[tuple[list[Message], list[str]]]:
    """What each server says to a command, and which of some definitions it has
    afterwards."""

    def ask(*messages: Message) -> list[list[Message]]:
        for engine in engines:
            engine.send(*messages)
        return all_replies(*engines)

    # scsynth reads the files of a folder in no particular order.
    said = [sorted(replies, key=str) for replies in ask(command)]
    made = ask(*(("/s_new", name, 1000 + i, 0, 0) for i, name in enumerate(names)))
    started = [{reply[1] for reply in replies if reply[0] == "/n_go"} for replies in made]
    found = [[name for i, name in enumerate(names) if 1000 + i in ids] for ids in started]
    ask(("/g_freeAll", 0), ("/d_free", *names))
    # They explain differently what is wrong with a file.
    for engine in engines:
        engine.printed()
    return list(zip(said, found, strict=True))
