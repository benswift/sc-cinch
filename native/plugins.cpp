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
#include <cmath>
#include <cstdarg>
#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <dlfcn.h>
#include <filesystem>
#include <mutex>
#include <pmmintrin.h>
#include <string>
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
int64_t engine_transform_size(
    const void* plans, int64_t length, int64_t window, int64_t shape, const float* output);
void engine_start_transform(scfft* transform, const void* plans, int64_t length, int64_t window,
    int64_t shape, int64_t direction, const float* input, float* output);
void engine_transform_forward(scfft* transform);
void engine_transform_inverse(scfft* transform);
}

// Exported by src/fourier.cinch, and not for the audio thread.
extern "C" void plan_transform(void* plans, int64_t length);

extern "C" int64_t buffer_allocate(SndBuf* buffer, int64_t channels, int64_t frames, double rate);

namespace {

std::vector<void*> libraries;
std::unordered_map<std::string, UnitDef> units;
std::unordered_map<std::string, BufGenFunc> generators;
std::mutex non_real_time;
InterfaceTable table;

// What src/fourier.cinch has ready for transforms.
void* plans;
thread_local World* running_world = nullptr;

// Time

timespec read_clock(clockid_t clock)
{
    timespec time { };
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

// Entries that plugins call while they load

bool define_unit(const char* name, size_t size, UnitCtorFunc construct, UnitDtorFunc destroy, uint32 flags)
{
    units[name] = UnitDef { construct, destroy, static_cast<int64_t>(size), flags };
    return true;
}

bool define_generator(const char* name, BufGenFunc function)
{
    generators[name] = function;
    return true;
}

bool define_plugin_command(const char*, PlugInCmdFunc, void*) { return true; }

bool define_unit_command(const char*, const char*, UnitCmdFunc) { return true; }

// Entries for any time

int print(const char* format, ...)
{
    va_list arguments;
    va_start(arguments, format);
    int count = 0;
    if (running_world) {
        char text[1024];
        count = std::vsnprintf(text, sizeof text, format, arguments);
        engine_print(running_world, text, std::clamp(count, 0, static_cast<int>(sizeof text) - 1));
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

int no_sound_file(SF_INFO*, const char*, const char*) { return 1; }

bool no_message(World*, FifoMsg&) { return false; }

int no_asynchronous_command(
    World*, void*, const char*, void*, AsyncStageFn, AsyncStageFn, AsyncStageFn, AsyncFreeFn, int, void*)
{
    return 1;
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

    table.fSendMsgFromRT = no_message;
    table.fSendMsgToRT = no_message;
    table.fSndFileFormatInfoFromStrings = no_sound_file;
    table.fDoAsynchronousCommand = no_asynchronous_command;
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

// Calls through the pointers that plugins supply

void unit_construct(Unit* unit) { unit->mUnitDef->construct(unit); }

void unit_calculate(Unit* unit) { unit->mCalcFunc(unit, unit->mBufLength); }

void unit_destroy(Unit* unit)
{
    if (const UnitDtorFunc destroy = unit->mUnitDef->destroy) {
        destroy(unit);
    }
}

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
    *buffer = SndBuf { };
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
