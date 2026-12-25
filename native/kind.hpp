// What the host keeps about a unit generator class. The plugin headers name this
// struct and leave its contents to the host.
#pragma once

#include "SC_PlugIn.h"

struct UnitDef {
    UnitCtorFunc construct;
    UnitDtorFunc destroy;
    int64_t size;
    int64_t flags;
    // Pairs of a number that stands for a command's name and the command's function, in
    // order of the numbers.
    int64_t* commands;
    int64_t command_count;
};
