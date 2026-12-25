// A plugin that prints everything its host shows to plugins.
//
// Rendering one score with scsynth and with sccinch and comparing what this
// prints checks the engine's side of the plugin interface field by field.
//
//   Inspect.kr(buffer)     prints when it is constructed and when it first runs
//   InspectTables.ir       prints checksums of the lookup tables
//   InspectMemory.ir       prints how many bytes the C library has given out
//
// There are also two buffer generators. "hold" keeps the host's lock for some seconds, as
// DiskIO's own thread does, and then prints whether the control side's record of the buffer
// changed. "transform" does a Fourier transform and prints a checksum of the result.

#include "SC_PlugIn.h"

#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <future>
#include <malloc.h>
#include <thread>
#include <vector>

static InterfaceTable* ft;

struct Inspect : public Unit {
    int runs;
};

static void print_rate(const char* name, const Rate& rate)
{
    Print("  %s: sampleRate %.17g sampleDur %.17g bufDur %.17g bufRate %.17g slope %.17g radians %.17g "
          "length %d "
          "filter %d %d %.17g\n",
        name, rate.mSampleRate, rate.mSampleDur, rate.mBufDuration, rate.mBufRate, rate.mSlopeFactor,
        rate.mRadiansPerSample, rate.mBufLength, rate.mFilterLoops, rate.mFilterRemain, rate.mFilterSlope);
}

static void print_world(const World* world)
{
    Print("world: rate %.17g length %d counter %d audio %u control %u in %u out %u buffers %u\n",
        world->mSampleRate, world->mBufLength, world->mBufCounter, world->mNumAudioBusChannels,
        world->mNumControlBusChannels, world->mNumInputs, world->mNumOutputs, world->mNumSndBufs);
    Print("  generators %u units %u graphs %u groups %u offset %d subsample %.9g realTime %d running %d "
          "verbosity %d "
          "errors %d\n",
        world->mNumRGens, world->mNumUnits, world->mNumGraphs, world->mNumGroups, world->mSampleOffset,
        world->mSubsampleOffset, world->mRealTime, world->mRunning, world->mVerbosity,
        world->mErrorNotification);
    Print("  touched: audio %d %d control %d %d\n", world->mAudioBusTouched[0], world->mAudioBusTouched[20],
        world->mControlBusTouched[0], world->mControlBusTouched[20]);
    print_rate("full", world->mFullRate);
    print_rate("block", world->mBufRate);
}

static void print_node(const char* name, const Node* node)
{
    if (node) {
        Print("  %s: id %d group %d\n", name, node->mID, node->mIsGroup);
    } else {
        Print("  %s: none\n", name);
    }
}

static int unit_index(const Graph* graph, const Unit* unit)
{
    for (uint32 i = 0; i < graph->mNumUnits; ++i) {
        if (graph->mUnits[i] == unit) {
            return static_cast<int>(i);
        }
    }
    return -1;
}

static const char* rate_name(const World* world, const Rate* rate)
{
    return rate == &world->mFullRate ? "full" : rate == &world->mBufRate ? "block" : "other";
}

// Vector code in plugins depends on the alignment of buffers, but only if it can
// work on whole vectors.
static bool aligned(const Unit* unit, const float* samples)
{
    return unit->mWorld->mBufLength % 16 != 0 || reinterpret_cast<uintptr_t>(samples) % 32 == 0;
}

static void print_wire(
    const Graph* graph, const char* name, const Unit* unit, const Wire* wire, const float* samples)
{
    Print("    %s: from %d rate %d buffer %s aligned %d scalar %.9g\n", name,
        wire->mFromUnit ? unit_index(graph, wire->mFromUnit) : -1, wire->mCalcRate,
        samples == &wire->mScalarValue ? "scalar"
            : samples == wire->mBuffer ? "wire"
                                       : "other",
        samples == &wire->mScalarValue || aligned(unit, samples),
        samples == &wire->mScalarValue && !wire->mFromUnit ? wire->mScalarValue : 0.f);
}

static void print_graph(const Graph* graph)
{
    Print(
        "graph: id %d wires %u controls %u units %u active %u offset %d subsample %.9g localBuffers %d %d\n",
        graph->mNode.mID, graph->mNumWires, graph->mNumControls, graph->mNumUnits, graph->mNumCalcUnits,
        graph->mSampleOffset, graph->mSubsampleOffset, graph->localBufNum, graph->localMaxBufNum);
    Print("  local buses %d %d generator %d\n", graph->mLocalAudioBusUnit != nullptr,
        graph->mLocalControlBusUnit != nullptr, static_cast<int>(graph->mRGen - graph->mNode.mWorld->mRGen));
    print_node("node", &graph->mNode);
    print_node("previous", graph->mNode.mPrev);
    print_node("next", graph->mNode.mNext);
    for (uint32 i = 0; i < graph->mNumControls; ++i) {
        Print("  control %u: value %.9g rate %d offset %d %s\n", i, graph->mControls[i],
            graph->mControlRates[i], graph->mControlRates[i] == 2 ? graph->mAudioBusOffsets[i] : 0,
            graph->mMapControls[i] == &graph->mControls[i] ? "own" : "mapped");
    }
    for (uint32 i = 0; i < graph->mNumCalcUnits; ++i) {
        Print("  active %u: unit %d\n", i, unit_index(graph, graph->mCalcUnits[i]));
    }
    for (uint32 i = 0; i < graph->mNumUnits; ++i) {
        const Unit* unit = graph->mUnits[i];
        Print("  unit %u: rate %d special %d index %d done %d length %d %s in %u out %u\n", i,
            unit->mCalcRate, unit->mSpecialIndex, unit->mParentIndex, unit->mDone, unit->mBufLength,
            rate_name(unit->mWorld, unit->mRate), unit->mNumInputs, unit->mNumOutputs);
        for (uint32 k = 0; k < unit->mNumInputs; ++k) {
            print_wire(graph, "input", unit, unit->mInput[k], unit->mInBuf[k]);
        }
        for (uint32 k = 0; k < unit->mNumOutputs; ++k) {
            print_wire(graph, "output", unit, unit->mOutput[k], unit->mOutBuf[k]);
        }
    }
}

static void print_buffer(const World* world, int index)
{
    if (index < 0 || index >= static_cast<int>(world->mNumSndBufs)) {
        return;
    }
    const SndBuf& buffer = world->mSndBufs[index];
    Print("buffer %d: rate %.17g duration %.17g data %d channels %d samples %d frames %d mask %d %d coord %d "
          "file %d\n",
        index, buffer.samplerate, buffer.sampledur, buffer.data != nullptr, buffer.channels, buffer.samples,
        buffer.frames, buffer.mask, buffer.mask1, buffer.coord, buffer.sndfile != nullptr);
}

static void print_all(const Unit* unit, const char* when)
{
    Print("-- %s\n", when);
    print_world(unit->mWorld);
    print_graph(unit->mParent);
    print_buffer(unit->mWorld, static_cast<int>(unit->mInBuf[0][0]));
}

static void Inspect_next(Inspect* unit, int count)
{
    if (unit->runs++ == 0) {
        print_all(unit, "run");
        Print("  count %d\n", count);
    }
    OUT0(0) = 0.f;
}

static void Inspect_Ctor(Inspect* unit)
{
    print_all(unit, "construct");
    unit->runs = 0;
    SETCALC(Inspect_next);
    OUT0(0) = 0.f;
}

static void InspectTables_Ctor(Unit* unit)
{
    const int size = static_cast<int>(ft->mSineSize);
    double sine = 0, wavetable = 0, cosecant = 0;
    for (int i = 0; i <= size; ++i) {
        sine += (i + 1) * static_cast<double>(ft->mSine[i]);
        cosecant += std::log(std::fabs(ft->mCosecant[i])) * (i + 1) * (ft->mCosecant[i] < 0 ? -1 : 1);
    }
    for (int i = 0; i < 2 * size; ++i) {
        wavetable += (i + 1) * static_cast<double>(ft->mSineWavetable[i]);
    }
    Print("tables: size %d sine %.17g wavetable %.17g cosecant %.17g\n", size, sine, wavetable, cosecant);
    OUT0(0) = 0.f;
}

static void InspectMemory_Ctor(Unit* unit)
{
    const struct mallinfo2 memory = mallinfo2();
    Print("memory: %zu bytes\n", memory.uordblks + memory.hblkhd);
    OUT0(0) = 0.f;
}

static void hold(World* world, SndBuf* buffer, sc_msg_iter* arguments)
{
    const SndBuf* const record = world->mSndBufsNonRealTimeMirror + (buffer - world->mSndBufs);
    const std::chrono::duration<float> time(arguments->getf());
    std::promise<void> locked;
    std::thread([=, &locked] {
        (*ft->fNRTLock)(world);
        const SndBuf before = *record;
        locked.set_value();
        std::this_thread::sleep_for(time);
        const bool same = std::memcmp(&before, record, sizeof before) == 0;
        (*ft->fNRTUnlock)(world);
        Print("the record %s\n", same ? "stayed the same" : "changed");
    }).detach();
    locked.get_future().wait();
}

struct Heap : public SCFFT_Allocator {
    void* alloc(size_t size) override { return std::malloc(size); }
    void free(void* memory) override { std::free(memory); }
};

// The arguments are the size, the length and shape of the window, 1 for a forward transform,
// 1 for an output that replaces the input, and how many samples after a multiple of 64
// bytes both of them start.
static void transform(World*, SndBuf*, sc_msg_iter* arguments)
{
    const int size = arguments->geti();
    const int window = arguments->geti();
    const int shape = arguments->geti();
    const bool forward = arguments->geti() != 0;
    const bool replace = arguments->geti() != 0;
    const int start = arguments->geti();
    const size_t line = 16;
    const size_t room = (static_cast<size_t>(std::max(size, 0)) / line + 2) * line;
    std::vector<float> memory(2 * room + line);
    const size_t skipped = (64 - reinterpret_cast<uintptr_t>(memory.data()) % 64) % 64 / sizeof(float);
    float* const input = memory.data() + skipped + start;
    float* const output = replace ? input : input + room;
    RGen random;
    random.init(1234);
    for (int i = 0; i < size; ++i) {
        input[i] = random.frand2();
    }
    Heap heap;
    scfft* const made = scfft_create(static_cast<size_t>(size), static_cast<size_t>(window),
        static_cast<SCFFT_WindowFunction>(shape), input, output, forward ? kForward : kBackward, heap);
    Print("transform %d window %d %d forward %d replace %d: ", size, window, shape, forward, replace);
    if (!made) {
        Print("none\n");
        return;
    }
    if (forward) {
        scfft_dofft(made);
    } else {
        scfft_doifft(made);
    }
    scfft_destroy(made, heap);
    uint32 sum = 0;
    for (int i = 0; i < size; ++i) {
        uint32 bits;
        std::memcpy(&bits, output + i, sizeof bits);
        sum = sum * 16777619u + bits;
    }
    Print("%08x\n", sum);
}

PluginLoad(Inspect)
{
    ft = inTable;
    DefineSimpleUnit(Inspect);
    (*ft->fDefineBufGen)("hold", &hold);
    (*ft->fDefineBufGen)("transform", &transform);
    (*ft->fDefineUnit)("InspectTables", sizeof(Unit), (UnitCtorFunc)&InspectTables_Ctor, 0, 0);
    (*ft->fDefineUnit)("InspectMemory", sizeof(Unit), (UnitCtorFunc)&InspectMemory_Ctor, 0, 0);
}
