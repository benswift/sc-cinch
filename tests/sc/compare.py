"""Render a score with both engines and require the same samples and messages."""

import difflib
import re
from pathlib import Path

import numpy as np

from sc.osc import Score
from sc.render import SAMPLE_RATE, SC_CINCH, SCSYNTH, Render, render

# What scsynth prints about its progress.
PROGRESS = re.compile(r"^(start time |nextOSCPacket |\s*$)")


# Differences in wording: a pattern, and what to put in its place.
WORDING = [
    # sc-cinch says which node was missing.
    (re.compile(r"^Warning /n_order Node -?\d+ not found$"), "Warning Node not found"),
    (re.compile(r"^(FAILURE IN SERVER /\w+) target Node"), r"\1 Node"),
]


def messages(result: Render) -> list[str]:
    lines = [line for line in result.log.splitlines() if not PROGRESS.match(line)]
    for pattern, replacement in WORDING:
        lines = [pattern.sub(replacement, line) for line in lines]
    return lines


def difference(ours: Render, theirs: Render) -> str | None:
    """The first difference between two renders, described for a person."""
    if messages(ours) != messages(theirs):
        changes = difflib.unified_diff(
            messages(theirs), messages(ours), "scsynth", "sc-cinch", n=3, lineterm=""
        )
        return "the engines print different things\n" + "\n".join(changes)
    if ours.samples.shape != theirs.samples.shape:
        return f"shapes {ours.samples.shape} and {theirs.samples.shape}"
    wrong = ours.samples.view(np.uint32) != theirs.samples.view(np.uint32)
    if not wrong.any():
        return None
    frame, channel = np.argwhere(wrong)[0]
    a, b = ours.samples[frame, channel], theirs.samples[frame, channel]
    return (
        f"{wrong.sum()} of {wrong.size} samples differ, first at frame {frame} "
        f"(block {frame // 64}) of channel {channel}: {a!r} from sc-cinch, {b!r} from scsynth"
    )


def same(
    score: Score, folder: Path, channels: int = 2, *options: str, rate: int = SAMPLE_RATE
) -> Render:
    """Require the engines to agree, and return what they rendered."""
    theirs = render(SCSYNTH, score, folder, channels, *options, rate=rate)
    ours = render(SC_CINCH, score, folder, channels, *options, rate=rate)
    problem = difference(ours, theirs)
    assert problem is None, problem
    return theirs
