# Join Cinch modules into one file, since the self-hosted compiler takes only one. Prints
# the modules whose names are given, and every other of ours that they need, each after the
# ones that it imports.
#
#     awk -f tools/join.awk tests/live tests/render >joined.cinch

function join_module(name,    file, line, text, words) {
    if (name in seen) return
    seen[name] = 1
    file = (name ~ /^tests\// ? "" : "src/") name ".cinch"
    # Any that isn't ours is in the library.
    if ((getline line <file) < 0) return
    do {
        if (line ~ /^import /) {
            split(line, words, " ")
            join_module(words[2])
        }
        text = text expand(line) "\n"
    } while ((getline line <file) > 0)
    close(file)
    printf "-- source: %s.cinch\n%s", name, text
}

# The compiler can't import an alias of an effect that has an argument, so put what
# `Engine` stands for in its place.
function expand(line) {
    if (line ~ /^effects Engine/) return ""
    if (line ~ /^(import|export) /) {
        gsub(/Engine/, "AudioThread", line)
        return line
    }
    gsub(/\.\.Engine/, "Foreign AudioThread", line)
    gsub(/Engine/, "[Foreign AudioThread]", line)
    return line
}

BEGIN {
    for (i = 1; i < ARGC; i++) join_module(ARGV[i])
}
