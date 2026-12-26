#!/bin/sh
# Fetch and build everything the project needs under .work, without root: the
# pinned Cinch compiler, the self-hosted one that runs the tests, Clang 21,
# SuperCollider 3.13 as the reference, and a JACK server for the tests of live audio.
set -eu

# Unpack Ubuntu packages into a directory, once for each list of names.
unpack() {
    dir=$1
    shift
    if [ "$(cat "$dir/.packages" 2>/dev/null || true)" = "$*" ]; then
        return
    fi
    rm -rf "$dir"
    mkdir -p "$dir/debs"
    (cd "$dir/debs" && apt-get download "$@")
    for package in "$dir"/debs/*.deb; do
        dpkg-deb -x "$package" "$dir"
    done
    rm -r "$dir/debs"
    printf '%s\n' "$*" >"$dir/.packages"
}

mkdir -p .work

if [ ! -x /usr/lib/llvm-21/bin/clang ]; then
    unpack .work/llvm clang-21 clang-format-21 libclang-cpp21 libclang-common-21-dev libllvm21
    # Clang looks for this library beside itself, and the package has it elsewhere.
    ln -sf ../../x86_64-linux-gnu/libLLVM.so.21.1 .work/llvm/usr/lib/llvm-21/lib/
fi

if [ "$SC_ROOT" = "$PWD/.work/sc/usr" ]; then
    unpack .work/sc supercollider-server supercollider-dev libscsynth1t64 \
        libboost-filesystem1.83.0 libboost-system1.83.0
fi

if [ ! -x /usr/bin/jackd ]; then
    unpack .work/jack jackd2 jack-example-tools
fi

revision=$(cat tools/cinch-revision)
seed=.work/cinch/seed
stamp=$seed/target/release/sccinch-stamp
runtime=$seed/runtime/target/release/libcinchruntime.a
# The compiler looks for its library in the folder that it was built in.
wanted="$revision $(rustc --version) $PWD"

# A machine can keep one compiler of each revision for all its projects.
shared=$HOME/.cache/cinch-toolchains/$(cut -c1-12 tools/cinch-revision)
if [ -e "$shared/build/ready" ]; then
    # `ln` would put the link inside a folder that's there.
    [ -L .work/cinch ] || rm -rf .work/cinch
    ln -sfn "$shared" .work/cinch
else
    # Never build through the link, in the folder that others use.
    [ ! -L .work/cinch ] || rm .work/cinch
    if [ ! -d .work/cinch/.git ]; then
        git init -q .work/cinch
    fi
    if [ "$(git -C .work/cinch rev-parse -q --verify HEAD || true)" != "$revision" ]; then
        git -C .work/cinch fetch -q --depth=1 https://github.com/iand675/cinch.git "$revision"
        git -C .work/cinch checkout -q --detach FETCH_HEAD
    fi
    if [ "$(cat "$stamp" 2>/dev/null || true)" = "$wanted" ]; then
        # The compiler rebuilds its runtime when a source file is newer, and a
        # restored cache is older than a fresh checkout.
        if [ -f "$runtime" ]; then
            touch "$runtime"
        fi
    else
        # The seed's own Cargo configuration allows one job.
        cargo build --release --locked -j "$(getconf _NPROCESSORS_ONLN)" \
            --manifest-path "$seed/Cargo.toml" --bin cinch
        printf '%s\n' "$wanted" >"$stamp"
    fi
fi

# The self-hosted compiler, which has `cinch test`. It comes from a nightly build, which can
# be older than the revision that builds the engine.
hosted=.work/self-hosted/cinch
read -r nightly digest <tools/cinch-nightly
if ! printf '%s  %s\n' "$digest" "$hosted" | sha256sum --check --status 2>/dev/null; then
    mkdir -p .work/self-hosted
    curl -fsSL -o "$hosted" \
        "https://github.com/iand675/cinch/releases/download/$nightly/cinch-x86_64-linux"
    printf '%s  %s\n' "$digest" "$hosted" | sha256sum --check --quiet
    chmod +x "$hosted"
fi

# The nightly comes without a compiled library, so compile the part of it that the tests
# use. A generic function needs an object for each kind of type that it is used with:
# owned, raw or tagged. Upstream's list has those that the compiler itself needs, and
# tools/library-roots.json adds to it.
library=.work/library
wanted="$wanted $(cat tools/library.cinch tools/library-roots.json "$0" | sha256sum)"
if [ "$(cat "$library/stamp" 2>/dev/null || true)" != "$wanted" ]; then
    rm -rf "$library"
    mkdir -p "$library"
    cp tools/library.cinch "$library/entry.cinch"
    jq --slurpfile ours tools/library-roots.json --rawfile entry tools/library.cinch '
        ($entry | [scan("(?m)^import ([^ ]+)")[0]]) as $modules
        | def imported: map(select(.symbol // .class | split(".")[0] | IN($modules[])));
        def each_kind: [to_entries[] | .key as $kinds | .value[] as $symbol
            | [$kinds | split("")[] | if . == "_" then ["O", "R", "T"] else [.] end]
            | combinations | {symbol: $symbol, classes: add}];
        .units = ((.units | imported) + ($ours[0].units | each_kind) | unique)
        | .methods |= imported
        | .dictionaries = ((.dictionaries | imported) + ($ours[0].dictionaries | each_kind) | unique)
    ' .work/cinch/compiler/pins/library-object-roots.json >"$library/roots.json"
    CINCH_BASE=.work/cinch/packages/stdlib "$seed/target/release/cinch" emit-object \
        "$library/entry.cinch" --interface-package-only --interface-package-private entry \
        --opt-level 0 --object-roots "$library/roots.json" -o "$library/library.o"
    rm "$library/library.ll"
    digest_of() { sha256sum "$1" | cut -d' ' -f1; }
    jq -n --arg folder "$PWD/$library" --arg runtime "$PWD/$runtime" \
        --arg interfaces "$(digest_of "$library/library.cpk")" \
        --arg objects "$(digest_of "$library/library.o")" '{
            schema: 1, target: "x86_64-unknown-linux-gnu",
            metadata: "\($folder)/library.cpk", metadata_sha256: $interfaces,
            object: "\($folder)/library.o", object_sha256: $objects,
            runtime_archive: $runtime
        }' >"$library/objects.json"
    printf '%s\n' "$wanted" >"$library/stamp"
fi
