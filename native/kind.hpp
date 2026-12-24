// What the host keeps about a unit generator class. The plugin headers name this
// struct and leave its contents to the host.
#pragma once

#include "SC_PlugIn.h"

struct UnitDef {
    UnitCtorFunc construct;
    UnitDtorFunc destroy;
    int64_t size;
    int64_t flags;
};
