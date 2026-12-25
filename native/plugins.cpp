// Host for SuperCollider's unit generator plugins.
//
// Plugins are C++ libraries that talk to their host through a table of function
// pointers. Cinch can export functions to C, but it cannot call through a
// pointer. This file has the parts that need one: loading the plugins, the
// registry of what they define, the function table, and a small function for
// each kind of pointer that the engine calls. The engine is in src/.

// SC_sndfile_stub.h needs this and doesn't include it.
#include <sys/types.h>

#include "SC_sndfile_stub.h"
#include "audio_thread.hpp"
#include "kind.hpp"
#include "sc_msg_iter.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdarg>
#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <deque>
#include <dlfcn.h>
#include <filesystem>
#include <mutex>
#include <new>
#include <pmmintrin.h>
#include <string>
#include <sys/mman.h>
#include <sys/resource.h>
#include <system_error>
#include <unordered_map>
#include <utility>
#include <vector>

// Exported by src/callbacks.cinch. They run on the audio thread.
extern "C" {
int64_t engine_allocate(World* world, int64_t bytes);
int64_t engine_reallocate(World* world, void* block, int64_t bytes);
void engine_free(World* world, void* block);
void engine_run_node(Node* node, int64_t run);
void engine_end_node(Node* node);
void engine_empty_group(Group* group);
void engine_done(Unit* unit, int64_t action);
int64_t engine_find_node(World* world, int64_t id);
int64_t engine_find_synth(World* world, int64_t id);
void engine_trigger(Node* node, int64_t id, float value);
void engine_reply(
    Node* node, int64_t id, const char* address, int64_t length, const float* values, int64_t count);
void engine_print(World* world, const char* text, int64_t length);
int64_t engine_holds_text(World* world);
int64_t engine_ask(World* world, int64_t runs_world, const void* relay, const char* name, int64_t name_length,
    const void* message, int64_t size);
int64_t engine_transform_size(
    const void* plans, int64_t length, int64_t window, int64_t shape, const float* output);
void engine_start_transform(scfft* transform, const void* plans, int64_t length, int64_t window,
    int64_t shape, int64_t direction, const float* input, float* output);
void engine_transform_forward(scfft* transform);
void engine_transform_inverse(scfft* transform);
}

// Exported by other parts of src/, and not for the audio thread.
extern "C" {
void plan_transform(void* plans, int64_t length);
int64_t name_number(const char* name, int64_t length);
int64_t sound_file_format(
    const char* header, int64_t header_length, const char* samples, int64_t samples_length);
}

extern "C" int64_t buffer_allocate(SndBuf* buffer, int64_t channels, int64_t frames, double rate);

namespace {

// Values by the numbers that stand for their names, for src/lookup.cinch to search.
class Lookup {
public:
    // The first value for a name is the one that stays.
    void add(const char* name, int64_t value)
    {
        const int64_t number = name_number(name, static_cast<int64_t>(std::strlen(name)));
        const auto place = std::lower_bound(
            pairs.begin(), pairs.end(), number, [](const auto& pair, int64_t key) { return pair[0] < key; });
        if (place == pairs.end() || (*place)[0] != number) {
            pairs.insert(place, { number, value });
        }
    }

    int64_t* start() { return pairs.empty() ? nullptr : pairs.front().data(); }

    int64_t count() const { return static_cast<int64_t>(pairs.size()); }

private:
    std::vector<std::array<int64_t, 2>> pairs;
};

struct UnitClass : UnitDef {
    Lookup lookup;
};

struct Command {
    PlugInCmdFunc function;
    void* data;
};

std::vector<void*> libraries;
std::unordered_map<std::string, UnitClass> units;
std::unordered_map<std::string, BufGenFunc> generators;
std::deque<Command> commands;
Lookup command_lookup;
std::mutex non_real_time;
InterfaceTable table;

// What src/fourier.cinch has ready for transforms.
void* plans;
thread_local World* running_world = nullptr;
// The world that this thread runs, even for a score.
thread_local World* printing_world = nullptr;

// Time

timespec read_clock(clockid_t clock)
{
    timespec time;
    clock_gettime(clock, &time);
    return time;
}

double between(const timespec& from, const timespec& to)
{
    return static_cast<double>(to.tv_sec - from.tv_sec)
        + 1e-9 * static_cast<double>(to.tv_nsec - from.tv_nsec);
}

const timespec program_start = read_clock(CLOCK_REALTIME);
const timespec steady_start = read_clock(CLOCK_MONOTONIC);

// Lookup tables

constexpr int kTableSize = 8192;
constexpr float kNearZero = 1e20f;

float sine[kTableSize + 1];
float sine_wavetable[2 * kTableSize];
float cosecant[kTableSize + 1];

void fill_tables()
{
    for (int i = 0; i <= kTableSize; ++i) {
        sine[i] = static_cast<float>(std::sin(i * (2.0 * M_PI / kTableSize)));
        // The cosecant is a stand-in value within eight steps of each pole.
        const int half = i % (kTableSize / 2);
        const bool pole = half <= 8 || half >= kTableSize / 2 - 8;
        cosecant[i] = pole ? kNearZero : 1.f / sine[i];
    }
    for (int i = 0; i < kTableSize; ++i) {
        sine_wavetable[2 * i] = 2.f * sine[i] - sine[i + 1];
        sine_wavetable[2 * i + 1] = sine[i + 1] - sine[i];
    }
}

// Entries that plugins call while they load. The first definition of anything is the one
// that counts, and what they return is the same as in scsynth.

bool define_unit(const char* name, size_t size, UnitCtorFunc construct, UnitDtorFunc destroy, uint32 flags)
{
    const UnitDef definition { construct, destroy, static_cast<int64_t>(size), flags };
    const auto [place, is_new] = units.try_emplace(name, UnitClass { definition, Lookup() });
    if (is_new) {
        // The map's copy of the name stays where it is.
        place->second.name = place->first.c_str();
        place->second.name_size = static_cast<int64_t>(place->first.size());
    }
    return is_new;
}

bool define_generator(const char* name, BufGenFunc function)
{
    return generators.try_emplace(name, function).second;
}

bool define_plugin_command(const char* name, PlugInCmdFunc function, void* data)
{
    commands.push_back({ function, data });
    command_lookup.add(name, reinterpret_cast<int64_t>(&commands.back()));
    return true;
}

bool define_unit_command(const char* unit, const char* name, UnitCmdFunc function)
{
    const auto found = units.find(unit);
    if (found == units.end()) {
        return false;
    }
    UnitClass& defined = found->second;
    defined.lookup.add(name, reinterpret_cast<int64_t>(function));
    defined.commands = defined.lookup.start();
    defined.command_count = defined.lookup.count();
    return true;
}

// Entries for any time

int print(const char* format, ...)
{
    va_list arguments;
    va_start(arguments, format);
    int count = 0;
    if (printing_world && engine_holds_text(printing_world)) {
        char text[1024];
        count = std::vsnprintf(text, sizeof text, format, arguments);
        engine_print(printing_world, text, std::clamp(count, 0, static_cast<int>(sizeof text) - 1));
    } else {
        count = std::vprintf(format, arguments);
    }
    va_end(arguments);
    return count;
}

int32 random_seed()
{
    static int32 count = 0;
    return ++count;
}

void clear_outputs(Unit* unit, int count)
{
    for (uint32 i = 0; i < unit->mNumOutputs; ++i) {
        std::fill_n(unit->mOutBuf[i], count, 0.f);
    }
}

// Sound files

// src/sound.cinch writes and reads this struct at these offsets.
static_assert(sizeof(SF_INFO) == 32 && offsetof(SF_INFO, frames) == 0 && offsetof(SF_INFO, samplerate) == 8
    && offsetof(SF_INFO, channels) == 12 && offsetof(SF_INFO, format) == 16);

// Fill in the format for a name like "wav" and one like "int16". Returns whether there is
// no such format.
int choose_format(SF_INFO* info, const char* header, const char* samples)
{
    const std::string file = header ? header : "aiff";
    const std::string sample = samples ? samples : "int16";
    const int64_t format = sound_file_format(
        file.data(), static_cast<int64_t>(file.size()), sample.data(), static_cast<int64_t>(sample.size()));
    if (format) {
        info->format = static_cast<int>(format);
    }
    return format ? 0 : 1;
}

// Relays

// A relay is work that goes from one thread to another and back. The command that starts it
// counts as the first stage. The second and fourth stages are not for the audio thread, and
// the third stage and cleaning up are. A stage can say not to go on, and then there is only
// cleaning up.
struct Relay {
    AsyncStageFn second;
    AsyncStageFn third;
    AsyncStageFn fourth;
    AsyncFreeFn clean_up;
    void* data;
    // The number that src/client.cinch has for the client, or zero.
    int64_t client;
};

// Only one of the threads that don't run the world can ask for something at a time.
std::mutex asking;

// A score has only one thread.
bool runs(const World* world) { return running_world || !world->mRealTime; }

int64_t length_of(const char* text) { return text ? static_cast<int64_t>(std::strlen(text)) : -1; }

// Ask src/server.cinch to see to a relay, and to carry out a message after the third stage.
// Returns whether there was room for it. A score doesn't go on until the relay is done, so
// that happens here.
bool ask(World* world, Relay relay, const char* name, const void* message, int64_t size)
{
    if (!world->mRealTime) {
        const bool goes_on = (!relay.second || relay.second(world, relay.data))
            && (!relay.third || relay.third(world, relay.data));
        if (!goes_on || size <= 0) {
            if (goes_on && relay.fourth) {
                relay.fourth(world, relay.data);
            }
            if (relay.clean_up) {
                relay.clean_up(world, relay.data);
            }
            return true;
        }
        // The rest comes after the message.
        relay.second = nullptr;
        relay.third = nullptr;
    }
    std::unique_lock<std::mutex> guard(asking, std::defer_lock);
    if (!runs(world)) {
        guard.lock();
    }
    return engine_ask(world, runs(world), &relay, name, length_of(name), message, size);
}

int do_asynchronous_command(World* world, void* client, const char* name, void* data, AsyncStageFn second,
    AsyncStageFn third, AsyncStageFn fourth, AsyncFreeFn clean_up, int size, void* message)
{
    const Relay relay { second, third, fourth, clean_up, data,
        client ? *static_cast<const int64_t*>(client) : 0 };
    if (ask(world, relay, name, message, size)) {
        return 0;
    }
    if (runs(world) && clean_up) {
        clean_up(world, data);
    }
    return 1;
}

// A message between the threads is a relay with only some of the stages. What one function
// changes in the message has to reach the next, so they all get the same copy.

bool perform_message(World*, void* message)
{
    static_cast<FifoMsg*>(message)->Perform();
    return true;
}

bool send_from_audio_thread(World* world, FifoMsg& message)
{
    void* const room = runs(world) ? table.fRTAlloc(world, sizeof message) : nullptr;
    if (!room) {
        return false;
    }
    const auto clean_up = [](World* owner, void* copy) {
        static_cast<FifoMsg*>(copy)->Free();
        table.fRTFree(owner, copy);
    };
    const Relay relay { perform_message, nullptr, nullptr, clean_up, new (room) FifoMsg(message), 0 };
    if (ask(world, relay, nullptr, nullptr, 0)) {
        return true;
    }
    table.fRTFree(world, room);
    return false;
}

bool send_to_audio_thread(World* world, FifoMsg& message)
{
    if (running_world) {
        return false;
    }
    const auto finish = [](World*, void* data) {
        auto* const copy = static_cast<FifoMsg*>(data);
        copy->Free();
        delete copy;
        return true;
    };
    auto* const copy = new FifoMsg(message);
    if (ask(world, { nullptr, perform_message, finish, nullptr, copy, 0 }, nullptr, nullptr, 0)) {
        return true;
    }
    delete copy;
    return false;
}

bool no_scope(World*, int, int, int, ScopeBufferHnd&) { return false; }
void no_scope_push(World*, ScopeBufferHnd&, int) { }
void no_scope_release(World*, ScopeBufferHnd&) { }

// Fourier transforms

scfft* create_transform(size_t length, size_t window, SCFFT_WindowFunction shape, float* input, float* output,
    SCFFT_Direction direction, SCFFT_Allocator& memory)
{
    const auto samples = static_cast<int64_t>(length);
    const auto covered = static_cast<int64_t>(window);
    if (!running_world) {
        plan_transform(plans, samples);
        plan_transform(plans, covered);
    }
    const int64_t size = engine_transform_size(plans, samples, covered, shape, output);
    void* const transform = size ? memory.alloc(static_cast<size_t>(size)) : nullptr;
    if (transform) {
        engine_start_transform(
            static_cast<scfft*>(transform), plans, samples, covered, shape, direction, input, output);
    }
    return static_cast<scfft*>(transform);
}

void fill_interface()
{
    table.mSineSize = kTableSize;
    table.mSine = sine;
    table.mSineWavetable = sine_wavetable;
    table.mCosecant = cosecant;

    table.fPrint = print;
    table.fRanSeed = random_seed;
    table.fDefineUnit = define_unit;
    table.fDefinePlugInCmd = define_plugin_command;
    table.fDefineUnitCmd = define_unit_command;
    table.fDefineBufGen = define_generator;
    table.fClearUnitOutputs = clear_outputs;

    table.fNRTAlloc = std::malloc;
    table.fNRTRealloc = std::realloc;
    table.fNRTFree = std::free;
    table.fNRTLock = [](World*) { non_real_time.lock(); };
    table.fNRTUnlock = [](World*) { non_real_time.unlock(); };

    table.fRTAlloc = [](World* world, size_t bytes) {
        return reinterpret_cast<void*>(engine_allocate(world, static_cast<int64_t>(bytes)));
    };
    table.fRTRealloc = [](World* world, void* block, size_t bytes) {
        return reinterpret_cast<void*>(engine_reallocate(world, block, static_cast<int64_t>(bytes)));
    };
    table.fRTFree = engine_free;

    table.fNodeRun = [](Node* node, int run) { engine_run_node(node, run); };
    table.fNodeEnd = engine_end_node;
    table.fDoneAction = [](int action, Unit* unit) { engine_done(unit, action); };
    table.fGroup_DeleteAll = engine_empty_group;
    table.fGetNode
        = [](World* world, int id) { return reinterpret_cast<Node*>(engine_find_node(world, id)); };
    table.fGetGraph
        = [](World* world, int id) { return reinterpret_cast<Graph*>(engine_find_synth(world, id)); };
    table.fSendTrigger = [](Node* node, int id, float value) { engine_trigger(node, id, value); };
    table.fSendNodeReply = [](Node* node, int id, const char* address, int count, const float* values) {
        engine_reply(node, id, address, static_cast<int64_t>(std::strlen(address)), values, count);
    };

    table.fSendMsgFromRT = send_from_audio_thread;
    table.fSendMsgToRT = send_to_audio_thread;
    table.fSndFileFormatInfoFromStrings = choose_format;
    table.fDoAsynchronousCommand = do_asynchronous_command;
    table.fBufAlloc = [](SndBuf* buffer, int channels, int frames, double rate) -> int {
        return buffer_allocate(buffer, channels, frames, rate) ? 0 : 1;
    };
    table.fSCfftCreate = create_transform;
    table.fSCfftDoFFT = engine_transform_forward;
    table.fSCfftDoIFFT = engine_transform_inverse;
    table.fSCfftDestroy = [](scfft* transform, SCFFT_Allocator& memory) {
        if (transform) {
            memory.free(transform);
        }
    };
    table.fGetScopeBuffer = no_scope;
    table.fPushScopeBuffer = no_scope_push;
    table.fReleaseScopeBuffer = no_scope_release;
}

template <class Function> Function symbol(void* library, const char* name)
{
    return reinterpret_cast<Function>(dlsym(library, name));
}

// Load one library. Files that are not plugins for this interface are skipped.
bool load(const std::string& path)
{
    void* library = dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL);
    if (!library) {
        std::fprintf(stderr, "cannot load %s\n", dlerror());
        return false;
    }
    const auto version = symbol<int (*)()>(library, "api_version");
    const auto server = symbol<int (*)()>(library, "server_type");
    const auto start = symbol<void (*)(InterfaceTable*)>(library, "load");
    if (!version || !server || !start || version() != sc_api_version || server() != sc_server_scsynth) {
        dlclose(library);
        return false;
    }
    start(&table);
    libraries.push_back(library);
    return true;
}

} // namespace

void audio_thread_enter(World* world)
{
    flush_tiny_numbers();
    running_world = world;
    printing_world = world;
}

extern "C" {

// Load every plugin in the folders of a colon-separated list and below them.
// Returns how many there were.
int64_t plugins_open(const char* folders, int64_t length, void* transform_plans)
{
    plans = transform_plans;
    fill_tables();
    fill_interface();
    std::vector<std::string> paths;
    const std::string list(folders, static_cast<size_t>(length));
    for (size_t start = 0; start <= list.size();) {
        const size_t end = std::min(list.find(':', start), list.size());
        const std::string folder = list.substr(start, end - start);
        start = end + 1;
        std::error_code error;
        for (const auto& entry : std::filesystem::recursive_directory_iterator(folder, error)) {
            if (entry.path().extension() == ".so" || entry.path().extension() == ".scx") {
                paths.push_back(entry.path());
            }
        }
    }
    std::sort(paths.begin(), paths.end());
    return std::count_if(paths.begin(), paths.end(), load);
}

// UIUGens aborts the program at exit if this has not stopped it.
void plugins_close()
{
    for (void* library : libraries) {
        if (const auto stop = symbol<void (*)()>(library, "unload")) {
            stop();
        }
    }
    std::fflush(stdout);
}

InterfaceTable* plugins_table() { return &table; }

const UnitDef* plugins_unit(const char* name, int64_t length)
{
    const auto found = units.find(std::string(name, static_cast<size_t>(length)));
    return found == units.end() ? nullptr : &found->second;
}

int64_t plugins_has_generator(const char* name, int64_t length)
{
    return generators.count(std::string(name, static_cast<size_t>(length)));
}

const int64_t* plugins_commands() { return command_lookup.start(); }

int64_t plugins_command_count() { return command_lookup.count(); }

// What plugins know a client by: where its number is. They can hold on to the address. It has
// some room after it, for plugins that make a copy of what is there and give that back.
const void* client_address(int64_t number)
{
    static std::unordered_map<int64_t, std::array<int64_t, 16>> clients;
    std::array<int64_t, 16>& place = clients[number];
    place[0] = number;
    return place.data();
}

// Calls through the pointers that plugins supply

void unit_construct(Unit* unit) { unit->mUnitDef->construct(unit); }

void unit_calculate(Unit* unit) { unit->mCalcFunc(unit, unit->mBufLength); }

void unit_destroy(Unit* unit)
{
    if (const UnitDtorFunc destroy = unit->mUnitDef->destroy) {
        destroy(unit);
    }
}

// Commands get all of the arguments of the message, as OSC data with its type tags, and read
// on from after their own name.

void plugin_command(const Command* command, World* world, const char* arguments, int64_t size, void* client)
{
    sc_msg_iter reader(static_cast<int>(size), arguments);
    reader.gets();
    command->function(world, command->data, &reader, client);
}

void unit_command(Unit* unit, UnitCmdFunc function, const char* arguments, int64_t size)
{
    sc_msg_iter reader(static_cast<int>(size), arguments);
    reader.geti();
    reader.geti();
    reader.gets();
    function(unit, &reader);
}

int64_t stage_run(AsyncStageFn stage, World* world, void* data)
{
    // This can be on any thread.
    flush_tiny_numbers();
    return stage(world, data);
}

void stage_clean_up(AsyncFreeFn clean_up, World* world, void* data) { clean_up(world, data); }

void random_start(RGen* generator, int64_t seed) { generator->init(static_cast<uint32>(seed)); }

// Fill a buffer record and allocate its samples. If it has a sound file open, that stays.
// Returns where the samples are, or 0 if there is no memory.
int64_t buffer_allocate(SndBuf* buffer, int64_t channels, int64_t frames, double rate)
{
    const int64_t samples = channels * frames;
    const size_t line = 64;
    const size_t bytes = (static_cast<size_t>(samples) * sizeof(float) / line + 1) * line;
    void* data = std::aligned_alloc(line, bytes);
    if (!data) {
        return 0;
    }
    // Clearing the memory here also makes the system supply all of it now. With calloc
    // the audio thread would wait for each page when it first used it.
    std::memset(data, 0, bytes);
    int mask = 1;
    while (2LL * mask <= samples) {
        mask *= 2;
    }
    void* const file = buffer->sndfile;
    *buffer = SndBuf();
    buffer->sndfile = file;
    buffer->samplerate = rate;
    buffer->sampledur = rate > 0 ? 1.0 / rate : 0.0;
    buffer->data = static_cast<float*>(data);
    buffer->channels = static_cast<int>(channels);
    buffer->samples = static_cast<int>(samples);
    buffer->frames = static_cast<int>(frames);
    buffer->mask = mask - 1;
    buffer->mask1 = mask - 2;
    return reinterpret_cast<int64_t>(data);
}

// Change the control side's record of a buffer. DiskIO's own thread goes by those records
// for what to read and write, and has this lock while it does. If it has the lock now, this
// waits for it or returns 0.
int64_t buffer_change(SndBuf* record, const SndBuf* changed, int64_t waits)
{
    std::unique_lock<std::mutex> guard(non_real_time, std::defer_lock);
    if (waits) {
        guard.lock();
    } else if (!guard.try_lock()) {
        return 0;
    }
    *record = *changed;
    return 1;
}

// Take the open file from the control side's record of a buffer, once DiskIO's own thread
// isn't using it.
void* buffer_take_file(SndBuf* record)
{
    const std::lock_guard<std::mutex> guard(non_real_time);
    return std::exchange(record->sndfile, nullptr);
}

// Copy a channel. The steps are from one of its samples to the next.
void copy_channel(const float* from, int64_t from_step, float* to, int64_t to_step, int64_t count)
{
    for (int64_t i = 0; i < count; ++i) {
        to[i * to_step] = from[i * from_step];
    }
}

void clip_samples(const float* from, float* to, int64_t count)
{
    for (int64_t i = 0; i < count; ++i) {
        to[i] = std::fmin(std::fmax(from[i], -1.0f), 1.0f);
    }
}

void flush_tiny_numbers()
{
    _MM_SET_FLUSH_ZERO_MODE(_MM_FLUSH_ZERO_ON);
    _MM_SET_DENORMALS_ZERO_MODE(_MM_DENORMALS_ZERO_ON);
}

double wall_seconds() { return between(program_start, read_clock(CLOCK_REALTIME)); }

double steady_seconds() { return between(steady_start, read_clock(CLOCK_MONOTONIC)); }

// When the program started, as OSC gives times: units of 2^-32 seconds since the
// start of 1900.
int64_t start_stamp()
{
    const uint64_t seconds = static_cast<uint64_t>(program_start.tv_sec) + 2208988800u;
    const uint64_t fraction = (static_cast<uint64_t>(program_start.tv_nsec) << 32) / 1000000000u;
    return static_cast<int64_t>((seconds << 32) + fraction);
}

// Note that this thread runs a score.
void score_enter(World* world) { printing_world = world; }

// Keep every page that this program uses from being swapped out. Cinch reserves far more
// addresses for its heap than it uses, so those pages mustn't all be brought in now. Returns
// 0 if it can't. With a limit, getting more memory would fail once that is reached.
int64_t lock_memory()
{
    rlimit limit {};
    return getrlimit(RLIMIT_MEMLOCK, &limit) == 0 && limit.rlim_cur == RLIM_INFINITY
            && mlockall(MCL_CURRENT | MCL_FUTURE | MCL_ONFAULT) == 0
        ? 1
        : 0;
}

// Write out each line as it ends, for a program that reads what this one prints.
void console_by_line() { std::setvbuf(stdout, nullptr, _IOLBF, 0); }

void console_write(const char* text, int64_t length)
{
    std::fwrite(text, 1, static_cast<size_t>(length), stdout);
}

// Run a buffer generator such as "sine1". The arguments are OSC data with its
// type tags.
void buffer_generate(
    World* world, SndBuf* buffer, const char* name, int64_t length, const char* arguments, int64_t size)
{
    const auto found = generators.find(std::string(name, static_cast<size_t>(length)));
    if (found != generators.end()) {
        // This can be on any thread.
        flush_tiny_numbers();
        sc_msg_iter reader(static_cast<int>(size), arguments);
        found->second(world, buffer, &reader);
    }
}

} // extern "C"
