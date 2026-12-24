# Cinch for real-time audio

These notes come from writing sc-cinch's audio engine in
[Cinch](https://cinch.systems/). They cover the compiler revision in
`tools/cinch-revision`, built from its Rust seed. Try a small program before
relying on them with another revision.

An audio thread has about a millisecond to compute each block of samples, and a
late block is an audible click. Code on that thread can't wait for another thread,
open a file or ask the operating system for memory. The compiler checks some of
this, and `tests/test_audio_path.py` checks the rest in the machine code.

## Speed

This is the processor time that scsynth 3.13.0 and sc-cinch take to render the
same scores with the same plugins, on one core of an AMD Threadripper 7960X. The
figures are nanoseconds per unit generator per block: the median of five runs, with
the range in brackets.

| Synths | Block size | scsynth | sc-cinch |
| --- | --- | --- | --- |
| 40 of 103 units | 64 | 5.70 (5.49 to 5.75) | 4.71 (4.49 to 4.99) |
| 1,000 of 4 units | 64 | 17.3 (16.9 to 17.7) | 19.9 (19.5 to 20.2) |
| 200 of 4 units | 1 | 3.52 (3.39 to 3.61) | 2.99 (2.74 to 3.13) |

With blocks of 64 the plugins do most of the work, and both engines call the same
ones. Each of the 1,000 synths costs sc-cinch about 10 ns more per block. That may
be down to how a synth is laid out in the cache, which hasn't been checked.

`cinch build` doesn't optimise by default. Without `--opt-level 3` the figures for
sc-cinch are 6.88, 30.2 and 13.4 ns. The option takes a build from 10 seconds to 20.

## An effect for the audio thread

The type of a Cinch function lists its effects. `src/memory.cinch` names the effect
of audio code, and the functions that read and write the engine's memory have it:

```cinch
effects Engine = [Foreign AudioThread]
```

A function whose only effect is `Engine` can't call one that has `IO`. This is the
error for calling C's `puts`:

```text
cinch: 6:1: effect rows do not match: [Foreign AudioThread#150] vs [IO, ..?r172] (in puts.cinch)
```

`Foreign` is one of the compiler's own effects. A program can also declare a new
one, and `effect Engine` gave the same checks with slower code. A handler can
suspend a call that has a declared effect, so the compiler tests for that after
each call that isn't inlined. The last row of the table took 4.28 ns with a
declared effect and 2.85 ns with `Foreign`, from the same source. In an earlier
version of the walk through the tree, the test also came after tail calls, so the
stack grew with the number of nodes. Small programs with the same shape didn't do
that.

The type checker takes all `Foreign` effects to be the same, so audio code can call
a function with `[Foreign Lib]`. The control side imports its C functions with
`[IO]` for that reason.

## Heap allocation

A function's effects don't say whether it uses the heap. These are the checks that
were tried:

| Check | Result |
| --- | --- |
| `#[no-alloc]` | accepts a call to a function that allocates |
| `#[alloc("bounded(0)")]` | rejects loops, and accepted a `Nat` multiplication that allocated |
| `CINCH_ALLOC_STATS=1` | counts the heap blocks that a run uses, on all threads |
| following calls in the machine code | finds every function that can run |

The tests use the last two. Rendering 10 seconds has to use as many heap blocks as
rendering 0.1 seconds, and `tests/test_audio_path.py` follows every call from the
functions that C can call.

Audio code doesn't use these, because they allocate:

- `Int` and `Nat`, which have no size limit
- a pair that is returned to a `do` block and taken apart there, as in
  `(a, b) <- both p`
- an `Option` returned by a function with a declared effect. With `Foreign` it stays
  in registers.

## Loops and the stack

A loop is a function that calls itself, and the compiler has to prove that it ends.
This one is an error, because `count` could be negative:

```cinch
fill: Ptr F32 -> I64 -> F32 -> Engine Unit
fill p count x =
  if word/eq count 0 then ()
    else do
      poke p x
      fill (at p 1) (word/sub count 1) x
```

It compiles with `#[decreases(count)]` and `word/gt count 0`. Every loop on the
audio thread therefore has a limit. The walk through the tree stops after a number
of steps that depends on how many nodes there are. `#[diverges]` turns the proof
off, and the audio modules don't use it.

The proof knows what the `I64` primitives do and doesn't look inside other
functions. `src/word.cinch` gives the primitives new names for that reason, where
wrapping them in functions would have been more usual.

A function that calls itself last is compiled to a loop. `#[stack("constant")]`
should check that, but it rejects a recursive call inside a `do` block, which is how
every loop with an effect is written, `fill` included. The test looks for recursion
in the machine code instead, and adds up the stack frames. The deepest path takes
552 bytes, not counting the plugins.

## State machines

A synth can be paused, woken, ended or freed, in any order, including while it
runs. `src/lifecycle.cinch` describes this with a `machine` declaration, which gives
the starting state and the actions:

```cinch
machine Synth
  state = Life
  init = Life { phase = Awake, constructed = False, running = False, freed = False }
  actions = [pauses, wakes, ends, frees, starts, stops]
  fair = [starts, stops]

#[invariant(Synth)]
memory-outlasts-run: Life -> Bool
memory-outlasts-run s = not (s.running && s.freed)
```

The compiler tries the actions in every order each time it checks the program.
Without the rule that a running synth isn't freed until its next turn, the build
fails and prints the steps that lead there. Line breaks have been added:

```text
cinch: 101:1: temporal safety violation in `lifecycle.Synth` (invariant `memory-outlasts-run`): `always (memory-outlasts-run)` is falsified at State 9:
  State 0 (init): Life { phase = 0, constructed = False, running = False, freed = False }
    --[starts]-->  (changed: constructed: False -> True, running: False -> True)
  State 1: Life { phase = 0, constructed = True, running = True, freed = False }
    --[frees]-->  (changed: freed: False -> True)
  State 2: Life { phase = 0, constructed = True, running = True, freed = True }
```

It can also check that something happens eventually, such as a synth being freed once
it has been told to end. The audio thread calls the same `pausing`, `waking` and
`ending` functions as the model. The rest of the model is a description of the
engine, and nothing checks that the two match.

## Memory shared with C

SuperCollider's plugins read and write the engine's structs directly.
`native/layout.cpp` prints the offset of each field as a Cinch module, and an
address has the type of what is stored there:

```cinch
units: Ptr Graph -> Ptr (Ptr (Ptr Ugen))
units p = offset p 128
```

Passing a node where a unit generator is needed is a type error, and the types cost
nothing at run time. Nothing checks that an address is valid.

Cinch can't call a C function through a pointer, so each call to a unit generator
goes through a C function of two or three instructions.

Memory from the pool and batches of commands have linear types, whose values have
to be used exactly once. Losing one is a type error:

```text
cinch: 5:6: multiplicity %1: p must be used exactly once on every path, but is never used (in never.cinch)
```

## Syntax and names

- `F32` and the other fixed-width types have no `+`. The function names say what
  happens on overflow, as in `wrapping-add-i64`.
- `data`, `resume`, `spec`, `own`, `proof`, `handle`, `component`, `meta` and
  `forget` are keywords. `Code`, `Unit`, `Name`, `Query` and `Task` are taken.
- In a `do` block, indent `else` further than its `if`. A `let` there can't have a
  type annotation.
- `map` and the folds take pure functions only, so a loop with effects is written
  as a function.
- `cinch check` finds type errors. Errors in inline LLVM only show up in
  `cinch build`.

## Possible compiler bugs

- A program can crash when a `case` matches on an enum that another `case` chose.
  [Podunk's notes](https://github.com/benswift/podunk/blob/main/CINCH.md) have a
  program that shows it, which crashes with this revision too. The functions here
  that decode an enum from a number aren't affected, because each branch is a plain
  constructor.
- `#[no-alloc]` and `#[alloc("bounded(0)")]` accept functions that allocate, as
  described above.
- A type of your own called `Task` gives an error about linear values. The error
  doesn't mention that the name is taken.
- When a machine fails a check, the steps show an enum as a number.
- In one failed liveness check, the steps didn't go through the state that the
  property starts from.
