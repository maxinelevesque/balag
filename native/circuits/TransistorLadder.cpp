// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Phase2 laboratory host. Not registered or enabled as a public processor.
#include "SC_PlugIn.h"
#include "TransistorLadder.hpp"
#include <limits>
#include <new>

static InterfaceTable* ft;
struct BalagTransistorLadder : public Unit {
    balag::TransistorLadder filter;
    bool failed;
};

static double inputAt(BalagTransistorLadder* unit, int input, int sample) {
    return INRATE(input) == calc_FullRate ? IN(input)[sample] : IN0(input);
}

static void next(BalagTransistorLadder* unit, int count) {
    for (int i = 0; i < count; ++i) {
        balag::LadderResult value;
        if (!unit->failed) {
            value = unit->filter.process(inputAt(unit, 0, i), inputAt(unit, 1, i),
                inputAt(unit, 2, i), inputAt(unit, 3, i), SAMPLERATE);
            if (!value.converged) {
                Print("BALAG_CIRCUIT_ERROR transistor_ladder_v1 solve failed iter=%d residual=%.17g search=%d\n",
                    value.iterations, value.residual, value.lineSearchEvaluations);
                unit->failed = true;
            }
        }
        if (unit->failed) {
            for (int channel = 0; channel < 7; ++channel)
                OUT(channel)[i] = std::numeric_limits<float>::quiet_NaN();
        } else {
            for (int channel = 0; channel < 4; ++channel)
                OUT(channel)[i] = static_cast<float>(value.voltage[channel]);
            OUT(4)[i] = static_cast<float>(value.residual);
            OUT(5)[i] = static_cast<float>(value.iterations);
            OUT(6)[i] = static_cast<float>(value.lineSearchEvaluations);
        }
    }
}

static void BalagTransistorLadder_Ctor(BalagTransistorLadder* unit) {
    new (&unit->filter) balag::TransistorLadder{};
    // Initial charges are immutable scalar inputs. Later input changes do not
    // reset the electrical state; a new UGen instance creates a new circuit.
    for (int channel = 0; channel < 4; ++channel)
        unit->filter.initial[channel] = IN0(4+channel);
    unit->failed = false;
    SETCALC(next);
    for (int channel = 0; channel < 7; ++channel) OUT0(channel) = 0;
}

PluginLoad(BalagLadderCircuits) {
    ft = inTable;
    DefineSimpleUnit(BalagTransistorLadder);
}
