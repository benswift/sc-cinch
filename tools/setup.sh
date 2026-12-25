#!/bin/sh
# Fetch and build everything the project needs under .work, without root: the
# pinned Cinch compiler, Clang 21, SuperCollider 3.13 as the reference, and a JACK
# server for the tests of live audio.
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
    unpack .work/llvm clang-21 libclang-cpp21 libclang-common-21-dev libllvm21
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
if [ ! -d .work/cinch/.git ]; then
    git init -q .work/cinch
fi
if [ "$(git -C .work/cinch rev-parse -q --verify HEAD || true)" != "$revision" ]; then
    git -C .work/cinch fetch -q --depth=1 https://github.com/iand675/cinch.git "$revision"
    git -C .work/cinch checkout -q --detach FETCH_HEAD
fi

seed=.work/cinch/seed
stamp=$seed/target/release/sccinch-stamp
runtime=$seed/runtime/target/release/libcinchruntime.a
# The compiler looks for its library in the folder that it was built in.
wanted="$revision $(rustc --version) $PWD"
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
