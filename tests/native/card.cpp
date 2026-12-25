// A stand-in for libjack.so.0: a sound card that doesn't exist, and that says exactly when
// each of its periods started. The computer can be too busy for that with JACK. The card's
// thread wakes up to 3 ms late on purpose.
//
// It claims to play 48000 frames in a second. $CARD_RATE is how many it really plays. Once
// something is connected to it, a period is heard $CARD_LATENCY frames after its start.
//
// The first output can have clicks, which are single samples that aren't 0. The file "clicks"
// gets the time when each was heard, in seconds since 1970.

#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <thread>
#include <utility>

using Process = int (*)(uint32_t frames, void* data);
using LatencyChanged = void (*)(int way, void* data);
using GraphChanged = int (*)(void* data);

struct Latency {
    uint32_t least, most;
};

static constexpr uint32_t frames_in_period = 512;
static constexpr unsigned long is_input = 1;

static Process process;
static void* process_data;
static LatencyChanged latency_changed;
static GraphChanged graph_changed;
static void *latency_data, *graph_data;
static std::atomic<bool> playing;
static std::atomic<uint32_t> latency { 0 };
static std::thread player;
// In microseconds.
static double period_start, period_length;
// A port is the address of its samples.
static float silence[frames_in_period], first_output[frames_in_period], other_outputs[frames_in_period];

static double setting(const char* name, double otherwise)
{
    const char* text = std::getenv(name);
    return text ? std::atof(text) : otherwise;
}

template <class Clock> static double microseconds()
{
    return std::chrono::duration<double, std::micro>(Clock::now().time_since_epoch()).count();
}

extern "C" uint64_t jack_get_time()
{
    return static_cast<uint64_t>(microseconds<std::chrono::steady_clock>());
}

// What to add to this card's time to get microseconds since 1970.
static double clock_difference()
{
    double best = 0.0, shortest = 1e9;
    for (int i = 0; i < 20; ++i) {
        const double before = microseconds<std::chrono::steady_clock>();
        const double date = microseconds<std::chrono::system_clock>();
        const double after = microseconds<std::chrono::steady_clock>();
        if (after - before < shortest) {
            shortest = after - before;
            best = date - (before + after) / 2;
        }
    }
    return best;
}

static void note_clicks(std::FILE* clicks)
{
    for (uint32_t i = 0; i < frames_in_period; ++i) {
        if (first_output[i] != 0.0f) {
            const double heard = period_start + (i + latency) * period_length / frames_in_period;
            std::fprintf(clicks, "%.7f\n", (heard + clock_difference()) * 1e-6);
            std::fflush(clicks);
        }
    }
}

static void play()
{
    std::FILE* clicks = std::fopen("clicks", "w");
    for (uint32_t i = 0; playing; ++i) {
        const double wake = period_start + i * 7 % 31 * 100;
        const auto now = static_cast<double>(jack_get_time());
        if (now < wake) {
            std::this_thread::sleep_for(std::chrono::duration<double, std::micro>(wake - now));
        }
        process(frames_in_period, process_data);
        note_clicks(clicks);
        period_start += period_length;
    }
    std::fclose(clicks);
}

extern "C" {

void* jack_client_open(const char*, int, int*, ...) { return silence; }

int jack_client_close(void*) { return 0; }

const char* jack_get_client_name(void*) { return "card"; }

uint32_t jack_get_sample_rate(void*) { return 48000; }

uint32_t jack_get_buffer_size(void*) { return frames_in_period; }

float jack_cpu_load(void*) { return 0.0f; }

int jack_get_cycle_times(const void*, uint32_t* frame, uint64_t* start, uint64_t* next, float* length)
{
    *frame = 0;
    *start = static_cast<uint64_t>(period_start);
    *next = static_cast<uint64_t>(period_start + period_length);
    *length = static_cast<float>(period_length);
    return 0;
}

void* jack_port_register(void*, const char*, const char*, unsigned long flags, unsigned long)
{
    static bool has_output = false;
    if (flags & is_input) {
        return silence;
    }
    return std::exchange(has_output, true) ? other_outputs : first_output;
}

void* jack_port_get_buffer(void* port, uint32_t) { return port; }

const char* jack_port_name(const void*) { return ""; }

int jack_set_process_callback(void*, Process its_process, void* data)
{
    process = its_process;
    process_data = data;
    return 0;
}

int jack_set_latency_callback(void*, LatencyChanged callback, void* data)
{
    latency_changed = callback;
    latency_data = data;
    return 0;
}

int jack_set_graph_order_callback(void*, GraphChanged callback, void* data)
{
    graph_changed = callback;
    graph_data = data;
    return 0;
}

int jack_set_buffer_size_callback(void*, int (*)(uint32_t, void*), void*) { return 0; }

int jack_set_sample_rate_callback(void*, int (*)(uint32_t, void*), void*) { return 0; }

int jack_set_xrun_callback(void*, int (*)(void*), void*) { return 0; }

void jack_on_shutdown(void*, void (*)(void*), void*) { }

int jack_activate(void*)
{
    period_length = frames_in_period * 1e6 / setting("CARD_RATE", 48000);
    period_start = static_cast<double>(jack_get_time());
    playing = true;
    player = std::thread(play);
    return 0;
}

int jack_deactivate(void*)
{
    playing = false;
    if (player.joinable()) {
        player.join();
    }
    return 0;
}

// The caller frees the list. There is only a place for sound to go to.
const char** jack_get_ports(void*, const char*, const char*, unsigned long flags)
{
    if (!(flags & is_input)) {
        return nullptr;
    }
    auto** names = static_cast<const char**>(std::calloc(2, sizeof(const char*)));
    names[0] = "card:out";
    return names;
}

int jack_connect(void*, const char*, const char*)
{
    latency = static_cast<uint32_t>(setting("CARD_LATENCY", 0));
    if (latency_changed) {
        latency_changed(0, latency_data);
        latency_changed(1, latency_data);
    }
    if (graph_changed) {
        graph_changed(graph_data);
    }
    return 0;
}

void jack_port_get_latency_range(void* port, int way, Latency* range)
{
    const uint32_t frames = way == 1 && port != silence ? latency.load() : 0;
    *range = { frames, frames };
}

void jack_port_set_latency_range(void*, int, Latency*) { }

void jack_free(void* memory) { std::free(memory); }
}
