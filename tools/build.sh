#!/bin/sh
# Build the engine as .work/sc-cinch, its own tests as .work/test-cinch, and the
# plugin that the comparison tests use to look at an engine from the inside. Set
# OPT_LEVEL=0 for a quicker build.
set -eu

out=.work
mkdir -p "$out/inspect" src/abi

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
compile -c tests/native/threads.cpp -o "$out/threads.o" &
threads=$!

# The field offsets come first, since the engine is type-checked against them.
compile native/layout.cpp -o "$out/layout"
"$out/layout" src/abi

wait "$plugins"
wait "$driver"
wait "$inspect"
wait "$threads"

libstdcxx=$(clang++ -print-file-name=libstdc++.so)
cinch build src/test.cinch --opt-level "${OPT_LEVEL:-3}" --native-object "$out/threads.o" \
    --native-object "$libstdcxx" -o "$out/test-cinch" &
tests=$!
cinch build src/main.cinch --opt-level "${OPT_LEVEL:-3}" --native-object "$out/plugins.o" \
    --native-object "$out/jack.o" --native-object "$libstdcxx" -o "$out/sc-cinch"
wait "$tests"
