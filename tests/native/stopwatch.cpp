// A stand-in for libjack.so.0 that times each call of a client's process callback.
//
// tests/bench.py puts it in front of the real library, which it links to under
// another name. When the client exits, the notes go to the file $STOPWATCH_NOTES.

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <dlfcn.h>
#include <sys/resource.h>
#include <vector>

struct Client;
using Process = int (*)(uint32_t frames, void* data);
using SetProcess = int (*)(Client*, Process, void* data);

// One call. The times are in microseconds, apart from the start.
struct Note {
    double start_seconds;
    float elapsed;
    float processor;
    uint32_t waits;
    uint32_t page_faults;
};

static constexpr size_t most_notes = 1'000'000;

// These are never freed, because the callback can outlive this file's variables.
static std::vector<Note>& notes = *new std::vector<Note>;
static size_t count;
static Process inner;
static void* inner_data;

static double seconds(clockid_t clock)
{
    timespec now;
    clock_gettime(clock, &now);
    return static_cast<double>(now.tv_sec) + 1e-9 * static_cast<double>(now.tv_nsec);
}

static int timed(uint32_t frames, void*)
{
    rusage before, after;
    getrusage(RUSAGE_THREAD, &before);
    const double start = seconds(CLOCK_MONOTONIC);
    const double processor = seconds(CLOCK_THREAD_CPUTIME_ID);
    const int result = inner(frames, inner_data);
    const double processor_end = seconds(CLOCK_THREAD_CPUTIME_ID);
    const double end = seconds(CLOCK_MONOTONIC);
    getrusage(RUSAGE_THREAD, &after);
    if (count < notes.size()) {
        notes[count++] = {
            start,
            static_cast<float>(1e6 * (end - start)),
            static_cast<float>(1e6 * (processor_end - processor)),
            static_cast<uint32_t>(after.ru_nvcsw - before.ru_nvcsw),
            static_cast<uint32_t>(after.ru_minflt + after.ru_majflt - before.ru_minflt - before.ru_majflt),
        };
    }
    return result;
}

extern "C" int jack_set_process_callback(Client* client, Process process, void* data)
{
    inner = process;
    inner_data = data;
    // Filling the notes now keeps page faults out of the callback.
    notes.assign(most_notes, Note { });
    const auto real = reinterpret_cast<SetProcess>(dlsym(RTLD_NEXT, "jack_set_process_callback"));
    return real(client, timed, nullptr);
}

__attribute__((destructor)) static void write_notes()
{
    const char* path = std::getenv("STOPWATCH_NOTES");
    if (FILE* file = path && count > 0 ? std::fopen(path, "wb") : nullptr) {
        std::fwrite(notes.data(), sizeof(Note), count, file);
        std::fclose(file);
    }
}
