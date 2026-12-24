// What the audio thread does before it runs the engine.

#pragma once

#include "SC_PlugIn.h"

// Treat numbers too small for full precision as zero, on this thread. Arithmetic on
// them is slow, and the end of every echo is made of them.
extern "C" void flush_tiny_numbers();

// Note that this thread is the one that runs a world. What plugins print here goes
// through a queue.
void audio_thread_enter(World* world);

// Seconds since the program started. The first is by the clock that clients use for
// the times of bundles, which can be corrected while the program runs. The second
// never goes back.
extern "C" double wall_seconds();
extern "C" double steady_seconds();
