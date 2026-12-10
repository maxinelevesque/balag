// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Phase1 native candidate; not yet enabled in the public source/runtime.
#include "SC_PlugIn.h"
#include "OTASVF.hpp"
#include <limits>
#include <new>

static InterfaceTable* ft;
struct BalagOTASVF : public Unit {
    balag::OTASVF filter;
    bool failed;
};

static double inputAt(BalagOTASVF* unit, int input, int sample) {
    return INRATE(input) == calc_FullRate ? IN(input)[sample] : IN0(input);
}

static void next(BalagOTASVF* unit, int count) {
    for (int i = 0; i < count; ++i) {
        balag::SVFResult value;
        if (!unit->failed) {
            value = unit->filter.process(inputAt(unit, 0, i), inputAt(unit, 1, i),
                inputAt(unit, 2, i), inputAt(unit, 3, i), SAMPLERATE);
            if (!value.converged) {
                Print("BALAG_CIRCUIT_ERROR ota_svf_v1 solve failed iter=%d residual=%.17g\n",
                    value.iterations, value.residual);
                unit->failed = true;
            }
        }
        if (unit->failed) {
            for (int channel = 0; channel < 5; ++channel)
                OUT(channel)[i] = std::numeric_limits<float>::quiet_NaN();
        } else {
            OUT(0)[i] = static_cast<float>(value.low);
            OUT(1)[i] = static_cast<float>(value.band);
            OUT(2)[i] = static_cast<float>(value.high);
            OUT(3)[i] = static_cast<float>(value.residual);
            OUT(4)[i] = static_cast<float>(value.iterations);
        }
    }
}

static void BalagOTASVF_Ctor(BalagOTASVF* unit) {
    // SC allocates Unit storage without invoking member C++ constructors.
    new (&unit->filter) balag::OTASVF{};
    unit->failed = false;
    SETCALC(next);
    for (int channel = 0; channel < 5; ++channel) OUT0(channel) = 0;
}

PluginLoad(BalagOTACircuits) {
    ft = inTable;
    DefineSimpleUnit(BalagOTASVF);
}
