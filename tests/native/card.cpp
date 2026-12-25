// A stand-in for libjack.so.0: a sound card that doesn't exist, and that says exactly when
// each of its periods started. The computer can be too busy for that with JACK. The card's
// thread wakes up to 3 ms late on purpose.
//
// It claims to play 48000 frames in a second. $CARD_RATE is how many it really plays.

#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <thread>

using Process = int (*)(uint32_t frames, void* data);

static constexpr uint32_t frames_in_period = 512;
static constexpr unsigned long is_input = 1;

static Process process;
static void* process_data;
static std::atomic<bool> playing;
static std::thread player;
// In microseconds.
static double period_start, period_length;
// A port is the address of its samples.
static float silence[frames_in_period], waste[frames_in_period];

extern "C" uint64_t jack_get_time()
{
    using namespace std::chrono;
    return static_cast<uint64_t>(duration_cast<microseconds>(steady_clock::now().time_since_epoch()).count());
}

static void play()
{
    for (uint32_t i = 0; playing; ++i) {
        const double wake = period_start + i * 7 % 31 * 100;
        const auto now = static_cast<double>(jack_get_time());
        if (now < wake) {
            std::this_thread::sleep_for(std::chrono::duration<double, std::micro>(wake - now));
        }
        process(frames_in_period, process_data);
        period_start += period_length;
    }
}

extern "C" {

void* jack_client_open(const char*, int, int*, ...) { return silence; }

int jack_client_close(void*) { return 0; }

const char* jack_get_client_name(void*) { return "card"; }

uint32_t jack_get_sample_rate(void*) { return 48000; }

uint32_t jack_get_buffer_size(void*) { return frames_in_period; }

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
    return flags & is_input ? silence : waste;
}

void* jack_port_get_buffer(void* port, uint32_t) { return port; }

const char* jack_port_name(const void*) { return ""; }

int jack_set_process_callback(void*, Process its_process, void* data)
{
    process = its_process;
    process_data = data;
    return 0;
}

void jack_on_shutdown(void*, void (*)(void*), void*) { }

int jack_activate(void*)
{
    const char* rate = std::getenv("CARD_RATE");
    period_length = frames_in_period * 1e6 / std::atof(rate ? rate : "48000");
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

const char** jack_get_ports(void*, const char*, const char*, unsigned long) { return nullptr; }

int jack_connect(void*, const char*, const char*) { return 0; }

void jack_free(void*) { }
}
