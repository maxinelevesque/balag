// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Phase0 native linear-limit probe, NOT the nonlinear production filter.
#include "SC_PlugIn.h"
#include <cmath>
#include <limits>

static InterfaceTable* ft;
struct BalagCircuitProbe : public Unit {
    double bandMemory, lowMemory;
    unsigned long long samples;
    bool failed;
};

static void next(BalagCircuitProbe* unit, int count) {
    const double frequency = IN0(1), damping = IN0(2);
    if (!std::isfinite(frequency) || frequency < 20 || frequency > 5000
        || !std::isfinite(damping) || damping < .1 || damping > 1.95) {
        if (!unit->failed) Print("BALAG_CIRCUIT_ERROR invalid probe parameter\n");
        unit->failed = true;
    }
    const double g = 3.14159265358979323846 * frequency / SAMPLERATE;
    const double denominator = 1 + g * (g + damping);
    for (int i = 0; i < count; ++i) {
        const double input = INRATE(0) == calc_FullRate ? IN(0)[i] : IN0(0);
        if (!std::isfinite(input) || std::abs(input) > 10) {
            if (!unit->failed) Print("BALAG_CIRCUIT_ERROR invalid probe voltage\n");
            unit->failed = true;
        }
        if (unit->failed) {
            for (int channel = 0; channel < 4; ++channel)
                OUT(channel)[i] = std::numeric_limits<float>::quiet_NaN();
            continue; // Failure is latched, never hidden by resetting state.
        }
        const double band = (unit->bandMemory + g * (input - unit->lowMemory)) / denominator;
        const double low = unit->lowMemory + g * band;
        unit->bandMemory = 2 * band - unit->bandMemory;
        unit->lowMemory = 2 * low - unit->lowMemory;
        OUT(0)[i] = static_cast<float>(low);
        OUT(1)[i] = static_cast<float>(band);
        OUT(2)[i] = static_cast<float>(input - damping * band - low);
        OUT(3)[i] = static_cast<float>(++unit->samples);
    }
}

static void BalagCircuitProbe_Ctor(BalagCircuitProbe* unit) {
    unit->bandMemory = unit->lowMemory = 0;
    unit->samples = 0;
    unit->failed = false;
    SETCALC(next);
    // Do not consume a hidden first sample during constructor initialization.
    for (int channel = 0; channel < 4; ++channel) OUT0(channel) = 0;
}

PluginLoad(BalagCircuits) {
    ft = inTable;
    DefineSimpleUnit(BalagCircuitProbe);
}
