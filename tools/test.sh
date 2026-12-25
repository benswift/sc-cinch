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
exec .work/self-hosted/cinch --interfaces .work/library/library.cpk --objects .work/library/objects.json \
    test -j 24 --clang "$(command -v clang)" .work/cinch/seed/runtime/target/release/libcinchruntime.a \
    "$PWD/$out/tests" "$out/joined.cinch" "$@"
