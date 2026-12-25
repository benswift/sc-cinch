#!/bin/sh
# Build what the tests need: the engine as .work/sccinch, .work/two-threads, which sends
# traffic through the engine's queues, the plugins that look at an engine from the inside,
# and a sound card with an exact clock. Set OPT_LEVEL=0 for a quicker build.
set -eu

out=.work
mkdir -p "$out/inspect" "$out/card" src/abi

compile() {
    clang++ -std=c++20 -O2 -Wall -Wextra -Werror -Wno-invalid-offsetof -Wno-unused-parameter \
        -isystem "$SC_ROOT/include/SuperCollider/plugin_interface" \
        -isystem "$SC_ROOT/include/SuperCollider/common" -I native "$@"
}

compile -c native/plugins.cpp -o "$out/plugins.o" &
plugins=$!
compile -c native/jack.cpp -o "$out/jack.o" &
driver=$!
compile -shared -fPIC tests/native/inspect.cpp -o "$out/inspect/inspect.so" &
inspect=$!
compile -shared -fPIC tests/native/commands.cpp -o "$out/inspect/commands.so" &
commands=$!
compile -shared -fPIC tests/native/card.cpp -o "$out/card/libjack.so.0" &
card=$!
compile -c tests/native/threads.cpp -o "$out/threads.o" &
threads=$!

# The field offsets come first, since the engine is type-checked against them.
compile native/layout.cpp -o "$out/layout"
"$out/layout" src/abi

wait "$plugins"
wait "$driver"
wait "$inspect"
wait "$commands"
wait "$card"
wait "$threads"

libstdcxx=$(clang++ -print-file-name=libstdc++.so)
sndfile=$(clang++ -print-file-name=libsndfile.so.1)
fftw=$(clang++ -print-file-name=libfftw3f.so.3)
# Compile the library along with the engine: an optimised program that links the
# finished one can free a value twice (see CINCH.md).
export CINCH_BASE_ARTIFACT=0
# Start loops at multiples of 32 bytes. If the one over a synth's units lies across two
# lines of the cache, each unit takes a cycle more, and any change of the code can move it.
# Cinch has no option for this, but clang adds what is in this variable to its own.
export CCC_OVERRIDE_OPTIONS="# +-falign-loops=32"
cinch build src/two-threads.cinch --opt-level "${OPT_LEVEL:-3}" --native-object "$out/threads.o" \
    --native-object "$libstdcxx" -o "$out/two-threads" &
traffic=$!
cinch build src/main.cinch --opt-level "${OPT_LEVEL:-3}" --native-object "$out/plugins.o" \
    --native-object "$out/jack.o" --native-object "$libstdcxx" --native-object "$sndfile" \
    --native-object "$fftw" -o "$out/sccinch"
wait "$traffic"
