#!/bin/sh
# Time scsynth and sccinch side by side. The arguments are the parts to run: renders,
# callbacks or delays. Without one it runs them all.
set -eu

# The stand-in for JACK's library goes beside a copy of the real one that has another name.
folder=.work/stopwatch
mkdir -p "$folder"
for root in .work/jack/usr /usr; do
    real=$root/lib/x86_64-linux-gnu/libjack.so.0
    [ ! -e "$real" ] || break
done
LC_ALL=C sed 's/libjack\.so\.0/libjacq.so.0/g' "$real" >"$folder/libjacq.so.0"
clang++ -std=c++20 -O2 -Wall -Wextra -Werror -shared -fPIC tests/native/stopwatch.cpp \
    -o "$folder/libjack.so.0" -L "$folder" -Wl,--no-as-needed -l:libjacq.so.0

sh tools/test.sh --run-ignored only --nocapture "$@"
