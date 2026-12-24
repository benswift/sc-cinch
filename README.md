# sc-cinch

sc-cinch is an audio engine for [SuperCollider](https://supercollider.github.io/)
written in [Cinch](https://cinch.systems/). It does the job of `scsynth`: it takes
OSC commands, runs a tree of synths and writes sound. The unit generators are
SuperCollider's own, loaded from its plugin libraries.

The project is an experiment in using Cinch for real-time work, and
[CINCH.md](CINCH.md) has the findings so far.

It's an independent reimplementation, written without consulting the engine
source. What it does comes from the public plugin headers, the documentation, and
the way the `scsynth` program behaves.

## Current status

sc-cinch renders scores to WAV files, as `scsynth -N` does. It has no live audio
or network server yet.

- Synths, groups, control and audio buses, buffers and buffer generators work,
  along with done actions, variants, completion messages and seeded noise.
- Commands that send a reply, read or write sound files, or go to a plugin
  (`/u_cmd`, `/cmd`) don't work yet. Neither do the FFT units.
- It has only run on x86-64 Linux, with the plugins from SuperCollider 3.13.0.

The tests render the same scores with both engines and require every sample and
every error message to match. Some of the scores are random sequences of
commands. `mise run search` tries thousands of new ones.

## Build and run

On x86-64 Ubuntu 26.04, install Git and [mise](https://mise.jdx.dev/).

```sh
mise trust
mise install
mise run setup
mise run test
```

`mise run setup` builds the Cinch compiler and unpacks SuperCollider 3.13 in
`.work/`, without root. To use an installed copy, set `SC_ROOT=/usr`.

The command line is the same as `scsynth`'s:

```sh
.work/sc-cinch -N score.osc _ out.wav 48000 WAV float -o 2 -U .work/sc/usr/lib/SuperCollider/plugins
```

## Differences from scsynth

These are deliberate. Each is somewhere that `scsynth` 3.13.0 crashes or loses
track of something.

| Command or event | scsynth | sc-cinch |
| --- | --- | --- |
| placing a node beside the root group, or replacing the root | the node is never reached again | error |
| `/n_before` or `/n_after` with a node as its own target | the node is never reached again | nothing happens |
| moving a group into itself | crashes | error |
| `/n_order` with the target among the nodes to move | the target is never reached again | the nodes end up in the order given |
| replacing a node, with an ID that another node has | the first node can't be found by its ID | error, and the node stays |
| done action 14 in the root group | the root group stops | the root group is emptied |
| `/n_fill` | the last value is read as zero | the last value is read |
| a buffer number that is out of range | acts on buffer 0 | error |
| an argument of the wrong type | read as zero | error |
| a damaged synth definition | crashes | error |

A definition can still crash a plugin by giving a unit too few inputs, because
plugins don't say how many they expect.

## Licence

[MIT](LICENSE), by Ben Swift.

SuperCollider and its plugins are under the GPL. This repository has none of
SuperCollider's files and there are no binary releases. A build uses
SuperCollider's headers and loads its plugins, so check what the GPL asks of you
before you pass one on.
