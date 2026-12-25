#!/bin/sh
# Compile the tests with the self-hosted compiler and run them. Arguments go to `cinch
# test`: options first, then words that the names of the tests have to contain.
set -eu

out=.work/test
mkdir -p "$out"
modules=
for file in tests/*.cinch; do
    modules="$modules ${file%.cinch}"
done
# shellcheck disable=SC2086
awk -f tools/join.awk $modules >"$out/joined.cinch"

SCCINCH_TESTS=$(mktemp -d)
export SCCINCH_TESTS
# If a test ends early, its servers are killed, and they leave shared memory behind.
tidy() {
    for file in "$SCCINCH_TESTS"/*/scsynth.port; do
        [ -e "$file" ] || continue
        rm -f "/dev/shm/SuperColliderServer_$(cat "$file")"
    done
    rm -rf "$SCCINCH_TESTS"
}
trap tidy EXIT
# Most of the tests wait for servers, so there can be more of them than processors.
.work/self-hosted/cinch --interfaces .work/library/library.cpk --objects .work/library/objects.json \
    test -j $((3 * $(getconf _NPROCESSORS_ONLN))) --timeout 60000 --slow-timeout 30000 --clang "$(command -v clang)" \
    .work/cinch/seed/runtime/target/release/libcinchruntime.a "$PWD/$out/tests" "$out/joined.cinch" "$@"
