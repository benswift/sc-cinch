# sccinch

Read [README.md](README.md) for what this is, and [CINCH.md](CINCH.md) before
writing Cinch.

- This is a clean-room project. Never open the source of SuperCollider's engine
  or plugins, including the `server/` headers. The only sources are the plugin
  headers that `native/` includes, the published documentation, and what the
  `scsynth` binary does. When something isn't documented, write a score and
  compare. Don't fill a gap from memory of the engine's code.
- Use `mise exec --` for project commands. Run `mise run lint` and
  `mise run test` before a commit, and `mise run search` after changing how
  commands or nodes behave.
- Write tests in Cinch, as `#[test]` functions in `tests/*.cinch` with helpers in
  `tests/harness`. `mise exec -- sh tools/test.sh WORD` runs those with WORD in their
  names. After changing a test that uses live servers, run `mise run pauses`.
  After changing `native/jack.cpp`, run `mise run jack`.
- Audio code has the effect `Engine` and no other. It never waits, allocates from
  the heap or uses `#[diverges]`. Import C functions for the control side with
  `[IO]`: the type checker lets audio code call anything that has a `Foreign`
  effect. `tests/audio-path.cinch` checks the machine code.
- Follow upstream's `.work/cinch/design/coding-style.md`.
- When sccinch differs from scsynth on purpose, add it to the README's list and
  to a test.
- Put findings about Cinch in CINCH.md. Ben decides what goes upstream.
- The tables in CINCH.md come from `mise run bench`. Run it again after a change to
  what the audio thread or the live server does in a block or a command.
- Commit small increments locally with scoped subjects. Leave pushing to Ben.
