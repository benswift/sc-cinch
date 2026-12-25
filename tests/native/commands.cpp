// A plugin with commands of every kind. It notes what happens to them, in what order, and
// on which thread.
//
//   /cmd "show" ...        notes the arguments that it gets
//   /cmd "relay" ...       is an asynchronous command, see `relay` for its arguments
//   /cmd "send" ...        sends messages between the threads, see `send`
//   /cmd "format" a b      notes the format of a sound file with those names
//   /cmd "defined"         notes what the host said when the plugin defined things
//   /cmd "report" n        prints the notes. If n is 1 they have numbers, and if it is 2
//                          each thread has its own numbers
//
// Commanded.kr(number, action, asks) notes when it is constructed, when it first runs and
// when it goes. Its commands are "show" and "act", which does one of the done actions. The
// second input is an action to do when it is constructed. It asks for an asynchronous
// command when it is constructed if the third input is 1, and when it first runs if it is 2.
//
// In a score the notes are printed at once, in order with what the host prints.

// SC_sndfile_stub.h needs this and doesn't include it.
#include <sys/types.h>

#include "SC_PlugIn.h"
#include "SC_sndfile_stub.h"

#include <array>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

struct Note {
    bool is_audio;
    std::string text;
};

static InterfaceTable* ft;
static std::mutex noting;
static std::vector<Note> notes;
static std::thread::id audio_thread;
static std::string defined;

static void note(const World* world, const char* format, ...)
{
    char text[1024];
    va_list arguments;
    va_start(arguments, format);
    std::vsnprintf(text, sizeof text, format, arguments);
    va_end(arguments);
    if (!world->mRealTime) {
        Print("%s\n", text);
        return;
    }
    const std::lock_guard<std::mutex> guard(noting);
    notes.push_back({ std::this_thread::get_id() == audio_thread, text });
}

// Live servers don't start at the same time.
static int block(const World* world) { return world->mRealTime ? -1 : world->mBufCounter; }

// What is left of a message, with everything that the host fills in.
static std::string describe(const sc_msg_iter* arguments)
{
    std::string text = "size " + std::to_string(arguments->size) + " count "
        + std::to_string(arguments->count) + " tags " + (arguments->tags ? arguments->tags : "none")
        + " rest";
    for (const char* p = arguments->rdpos; p < arguments->endpos; ++p) {
        char byte[4];
        std::snprintf(byte, sizeof byte, " %02x", static_cast<unsigned char>(*p));
        text += byte;
    }
    return text;
}

static void show(World* world, void* user, sc_msg_iter* arguments, void* client)
{
    note(world, "show, user data %d, client %d, offset %d %.9g: %s", *static_cast<int*>(user),
        client != nullptr, world->mSampleOffset, world->mSubsampleOffset, describe(arguments).c_str());
}

static void second_show(World* world, void*, sc_msg_iter*, void*) { note(world, "the second show"); }

// An asynchronous command

struct Plan {
    std::string name;
    int answers;
    int again;
    void* client;
};

static void start(World* world, Plan* plan, int omitted, int size, char* message);

static bool stage(World* world, void* data, int number)
{
    const auto* const plan = static_cast<Plan*>(data);
    const bool goes_on = plan->answers >> (number - 2) & 1;
    // The control side's record of a buffer shows which jobs came before this. On a live server
    // the audio side's can change while the other thread is in the last stage.
    const SndBuf* const buffer = number == 2 ? world->mSndBufsNonRealTimeMirror : world->mSndBufs;
    const int frames = number == 4 && world->mRealTime ? 0 : buffer->frames;
    note(world, "stage %d of %s: %d, %d frames", number, plan->name.c_str(), goes_on, frames);
    if (plan->again == number) {
        start(world, new Plan { "inner", 7, 0, plan->client }, 0, 0, nullptr);
    }
    return goes_on;
}

static bool second(World* world, void* plan) { return stage(world, plan, 2); }
static bool third(World* world, void* plan) { return stage(world, plan, 3); }
static bool fourth(World* world, void* plan) { return stage(world, plan, 4); }

static void clean_up(World* world, void* plan)
{
    note(world, "clean up after %s", static_cast<Plan*>(plan)->name.c_str());
    delete static_cast<Plan*>(plan);
}

static void start(World* world, Plan* plan, int omitted, int size, char* message)
{
    static const char* const names[] = { "a", "b", "inner", "unit" };
    const char* name = nullptr;
    for (const char* known : names) {
        name = plan->name == known ? known : name;
    }
    const int answer = (*ft->fDoAsynchronousCommand)(world, plan->client, name, plan,
        omitted & 1 ? nullptr : &second, omitted & 2 ? nullptr : &third, omitted & 4 ? nullptr : &fourth,
        omitted & 8 ? nullptr : &clean_up, size, message);
    if (answer != 0) {
        note(world, "the host said %d", answer);
    }
}

// The arguments are a name, which stages say to go on (1 for the second, 2 for the third, 4
// for the fourth), which functions to leave out (the same, and 8 for cleaning up), which
// stage starts another command, and a completion message. The host doesn't get to see any
// name but "a" and "b". If the first number has 8 in it there is no client, and if it has 16
// in it the host gets a copy of what is at the client's address.
static void relay(World* world, void*, sc_msg_iter* arguments, void* client)
{
    audio_thread = std::this_thread::get_id();
    const std::string name = arguments->gets("");
    const int answers = arguments->geti(7);
    const int omitted = arguments->geti();
    const int again = arguments->geti();
    std::vector<char> message(arguments->remain() > 0 ? arguments->getbsize() : 0);
    if (!message.empty()) {
        arguments->getb(message.data(), message.size());
    }
    static std::array<char, 64> copy;
    if (answers & 16) {
        std::memcpy(copy.data(), client, copy.size());
        client = copy.data();
    }
    start(world, new Plan { name, answers, again, answers & 8 ? nullptr : client }, omitted,
        static_cast<int>(message.size()), message.data());
    // The host has to have copied it.
    std::memset(message.data(), 0x55, message.size());
}

// Messages between the threads

static void freed(FifoMsg* message)
{
    note(message->mWorld, "free %ld", reinterpret_cast<long>(message->mData));
}

static void performed(FifoMsg* message)
{
    const long number = reinterpret_cast<long>(message->mData);
    note(message->mWorld, "perform %ld", number);
    // What this changes has to be there when the message is freed.
    message->mData = reinterpret_cast<void*>(number + 1000);
    if (number > 0) {
        FifoMsg next;
        next.Set(message->mWorld, performed, freed, reinterpret_cast<void*>(number - 1));
        const auto send = number % 2 ? ft->fSendMsgToRT : ft->fSendMsgFromRT;
        note(message->mWorld, "sent %ld: %d", number - 1, (*send)(message->mWorld, next));
    }
}

// The arguments are how many times a message goes on to the other thread, which has to be an
// odd number or zero, which of its functions to leave out, and how many messages to send.
static void send(World* world, void*, sc_msg_iter* arguments, void*)
{
    audio_thread = std::this_thread::get_id();
    const long number = arguments->geti();
    const int omitted = arguments->geti();
    const int count = arguments->geti(1);
    for (int i = 0; i < count; ++i) {
        FifoMsg message;
        message.Set(world, omitted & 1 ? nullptr : performed, omitted & 2 ? nullptr : freed,
            reinterpret_cast<void*>(number));
        note(world, "sent %ld: %d", number, (*ft->fSendMsgFromRT)(world, message));
    }
}

static void format(World* world, void*, sc_msg_iter* arguments, void*)
{
    SF_INFO info { -1, -2, -3, -4, -5, -6 };
    const char* const header = arguments->gets();
    const char* const samples = arguments->gets();
    const int answer = (*ft->fSndFileFormatInfoFromStrings)(&info, header, samples);
    note(world, "format %s %s: %d %x, others %d %d %d %d %d", header ? header : "none",
        samples ? samples : "none", answer, info.format, static_cast<int>(info.frames), info.samplerate,
        info.channels, info.sections, info.seekable);
}

static void show_defined(World* world, void*, sc_msg_iter*, void*) { note(world, "%s", defined.c_str()); }

static void report(World*, void*, sc_msg_iter* arguments, void*)
{
    const int numbering = arguments->geti();
    int audio = 0;
    int other = 0;
    const std::lock_guard<std::mutex> guard(noting);
    for (const Note& each : notes) {
        int& last = each.is_audio || numbering < 2 ? audio : other;
        last += numbering > 0;
        Print("%s %d: %s\n", each.is_audio ? "audio" : "other", last, each.text.c_str());
    }
    notes.clear();
}

// A unit with commands

struct Commanded : public Unit {
    int runs;
};

static int number_of(Unit* unit) { return static_cast<int>(IN0(0)); }

static void ask(Unit* unit, int when)
{
    if (static_cast<int>(IN0(2)) == when) {
        audio_thread = std::this_thread::get_id();
        char message[] = "/cmd\0\0\0\0,s\0\0show\0\0\0";
        start(unit->mWorld, new Plan { "unit", 7, 0, nullptr }, 0, sizeof message, message);
        note(unit->mWorld, "unit %d has asked", number_of(unit));
    }
}

static void Commanded_next(Commanded* unit, int)
{
    if (unit->runs++ == 0) {
        note(unit->mWorld, "unit %d runs in block %d", number_of(unit), block(unit->mWorld));
        ask(unit, 2);
    }
    OUT0(0) = 0.f;
}

static void Commanded_Ctor(Commanded* unit)
{
    audio_thread = std::this_thread::get_id();
    note(unit->mWorld, "unit %d starts in block %d", number_of(unit), block(unit->mWorld));
    unit->runs = 0;
    SETCALC(Commanded_next);
    OUT0(0) = 0.f;
    DoneAction(static_cast<int>(IN0(1)), unit);
    ask(unit, 1);
}

// On a live server, how many there were is a matter of time.
static void Commanded_Dtor(Commanded* unit)
{
    note(unit->mWorld, "a unit goes after %d blocks", unit->mWorld->mRealTime ? -1 : unit->runs);
}

static void second_Ctor(Commanded* unit) { note(unit->mWorld, "the second Commanded"); }

static void unit_show(Unit* unit, sc_msg_iter* arguments)
{
    note(unit->mWorld, "unit %d: %s", number_of(unit), describe(arguments).c_str());
}

static void unit_act(Unit* unit, sc_msg_iter* arguments)
{
    const int action = arguments->geti();
    note(unit->mWorld, "unit %d does %d", number_of(unit), action);
    DoneAction(action, unit);
}

static void second_unit_show(Unit* unit, sc_msg_iter*) { note(unit->mWorld, "the second unit show"); }

static void fill(World* world, SndBuf*, sc_msg_iter*) { note(world, "the first fill"); }

static void second_fill(World* world, SndBuf*, sc_msg_iter*) { note(world, "the second fill"); }

static void noted(const char* what, int answer)
{
    defined += (defined.empty() ? "" : ", ") + std::string(what) + " " + std::to_string(answer);
}

PluginLoad(Commands)
{
    ft = inTable;
    static int data[] = { 7, 8 };
    const auto unit = [](const char* name, UnitCtorFunc construct) {
        return (*ft->fDefineUnit)(
            name, sizeof(Commanded), construct, reinterpret_cast<UnitDtorFunc>(&Commanded_Dtor), 0);
    };
    noted("early", (*ft->fDefineUnitCmd)("Commanded", "show", &second_unit_show));
    noted("unit", unit("Commanded", reinterpret_cast<UnitCtorFunc>(&Commanded_Ctor)));
    noted("again", unit("Commanded", reinterpret_cast<UnitCtorFunc>(&second_Ctor)));
    noted("unit command", (*ft->fDefineUnitCmd)("Commanded", "show", &unit_show));
    noted("again", (*ft->fDefineUnitCmd)("Commanded", "show", &second_unit_show));
    noted("another", (*ft->fDefineUnitCmd)("Commanded", "act", &unit_act));
    noted("no unit", (*ft->fDefineUnitCmd)("Missing", "show", &unit_show));
    noted("generator", (*ft->fDefineBufGen)("fill", &fill));
    noted("again", (*ft->fDefineBufGen)("fill", &second_fill));
    noted("command", (*ft->fDefinePlugInCmd)("show", &show, data));
    noted("again", (*ft->fDefinePlugInCmd)("show", &second_show, data + 1));
    (*ft->fDefinePlugInCmd)("relay", &relay, nullptr);
    (*ft->fDefinePlugInCmd)("send", &send, nullptr);
    (*ft->fDefinePlugInCmd)("format", &format, nullptr);
    (*ft->fDefinePlugInCmd)("defined", &show_defined, nullptr);
    (*ft->fDefinePlugInCmd)("report", &report, nullptr);
}
