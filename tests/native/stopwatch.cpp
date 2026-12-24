// A stand-in for libjack.so.0 that times each call of a client's process callback, and
// counts the dropouts that JACK reports.
//
// tests/bench.py puts it in front of the real library, which it links to under
// another name. When the client exits, the notes go to the file $STOPWATCH_NOTES.

#include <atomic>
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
using Xrun = int (*)(void* data);
using SetXrun = int (*)(Client*, Xrun, void* data);

extern "C" {
uint64_t jack_get_time();
int jack_get_cycle_times(const Client*, uint32_t* frame, uint64_t* start, uint64_t* next, float* length);
}

// One call.
struct Note {
    // On the system's monotonic clock.
    double start_seconds;
    // How long after the start of the period the call was over, on JACK's clock.
    float ready_microseconds;
    // How many dropouts JACK has reported since the call before. One can last for many
    // periods.
    uint32_t dropouts;
    uint32_t waits;
    uint32_t page_faults;
};

static constexpr size_t most_notes = 1'000'000;

// These are never freed, because the callback can outlive this file's variables.
static std::vector<Note>& notes = *new std::vector<Note>;
static size_t count;
static Client* client;
static Process inner;
static void* inner_data;
static Xrun inner_xrun;
static void* inner_xrun_data;
static std::atomic<uint32_t> dropouts;

static int timed(uint32_t frames, void*)
{
    rusage before, after;
    getrusage(RUSAGE_THREAD, &before);
    timespec start;
    clock_gettime(CLOCK_MONOTONIC, &start);
    const int result = inner(frames, inner_data);
    const uint64_t end = jack_get_time();
    getrusage(RUSAGE_THREAD, &after);
    uint32_t frame;
    uint64_t period, next;
    float length;
    if (count < notes.size() && jack_get_cycle_times(client, &frame, &period, &next, &length) == 0) {
        notes[count++] = {
            static_cast<double>(start.tv_sec) + 1e-9 * static_cast<double>(start.tv_nsec),
            static_cast<float>(static_cast<int64_t>(end - period)),
            dropouts.exchange(0),
            static_cast<uint32_t>(after.ru_nvcsw - before.ru_nvcsw),
            static_cast<uint32_t>(after.ru_minflt + after.ru_majflt - before.ru_minflt - before.ru_majflt),
        };
    }
    return result;
}

static int counted(void*)
{
    dropouts++;
    return inner_xrun ? inner_xrun(inner_xrun_data) : 0;
}

extern "C" int jack_set_xrun_callback(Client* its_client, Xrun xrun, void* data)
{
    inner_xrun = xrun;
    inner_xrun_data = data;
    const auto real = reinterpret_cast<SetXrun>(dlsym(RTLD_NEXT, "jack_set_xrun_callback"));
    return real(its_client, counted, nullptr);
}

extern "C" int jack_set_process_callback(Client* its_client, Process process, void* data)
{
    client = its_client;
    inner = process;
    inner_data = data;
    // Filling the notes now keeps page faults out of the callback.
    notes.assign(most_notes, Note { });
    // This counts dropouts for a client that has no callback of its own.
    jack_set_xrun_callback(client, inner_xrun, inner_xrun_data);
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
