# Cinch for real-time audio

These notes come from writing sccinch in [Cinch](https://cinch.systems/). They cover
the compiler revision in `tools/cinch-revision`, built from its Rust seed. Try a
small program before relying on them with another revision.

An audio thread has about a millisecond to compute each block of samples, and a
late block is an audible click. Code on that thread can't wait for another thread,
open a file or ask the operating system for memory. The compiler checks some of
this, and `tests/audio-path.cinch` checks the rest in the machine code.

The control thread answers clients. It should take a few milliseconds at most,
whatever else the server is doing.

## Speed

`mise run bench` times sccinch and scsynth 3.13.0 side by side, with the same
plugins. These figures are from an AMD Threadripper 7960X that was doing other work
too.

Rendering a score takes this much processor time, in nanoseconds per unit generator
per block. Each figure is the median of nine runs, with the range in brackets.

| Synths | Block size | scsynth | sccinch |
| --- | --- | --- | --- |
| 40 of 103 units | 64 | 6.25 (6.05 to 6.38) | 5.02 (4.82 to 5.11) |
| 800 of 8 units, newest first | 64 | 34.71 (34.54 to 34.92) | 34.38 (34.21 to 34.58) |
| 800 of 8 units, in no order | 64 | 36.96 (36.58 to 37.25) | 34.54 (34.29 to 34.92) |
| 1,000 of 4 units, newest first | 64 | 18.33 (17.93 to 18.53) | 18.27 (18.13 to 18.53) |
| 1,000 of 4 units, in no order | 64 | 24.00 (23.60 to 24.33) | 19.13 (18.67 to 19.33) |
| 200 of 4 units | 1 | 3.83 (3.70 to 4.22) | 2.97 (2.84 to 3.15) |

With blocks of 64 the plugins do most of the work, and both engines call the same
ones.

JACK asks for 64 samples at a time, which last 1,333 microseconds. The next table shows
how many microseconds after the start of such a period they are ready. The figures are
the median, the 99.9th percentile and the longest of about 22,500 periods.

| With | scsynth | sccinch |
| --- | --- | --- |
| no synths | 60, 62, 70 | 58, 62, 75 |
| 800 synths | 282, 291, 323 | 279, 289, 303 |
| 800 synths, and 2,000 more a second | 293, 302, 329 | 290, 304, 316 |
| 800 synths, and slow jobs | 281, 311, 327 | 279, 297, 328 |

JACK reported no dropouts, and neither audio thread ever stopped to wait for something.
scsynth's had one page fault and sccinch's none. The longest time changes from run to run.
In another run it was 472 microseconds for scsynth and 555 for sccinch, also without
dropouts. Both had real-time priority, and each shared its core with a program that never
stops, because an idle core of this machine can take a millisecond to wake up. With
ordinary priority on the same cores, the engines had between 11 and 38 dropouts in six
seconds.

The next table is about a synth that a client sends while the server is doing a slow
job. It shows how many milliseconds later than usual the synth starts, and how many it
takes until the client hears that it has. These are the median and the longest of 20.

| During | scsynth starts late | scsynth tells | sccinch starts late | sccinch tells |
| --- | --- | --- | --- | --- |
| nothing | 0.2 (at most 1.0) | 0.9 (at most 1.3) | -0.1 (at most 1.0) | 0.8 (at most 1.5) |
| `/b_alloc`, 20 million frames | 0.0 (at most 1.0) | 22.6 (at most 27.6) | 0.0 (at most 1.0) | 0.8 (at most 1.4) |
| `/b_gen`, 20 million frames | 0.0 (at most 1.0) | 259.2 (at most 263.7) | 0.0 (at most 1.0) | 0.9 (at most 1.4) |
| `/b_free`, 20 million frames | -0.1 (at most 0.7) | 1.3 (at most 5.4) | 0.0 (at most 1.0) | 0.8 (at most 1.3) |
| `/d_recv`, 200 definitions | 0.0 (at most 1.0) | 1.1 (at most 1.6) | 0.5 (at most 2.3) | 3.4 (at most 5.4) |

The synth starts on time in both engines. scsynth doesn't tell the client until the job
is done, and sccinch tells it during the job. The thread that does so also reads
definitions, for a millisecond at a time, and that adds 2 to 3 ms.

`cinch build` doesn't optimise by default. Without `--opt-level 3`, the 1,000 synths of 4
units take twice as long, and those with blocks of one sample take 6.7 times as long. The
option takes a build from 13 seconds to 32.

LLVM inlines a function that has one caller, however long it is. What a synth does in its
first block became part of what it does in every block, and the registers that this
needed were saved each time: 12% more processor time with blocks of one sample.
`#[inline(never)]` on the part for the first block took that away.

LLVM doesn't use vector instructions for a loop that reads and writes memory through
addresses. They're only numbers in the code that it gets, so it can't tell whether two
arrays overlap, and it reports `cannot identify array bounds`. `src/fourier.cinch`
multiplies eight samples at a time in inline LLVM instead, which takes about 10% off the
time for scores that are full of Fourier transforms.

While a synth plays, the engine has the processor fetch the start of the next one from
memory. That took 8 to 20% off the time for scores with many small synths in no order.
The library has `prefetch-read` for this, but its effect is `MVar`, so audio code can't
call it, and `src/memory.cinch` has its own.

Whether a short loop lies across two lines of the cache can make a difference of a cycle
each time round. For the loop over a synth's units that was up to 5% of the time, and any
change of the program could move it. Cinch can't align a loop, but it passes its code to
clang, which can. `tools/build.sh` sets a variable for that.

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
each call that isn't inlined. With blocks of one sample, the same source took half
as long again. In an earlier version of the walk through the tree, the test also came
after tail calls, so the stack grew with the number of nodes. Small programs with the
same shape didn't do that.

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
rendering 0.1 seconds, and `tests/audio-path.cinch` follows every call from the
functions that C can call.

Audio code doesn't use these, because they allocate:

- `Int` and `Nat`, which have no size limit
- a pair that is returned to a `do` block and taken apart there, as in
  `(a, b) <- both p`
- an `Option` returned by a function with a declared effect. With `Foreign` it stays
  in registers.
- a value of a type like `At (Ptr Node) | Leaving (Ptr Node)`, which doesn't fit in 64
  bits. The walk through the tree puts both in one number instead. With the plain type,
  every step takes a heap block. Scores with many small synths then take 6 to 18% more
  processor time, and 80% more with blocks of one sample.

An instance of `Represent` can have the compiler store such a type as one number. In a trial
the walk used `At` and `Leaving` that way, without heap blocks and as fast as by hand. The
blocks came back with a third constructor for the end of the walk. The code still does it by
hand. The reference for this revision says that `Represent` isn't implemented, and a program
that takes the `length` of a list stored this way doesn't compile until
[pull request 401](https://github.com/iand675/cinch/pull/401) is merged. The instance also
needs laws, which the compiler takes as given.

The control side uses ordinary lists, and they are its largest cost. A reply to `/b_getn`
with 13,000 samples takes 1.9 ms there, and 0.18 ms in scsynth. Each sample goes through
several lists on its way and uses seven heap blocks, and 70% of the time is spent on
allocating and releasing. Writing the message into one `data/bytes-builder`, instead of
joining the four bytes of each number, saved two blocks a sample and a quarter of the
time. Loading 200 definitions of 60 units takes 38 ms, and 4 ms in scsynth, also because
of heap blocks.

Cinch reserves about 64 GB of addresses for its heap. An idle server that locks its
memory with `mlockall` took up 1.2 GB for that reason. With `MCL_ONFAULT`, which locks a
page once something uses it, it takes 141 MB.

Allocating on a thread that C started can also corrupt the heap, because the generated
code uses the main thread's heap ([#379](https://github.com/iand675/cinch/issues/379)).
The program in that report crashed or hung in all of 60 runs here, and in none of 60
with `CINCH_HEAP_LIMIT=4G`.

## Large input

Some commands took time that grew with the square of their size, and a few could end the
server. The causes were in how the library's lists and maps work:

- `append`, `concat`, `concat-map`, `intersperse`, `replicate`, `span`, `split-at` and
  `take` use about 50 bytes of stack for each item, and so does `traverse` with `Result`.
  The main thread has 1 GB of stack, and a task has 8 MB. A file with a definition of
  300,000 units ended the server, because a task reads the files. `foldl` and `reverse`
  need no stack. This is also why sccinch takes no packets of more than 8 MB.
- `data/map` is a tree that isn't balanced. Keys that go in in order turn it into a list,
  and deletions can make it deeper. The server has a map of the batches that are on their
  way, by numbers that go up. `data/hash-map` is balanced, and took a bundle of 2,700
  messages from 121 ms to 11 ms.
- The library has no hash for an `I64`, so `src/keys.cinch` has one. The one for a
  `String` uses `#[diverges]`, which doesn't go with tasks, so the map of definitions has
  numbers for their names. These are from SHA-256 and come in no order, which keeps an
  ordinary map from getting deep.
- `concat` copies its last list too. The function that takes bundles apart joined two lists
  and the result of calling itself, and copied the rest of the bundle at each step. With
  `append` it doesn't.
- A `let` is worked out even if the branch that's taken doesn't use it. One of them reversed
  a list for each message in a bundle. A score with 100,000 messages in one bundle took a
  minute to render, and takes a third of a second without that.

`/b_fill` made an entry for each sample at first. That took 140 ms for a million samples
and 1.9 GB of memory for ten million, and a client could end the server with a larger
number. Now an entry is about a row of samples, and ten million take 2.7 ms.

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

One loop can serve several callers by taking its body as a function, as `each-unit` in
`src/synth.cinch` does for three. The compiler makes a copy for each body, and the
machine code is the same as for loops written by hand. It stops copying after about six
though, without a message, and the other bodies then take a heap block for each call. In a
small program with twelve such loops, four did. An attribute that isn't documented,
`#[specialize]`, raised that to about twenty. So the audio modules have many short loops
that look alike. If the function takes any effect, with `[..e]` in its type, the compiler
makes one copy for all callers, and every body takes a heap block.

The proof covers the `I64` primitives, but the compiler doesn't look inside other
functions for it. `src/word.cinch` gives the primitives new names for that reason,
where wrapping them in functions would have been more usual. In
`#[decreases(limit - i)]`, `limit` has to be a parameter of the function, not a
constant from outside it.

A loop that took eight samples at a time got an error at first, because it went on while
`count` was above 0. That would have run past the end of an array whose length isn't a
multiple of eight. The compiler accepts it with `word/ge count 8`.

Functions that call each other need a proof as well. The server had one that started a
job, which could call one that ended a job, which called the first again to send the
reply. That never went round twice, but the compiler can't tell when both take the same
type. Now the last part of a job has a type of its own, and nothing in it can start a
job.

A function that calls itself last is compiled to a loop. `#[stack("constant")]`
should check that, but it rejects a recursive call inside a `do` block, which is how
every loop with an effect is written, `fill` included. The test looks for recursion
in the machine code instead, and adds up the stack frames. The deepest path takes
912 bytes, not counting the plugins.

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

Memory from the pool, batches of commands and open sound files have linear types,
whose values have to be used exactly once. Losing one is a type error:

```text
cinch: 5:6: multiplicity %1: p must be used exactly once on every path, but is never used (in never.cinch)
```

That makes sure that every file is closed, but not in which order. If a buffer writes a
file that it still has open, the old one has to be closed first, or its header replaces
the new one. A random test found that. A file that stays open in a buffer is a pointer in
one of SuperCollider's structs, and the type checker can't follow it there.

Code that only uses a file borrows it. The renderer has a record with the file it plays
and the one it writes, both borrowed, and passes the record through its loop. The record's
type has a region as a parameter for each file, so it can't be kept until after they are
closed.

## Types that only one module can make

With the option `-P`, clients can only use the files in one folder. `src/reach.cinch`
turns a path from a client into an `Allowed`, and the functions that open files take
nothing else. The module exports the type without its constructor, so other modules
can't make one:

```text
cinch: 701:12: constructor Allowed is not exported by reach: reach.Allowed is exported abstractly; write `export Allowed (..)` in reach to export its constructors (in src/command.cinch)
```

Changing the path in an `Allowed` that already exists is an error too.

## Slow jobs

Loading definitions and filling buffers can take longer than a client should have to
wait. Each job is one function that gives its steps in the order that they happen,
and the slow steps are operations of an effect:

```cinch
effect Slow
  slowly: Chore -> [Slow] Finding
```

A handler stores the rest of the job in a data structure:

```cinch
begin library job = handle run library job with Slow
  return product -> Finished product
  slowly wanted resume rest -> Waiting wanted rest
```

The control thread gives the chore to a task through a channel, and goes on
answering clients. It calls `rest` with the finding once that comes back. This works
for a job that has the effects `IO` and `Foreign`, with and without optimisation.

The task can still hold up the control thread, because the program's own thread runs
tasks too. When `main` calls `poll-cancel`, its thread takes a task that is ready and
stays with it until the task polls or waits, even if other threads have nothing to do.
A chore does neither, so clients could wait 250 ms for one that filled a big buffer.
Before each chore, the task therefore calls `poll-cancel` until `pthread_self` shows
that it's on another thread.

A task that waits for a channel takes about 0.1 ms to wake up. The control thread waits
that long for each finding before it goes on, and most chores are done by then. That took
the time for 50 small `/b_alloc`s from 130 ms to 13 ms.

A task can't have the effect `Engine`, and a `Bytes` can't go through a channel. An
address can, because the type checker sees it as a number. That lets a chore clear a
buffer, and nothing checks whether another thread is using it.

## Checks on tasks

The compiler checks that a task can be cancelled. If a loop in a task might not end,
it has to call `poll-cancel` or something like it each time round. This affects the
rest of the program too:

- A task can't use a function that is marked `#[diverges]` and doesn't check for
  cancellation. The standard library has about 1,600 functions with that mark. `sort-by`
  is one, and `fs/read` calls one.
- If a program starts a task and can reach such a function from anywhere, the
  compiler follows every value to see what the task could call. For sccinch that ran
  for more than six minutes without finishing, or stopped with an error about a
  function that the task doesn't call. When there is no such function to reach, the
  compiler skips this step.
- The loop has to come before its caller in the file. This program compiles, and with
  `main` first it's an error:

```cinch
#[diverges]
work: I64 -> [IO r, Cancel r] Result Unit Unit
work n = case poll-cancel () of
  True -> Ok ()
  False -> do
    ioSleep 10
    work n

main: [Async r, IO r, Cancel r] Int
main = do
  ended <- withScope (\s -> do
    t <- spawn s (work 0)
    joinAllOrCancel s t)
  case ended of
    Ok _ -> 0
    Err _ -> 1
```

- `recv-or-cancel` from `effect/channel` isn't enough, although the error suggests it.
  Call `poll-cancel` as well.

sccinch has loops of its own to read files, split text and format numbers. Each has a
limit, so it doesn't need the mark. Setting `CINCH_DEBUG_VIRAL_DIVERGES=1` prints the
functions that can reach one with the mark.

## Tests

The seed can't run tests. `cinch test` is a command of the self-hosted compiler, so the
tests use a nightly build of that. It finds the functions marked `#[test]`, runs each in a
process of its own, many at once, and gives each a time limit. A test that crashes or
hangs doesn't stop the others. It compiles 7,000 lines of tests in two seconds.

These needed something extra:

- The compiler takes one file. `tools/join.awk` puts the modules together, and
  `tools/setup.sh` compiles the parts of the library that they use beforehand.
- `effect/test/property` makes random values and looks for the simplest one that fails,
  but the check that it calls can't have effects. `tests/harness/property.cinch` uses its
  generators with checks that run servers.
- A test that prints more than 64 kB blocks until its time is up.
- `cinch bench` times functions of the program itself. `tests/bench.cinch` starts and times
  the two engines, as a test that only runs when it's asked for.
- `cinch lint` finds fault with code that is right. It takes `a && b` for an `if`, and
  suggests `a && b`.

The tests import 23 of the engine's modules, which have to compile with both compilers.
The self-hosted one rejects these, and the seed accepts them:

- an `opaque type` as the argument of another type, as in `Ptr Batch`. `data Batch`
  without any constructors works in both.
- an alias like `Engine` in the type of a `prim`, or imported from another module
- `let Box n = …` in a `do` block
- functions called `resolve`, `generate` or `record`
- a handler that passes a resumption to a function that takes one with effects

## Syntax and names

- `F32` and the other fixed-width types have no `+`. The function names say what
  happens on overflow, as in `wrapping-add-i64`.
- `data`, `resume`, `spec`, `own`, `proof`, `handle`, `component`, `meta` and
  `forget` are keywords. `Code`, `Unit`, `Name`, `Query` and `Task` are taken.
- In a `do` block, indent `else` further than its `if`. A `let` there can't have a
  type annotation.
- `map` and the folds take pure functions only. `src/loop.cinch` has a few that take any
  effect, with `forall (e: Row)` and `[..e]` in their types.
- The seed doesn't report imports, functions or fields that nothing uses. The self-hosted
  compiler's `cinch lint` reports unused names in an import list.
- Use `ignore` to drop a `Result`, because `_ <-` is an error.
- In a function's signature, the name after `Foreign` is a variable. In a data
  declaration it's fixed, so a type that stores a function with the effect `Engine`
  has a region as a parameter, as in `data Progress (r: Region)`.
- A module of your own called `text` hides the library's `text/binary`.
- `data/string` can't change capitals to small letters. `data/char` has
  `to-lower-ascii` for one character.
- A `case` can match on strings and whole numbers, but not on characters or `F32`
  numbers.
- `cos-f64` rounds some results differently from `cos` in the C library: 2 of 131,072
  while making a window for a transform. sccinch calls the C function there, because
  scsynth's windows match that one.
- `clock/monotonic-ns` counts from the start of the program, so its times can't be
  compared with those of C's `CLOCK_MONOTONIC`. `clock/wall-ns` gives the time of day.
- `f64-from-decimal` ends the program if the text isn't a number. `parse-float64` in
  `text/strconv` returns a `Result`.
- The functions of `effect/net` wait for one socket at a time, and for a millisecond at
  least. `src/sockets.cinch` calls the C library's `poll` instead, and the audio thread
  wakes it with an `eventfd`.
- `cinch check` finds type errors. Errors in inline LLVM only show up in
  `cinch build`.

## Possible compiler bugs

None of these affects sccinch. The seed has the ones in this list, in the revision used
here, which was the newest on 25 December 2026. Cinch's self-hosted compiler has the
first four in `970e0380`, from the same day.

- `#[no-alloc]` and `#[alloc("bounded(0)")]` accept functions that allocate, as
  described above.
- A handler can resume a continuation twice by passing it to a function first
  ([#403](https://github.com/iand675/cinch/issues/403)). The reference says in chapters 9
  and 10 that this is an error. This program compiles, and exits with 42:

  ```cinch
  effect Ask
    ask: [Ask] Int

  twice: (Int -> Int) -> Int
  twice f = f 0 + f 0

  main: Int
  main = handle ask + 21 with Ask
    return x -> x
    ask resume k -> twice k
  ```

- Two tasks can share a `Bytes` without any protection if it's inside a linear type
  ([#404](https://github.com/iand675/cinch/issues/404)). With
  `data %1 Packet | Packet Bytes`, a task can send a packet through a channel, keep the
  `Bytes` and write to it while the other task reads it. Without the `%1` it's an error,
  as the reference says.
- If an operand suspends or throws, the ones to its left run after it, or not at all.
  The reference says that they run from left to right. `say "first" + throw "stop"`
  prints nothing if `say` prints its argument. Steps of a `do` block run in order.
- A program can crash when a `case` matches on an enum that another `case` chose.
  [Podunk's notes](https://github.com/benswift/podunk/blob/main/CINCH.md) have a
  program that shows it. The functions here that decode an enum from a number aren't
  affected, because each branch is a plain constructor.
- An optimised program can free a value twice. By default a program links a finished
  copy of the library, and the compiler treats a function that calls it as one without
  effects, so LLVM can merge two calls that each return a new value. This program fails
  from `--opt-level 1` up. `CINCH_BASE_ARTIFACT=0` avoids it, and `tools/build.sh` sets
  that.

  ```cinch
  import data/string as string

  word: Bytes
  word = string/to-bytes "ab"

  main: [IO] Int
  main = do
    ioWrite word
    ioWrite word
    0
  ```

- A program that imports C's `memcpy` doesn't link. The generated code has a declaration
  of its own, and clang reports `invalid redefinition of function 'memcpy'`.
- Whether a loop in a task counts as one that can be cancelled depends on the order of
  the file, as described above.
- A lambda can't pass on a borrowed value that it is given. `map (\file -> size file) files`
  is a type error where `map size files` is right.
- A type of your own called `Task` gives an error about linear values. The error
  doesn't mention that the name is taken.
- When a machine fails a check, the steps show an enum as a number.
- When a liveness check fails, the steps may not go through the state that the property
  starts from.

The self-hosted compiler has three more in `970e0380`, which the seed doesn't:

- An effect in a guard gives a wrong result if the handler does anything after it
  resumes.
- If a handler resumes twice, the code after the operation can use a value of an affine
  type twice.
- It accepts a loop in a task that can't be cancelled
  ([#406](https://github.com/iand675/cinch/issues/406)).
