// The sound card, through JACK.
//
// JACK calls the engine from a thread of its own. The library is loaded when it is
// first needed, so rendering a score doesn't depend on it, and PipeWire's version
// works too. These are the few declarations that matter here, from JACK's public
// interface.

#include "audio_thread.hpp"

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <dlfcn.h>
#include <sstream>
#include <string>
#include <sys/eventfd.h>
#include <unistd.h>
#include <vector>

// Exported by src/audio.cinch. The first returns whether there is news for the control side.
extern "C" {
int64_t engine_period(
    World* world, float** inputs, float** outputs, int64_t frames, double start, double length);
void engine_took(World* world, int64_t frames, double seconds);
}

namespace {

struct Client;
struct Port;
using Frames = uint32_t;
using Microseconds = uint64_t;

constexpr const char* kAudio = "32 bit float mono audio";
constexpr unsigned long kIsInput = 1;
constexpr unsigned long kIsOutput = 2;
constexpr unsigned long kIsPhysical = 4;
constexpr int kNoStartServer = 1;
constexpr int kServerName = 4;

enum class Way { capture, playback };

// The shortest and the longest way from or to a sound card.
struct Latency {
    Frames least, most;
};

struct Library {
    Client* (*client_open)(const char*, int, int*, ...);
    int (*client_close)(Client*);
    char* (*get_client_name)(Client*);
    Frames (*get_sample_rate)(Client*);
    Frames (*get_buffer_size)(Client*);
    Microseconds (*get_time)();
    int (*get_cycle_times)(const Client*, Frames*, Microseconds*, Microseconds*, float*);
    Port* (*port_register)(Client*, const char*, const char*, unsigned long, unsigned long);
    void* (*port_get_buffer)(Port*, Frames);
    const char* (*port_name)(const Port*);
    int (*set_process_callback)(Client*, int (*)(Frames, void*), void*);
    void (*on_shutdown)(Client*, void (*)(void*), void*);
    int (*set_latency_callback)(Client*, void (*)(Way, void*), void*);
    void (*port_get_latency_range)(Port*, Way, Latency*);
    void (*port_set_latency_range)(Port*, Way, Latency*);
    int (*activate)(Client*);
    int (*deactivate)(Client*);
    const char** (*get_ports)(Client*, const char*, const char*, unsigned long);
    int (*connect)(Client*, const char*, const char*);
    void (*free)(void*);
} jack;

Client* client = nullptr;
World* world = nullptr;
std::vector<Port*> input_ports, output_ports;
std::vector<float*> inputs, outputs;
// Whether there is a server, and whether the audio thread is computing a period for it.
std::atomic<bool> running { false }, computing { false };
// How many frames are heard between the start of a period and its first frame.
std::atomic<Frames> output_latency { 0 };
// What wakes the control side (see src/bell.cinch).
int bell = -1;

template <class Function> bool find(void* library, const char* name, Function& function)
{
    function = reinterpret_cast<Function>(dlsym(library, name));
    return function != nullptr;
}

bool load_library()
{
    void* library = dlopen("libjack.so.0", RTLD_NOW | RTLD_LOCAL);
    return library && find(library, "jack_client_open", jack.client_open)
        && find(library, "jack_client_close", jack.client_close)
        && find(library, "jack_get_client_name", jack.get_client_name)
        && find(library, "jack_get_sample_rate", jack.get_sample_rate)
        && find(library, "jack_get_buffer_size", jack.get_buffer_size)
        && find(library, "jack_get_time", jack.get_time)
        && find(library, "jack_get_cycle_times", jack.get_cycle_times)
        && find(library, "jack_port_register", jack.port_register)
        && find(library, "jack_port_get_buffer", jack.port_get_buffer)
        && find(library, "jack_port_name", jack.port_name)
        && find(library, "jack_set_process_callback", jack.set_process_callback)
        && find(library, "jack_on_shutdown", jack.on_shutdown)
        && find(library, "jack_set_latency_callback", jack.set_latency_callback)
        && find(library, "jack_port_get_latency_range", jack.port_get_latency_range)
        && find(library, "jack_port_set_latency_range", jack.port_set_latency_range)
        && find(library, "jack_activate", jack.activate) && find(library, "jack_deactivate", jack.deactivate)
        && find(library, "jack_get_ports", jack.get_ports) && find(library, "jack_connect", jack.connect)
        && find(library, "jack_free", jack.free);
}

// What to add to JACK's time to get the time by the clock that clients use.
double clock_difference()
{
    static double difference = 0.0;
    const Microseconds before = jack.get_time();
    const double now = wall_seconds();
    const Microseconds after = jack.get_time();
    // If something interrupted the thread between those, the last answer is better.
    if (after - before < 5 || difference == 0.0) {
        difference = now - static_cast<double>(before + after) * 0.5e-6;
    }
    return difference;
}

struct Period {
    double start, length;
};

// The thread wakes up a little late, and never by the same amount. JACK works out
// when each period was really due, once it has seen a few.
Period this_period(Frames frames)
{
    Frames count = 0;
    Microseconds start = 0, next = 0;
    float length = 0.0f;
    if (jack.get_cycle_times(client, &count, &start, &next, &length) != 0) {
        return { wall_seconds(), static_cast<double>(frames) / jack.get_sample_rate(client) };
    }
    return { static_cast<double>(start) * 1e-6 + clock_difference(), static_cast<double>(length) * 1e-6 };
}

// JACK calls this on a thread of its own when a latency has changed. A program that asks for
// that has to pass the latency on between its ports. Any input can be heard in any output.
void latency_changed(Way way, void*)
{
    const bool is_playback = way == Way::playback;
    Latency whole { UINT32_MAX, 0 };
    for (Port* port : is_playback ? output_ports : input_ports) {
        Latency latency {};
        jack.port_get_latency_range(port, way, &latency);
        whole = { std::min(whole.least, latency.least), std::max(whole.most, latency.most) };
    }
    whole.least = std::min(whole.least, whole.most);
    for (Port* port : is_playback ? input_ports : output_ports) {
        jack.port_set_latency_range(port, way, &whole);
    }
    if (is_playback && output_latency.exchange(whole.most) != whole.most) {
        std::printf("sccinch: a period is heard %.1f ms after its start\n",
            1e3 * whole.most / jack.get_sample_rate(client));
    }
}

// JACK calls this on its audio thread, once for each period.
int process(Frames frames, void*)
{
    computing = true;
    if (!running) {
        computing = false;
        return 0;
    }
    const double began = steady_seconds();
    const Period period = this_period(frames);
    // The time of a bundle is when its sound should be heard.
    const double heard = period.start + output_latency * period.length / frames;
    audio_thread_enter(world);
    for (size_t i = 0; i < inputs.size(); ++i) {
        inputs[i] = static_cast<float*>(jack.port_get_buffer(input_ports[i], frames));
    }
    for (size_t i = 0; i < outputs.size(); ++i) {
        outputs[i] = static_cast<float*>(jack.port_get_buffer(output_ports[i], frames));
    }
    const int64_t news = engine_period(world, inputs.data(), outputs.data(), frames, heard, period.length);
    engine_took(world, frames, steady_seconds() - began);
    if (news) {
        // This never waits.
        eventfd_write(bell, 1);
    }
    computing = false;
    return 0;
}

bool make_ports(std::vector<Port*>& ports, const char* prefix, unsigned long direction, int64_t count)
{
    for (int64_t i = 1; i <= count; ++i) {
        const std::string name = prefix + std::to_string(i);
        Port* port = jack.port_register(client, name.c_str(), kAudio, direction, 0);
        if (!port) {
            return false;
        }
        ports.push_back(port);
    }
    return true;
}

// The ports on the other side to connect to. A variable can have a list of ports,
// or of clients whose ports are all wanted. Without it, these are the sound card's.
std::vector<std::string> wanted_ports(const char* variable, unsigned long direction)
{
    std::vector<std::string> names;
    const auto add_matching = [&](const char* pattern, unsigned long flags) {
        if (const char** found = jack.get_ports(client, pattern, kAudio, flags)) {
            for (const char** name = found; *name; ++name) {
                names.emplace_back(*name);
            }
            jack.free(found);
        }
    };
    const char* list = std::getenv(variable);
    if (!list) {
        add_matching(nullptr, direction | kIsPhysical);
        return names;
    }
    std::istringstream items(list);
    for (std::string item; std::getline(items, item, ',');) {
        if (item.find(':') == std::string::npos) {
            add_matching(("^" + item + ":").c_str(), direction);
        } else {
            names.push_back(item);
        }
    }
    return names;
}

void connect_ports()
{
    const auto sources = wanted_ports("SC_JACK_DEFAULT_INPUTS", kIsOutput);
    for (size_t i = 0; i < std::min(sources.size(), input_ports.size()); ++i) {
        jack.connect(client, sources[i].c_str(), jack.port_name(input_ports[i]));
    }
    const auto sinks = wanted_ports("SC_JACK_DEFAULT_OUTPUTS", kIsInput);
    for (size_t i = 0; i < std::min(sinks.size(), output_ports.size()); ++i) {
        jack.connect(client, jack.port_name(output_ports[i]), sinks[i].c_str());
    }
}

} // namespace

extern "C" {

// Connect to the sound server. The device is a name for this program, which can
// follow the name of a server and a colon. Returns the sample rate, or 0.
int64_t driver_open(const char* device, int64_t length, int64_t input_count, int64_t output_count)
{
    if (!load_library()) {
        std::printf("sccinch: cannot load JACK: %s\n", dlerror());
        return 0;
    }
    const std::string given(device, static_cast<size_t>(length));
    const size_t colon = given.find(':');
    const std::string name = colon == std::string::npos ? given : given.substr(colon + 1);
    const char* own_name = name.empty() ? "sccinch" : name.c_str();
    client = colon == std::string::npos
        ? jack.client_open(own_name, kNoStartServer, nullptr)
        : jack.client_open(own_name, kNoStartServer | kServerName, nullptr, given.substr(0, colon).c_str());
    if (!client) {
        std::printf("sccinch: cannot reach a JACK server\n");
        return 0;
    }
    if (!make_ports(input_ports, "in_", kIsInput, input_count)
        || !make_ports(output_ports, "out_", kIsOutput, output_count)) {
        std::printf("sccinch: JACK has no room for the ports\n");
        jack.client_close(client);
        return 0;
    }
    inputs.resize(input_ports.size());
    outputs.resize(output_ports.size());
    std::printf("sccinch: %s at %u Hz with periods of %u frames\n", jack.get_client_name(client),
        jack.get_sample_rate(client), jack.get_buffer_size(client));
    return jack.get_sample_rate(client);
}

// Start calling the engine. Returns 0 if that fails.
int64_t driver_start(World* engine, int32_t its_bell)
{
    world = engine;
    bell = its_bell;
    jack.set_process_callback(client, process, nullptr);
    jack.set_latency_callback(client, latency_changed, nullptr);
    jack.on_shutdown(
        client,
        [](void*) {
            running = false;
            eventfd_write(bell, 1);
        },
        nullptr);
    running = true;
    if (jack.activate(client) != 0) {
        running = false;
        return 0;
    }
    connect_ports();
    return 1;
}

int64_t driver_running() { return running ? 1 : 0; }

// Stop calling the engine. After this the audio thread doesn't use it any more.
void driver_stop()
{
    if (running) {
        jack.deactivate(client);
        jack.client_close(client);
        return;
    }
    // The server has gone. PipeWire's library frees something twice if a client closes after that,
    // from version 1.2.5 to 1.6.9.
    while (computing) {
        usleep(1000);
    }
}

} // extern "C"
