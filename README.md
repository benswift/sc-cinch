# sccinch

sccinch is an audio engine for [SuperCollider](https://supercollider.github.io/)
written in [Cinch](https://cinch.systems/). It does the job of `scsynth`: it takes
OSC commands, runs a tree of synths and writes sound. The unit generators are
SuperCollider's own, loaded from its plugin libraries.

The project is an experiment in using Cinch for real-time work, and
[CINCH.md](CINCH.md) has the findings so far.

It's an independent reimplementation, written without consulting the engine
source. What it does comes from the public plugin headers, the documentation, and
the way the `scsynth` program behaves.

## Current status

sccinch plays live through [JACK](https://jackaudio.org/) and takes commands over
UDP and TCP. It also renders scores to sound files, as `scsynth -N` does.

- Synths, groups, control and audio buses, buffers and buffer generators work,
  along with done actions, variants, bundles with times, completion messages and
  seeded noise. So do notifications, queries and the messages that synths send.
- Buffers can read and write sound files, and synths can stream them from and to the
  disk.
- The FFT units work. Their Fourier transforms come from [FFTW](https://www.fftw.org/),
  as they do in `scsynth`.
- Plugins can have commands of their own (`/u_cmd`, `/cmd`), do slow work on another
  thread and send messages between threads.
- The scopes of `sclang` don't work yet. They read buses and buffers from shared memory.
- It has only run on x86-64 Linux, with the plugins from SuperCollider 3.13.0. The
  live server works with JACK and with PipeWire, but hasn't played to a real sound card.

The tests render the same scores with both engines and require every sample and
every error message to match. They also run both as live servers, send them the same
commands and require the same replies. Some of the scores and commands are random,
and `mise run search` tries thousands of new ones. `mise run pauses` slows one server at a
time, to find tests that depend on timing. Most of the live servers have a stand-in for a
sound card, and `mise run jack` gives them JACK instead. `mise run bench` compares the
speed of the two engines.

## Build and run

On x86-64 Ubuntu 26.04, install [mise](https://mise.jdx.dev/) and these packages:

```sh
sudo apt install curl git build-essential clang-21 supercollider-server supercollider-dev \
    jackd2 jack-example-tools
```

Then build the Cinch compiler and sccinch, and run the tests:

```sh
export SC_ROOT=/usr
mise trust
mise install
mise run setup
mise run test
```

Without root, leave out the packages and `SC_ROOT`, and `mise run setup` unpacks
Clang, SuperCollider and JACK in `.work/`. The libraries that they use have to be on
the computer already: libdbus, libedit, libjack, libsndfile, libX11 and libxml2.

The command line is the same as `scsynth`'s. This starts a server on UDP port 57110,
which needs a JACK server to be running. For TCP use `-t`, with or without `-u`:

```sh
.work/sccinch -u 57110 -o 2
```

And this renders a score. Where it says `_` there can be a sound file to play into the
input buses:

```sh
.work/sccinch -N score.osc _ out.wav 48000 WAV float -o 2
```

If SuperCollider is in `.work/`, add `-U .work/sc/usr/lib/SuperCollider/plugins`.

The outputs are connected to the sound card unless `SC_JACK_DEFAULT_OUTPUTS` says
otherwise, and the inputs unless `SC_JACK_DEFAULT_INPUTS` does.

SuperCollider's own client, `sclang`, can start sccinch in place of `scsynth`, and use it
to render scores:

```supercollider
Server.program = "/path/to/.work/sccinch";
Score.program = Server.program;
s.boot;
```

It prints an error about `_ServerShmInterface_connectSharedMem` and goes on. That is the
shared memory that scopes and `Bus.getSynchronous` need.

## Differences from scsynth

These are deliberate. In most of them, `scsynth` 3.13.0 crashes, uses memory that it
shouldn't or loses track of something.

| Command or event | scsynth | sccinch |
| --- | --- | --- |
| placing a node beside the root group, or replacing the root | the node is never reached again | error |
| `/n_before` or `/n_after` with a node as its own target | the node is never reached again | nothing happens |
| moving a group into itself | crashes | error |
| `/n_order` with the target among the nodes to move | the target is never reached again | the nodes end up in the order given |
| replacing a node, with an ID that another node has | the first node can't be found by its ID | error, and the node stays |
| done action 14 in the root group | the root group stops | the root group is emptied |
| pausing a synth and waking it again before its first block | the synth stays paused | the synth runs |
| pausing a synth twice before its first block | crashes when the synth wakes | the synth wakes |
| a synth that ends or pauses itself while its units are set up | the synth goes on | it ends or pauses after its first block |
| `/n_trace` in the block in which a synth ends or pauses itself, or ends its group | what was traced goes on | it ends or pauses |
| an asynchronous command from a plugin that gives no function to clean up with | crashes | works |
| a plugin that sends a message between threads, in a score | crashes | the message arrives at once |
| the completion message of a plugin's asynchronous command, in a score | carried out while the plugin's function waits | carried out when the function has returned, and before the next block if a synth started the command |
| `/n_fill` | the last value is read as zero | the last value is read |
| a buffer number that is out of range | acts on buffer 0 | error |
| an argument of the wrong type | read as zero | error |
| a damaged synth definition | crashes | error |
| `/d_freeAll` | uses memory that it has freed, and may crash later | each definition goes after its last synth |
| a bundle inside a bundle | read as another command | carried out |
| replacing a node | clients don't hear that it has ended | `/n_end` |
| `/n_order` | clients don't hear that the first node has moved | `/n_move` for each node |
| `/tr`, `SendReply` and messages about nodes, all from one block | sorted by kind: a synth's `/tr` comes before its `/n_go` | in the order that things happened |
| `/g_dumpTree` while the root group is paused, or twice at once | nothing is printed, or only one tree | each tree is printed |
| `/b_alloc` when there isn't enough memory | no reply | `/fail` |
| `/b_alloc` with a negative number of frames and of channels | a buffer with a negative size | `/fail` |
| `/d_loadDir` with a symbolic link to nowhere in the folder | the folder's definitions aren't loaded | the link is skipped |
| a definition with the same name as a variant of another | the variant is lost | the variant can be used once the definition is freed |
| two definitions with a variant of the same name | the newer variant is lost | the newer variant can be used once the older one is freed |
| `/s_getn` with a negative count | a reply that can't be decoded | error |
| `/b_allocRead` when there is nothing to read | the buffer goes on using memory that was freed | the buffer is empty |
| `/b_read` to a frame after the buffer's end | the buffer's sample rate becomes 0 | nothing happens |
| `/b_read` to a negative frame | writes to memory outside the buffer | nothing happens |
| `/b_read` into a buffer that has no memory | the buffer's sample rate becomes infinite | error |
| `/b_readChannel` with more or fewer channels than the buffer has | samples end up in the wrong place, or it hangs or crashes | error |
| a negative channel, for `/b_readChannel` or `/b_allocReadChannel` | reads memory outside the file's samples | error |
| a channel that isn't an integer | every channel is read | a float is rounded down, and anything else is an error |
| a completion message where a frame or a number of frames could be | ignored | carried out |
| `/b_write` from a negative frame | writes memory outside the buffer to the file | starts at frame 0 |
| `/b_write` after `/b_read` | the file gets the sample rate that the buffer had before the `/b_read` | the file gets the buffer's sample rate |
| `/b_write` or `-N` with samples far beyond 1 or -1 as µ-law or A-law | crashes | clips them |
| `/b_write` with a format that can't be written | a file with the same name is emptied | the file stays |
| `/b_write` when the disk fills up | `/done` | `/fail` |
| `-N` when the disk fills up, or for a WAV or AIFF file of more than 4 GB | ends with status 0 and a damaged file | says why, and ends with status 1 |
| `-N` with a file that it can't open, or an input file with more channels than there are buses for | crashes | says why, and ends with status 1 |
| `/b_alloc` with a sample rate | ignored | used |
| a unit that asks for more than 2 GB of real-time memory | can crash | the unit gets none, and says so as it does for less |
| `Convolution` with a size that isn't a power of two | crashes | silent, and the plugin prints an error |
| an FFT of 8 samples, or with a window of 8 | crashes | works |
| `/notify` over TCP | all connections count as one client, which stays registered when they end | each connection is a client, and its ID is free again when it ends |
| a TCP client that doesn't read its replies | nobody gets an answer | its commands wait, and it loses its connection if there is too much for it |
| a packet of more than 8 MB over TCP | carried out | the connection ends, because the packet could use up the server's stack |
| a TCP client that hasn't given the password yet (`-p`) | nobody else gets an answer | the others go on |
| the end of a connection that gave no password or a wrong one | crashes | the others go on |
| `-P sounds`, for files in `sounds-old` or a pattern that matches `..` | clients can use them | clients can't use them |
| a path that is empty or ends in `..`, with `-P` | can end with part of an earlier path | ends there |
| `-P` with an empty name | no limit | error |
| starting without `SC_JACK_DEFAULT_OUTPUTS` and `SC_JACK_DEFAULT_INPUTS` | connected to nothing | connected to the sound card |

sccinch also uses its own name in `/version.reply`, `-v` and JACK. `-C 0` has no effect,
because times always follow the system's clock. sccinch prints why it can't read a
definition, and `/fail` says what is wrong with an unknown add action or sound file format,
where `scsynth` says `failed`. In a path for `/d_load`, a `?` stands for one character, and
for one byte in `scsynth`.

sccinch ends as soon as everything that came before `/quit` is done. `scsynth` needs some
ten milliseconds more, and carries out what arrives in that time.

After JACK skips a period, bundles can start up to a millisecond out of place for the
next few seconds, because JACK's estimate of when each period begins has to settle
again. `scsynth` is accurate again within a second.

A definition can still crash a plugin, as it can in `scsynth`: by giving a unit too few
inputs, because plugins don't say how many they expect, or when an `FFT` uses a `LocalBuf`
and there was no memory for `MaxLocalBufs`.

In a score, `DiskOut` can lose samples, as it does in `scsynth`. It writes from a thread
of its own, which a score doesn't wait for.

## Licence

[MIT](LICENSE), by Ben Swift.

SuperCollider, its plugins and FFTW are under the GPL. This repository has none of
their files and there are no binary releases. A build uses SuperCollider's headers,
links to FFTW and loads the plugins, so check what the GPL asks of you before you pass
one on.
