// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
#include "SC_PlugIn.h"
#include "VoiceCircuits.hpp"
#include <limits>
#include <new>
static InterfaceTable* ft;
struct BalagRelaxationOscillator : public Unit { balag::RelaxationOscillator circuit; bool failed; };
struct BalagDifferentialVCA : public Unit { bool failed; };
struct BalagRCEnvelope : public Unit { balag::RCEnvelope circuit; bool failed; };
template <class U> static double at(U* unit, int input, int sample) {
    return INRATE(input) == calc_FullRate ? IN(input)[sample] : IN0(input);
}
template <class U> static void nan(U* unit, int channels, int sample) {
    for (int j = 0; j < channels; ++j) OUT(j)[sample] = std::numeric_limits<float>::quiet_NaN();
}
static void oscillatorNext(BalagRelaxationOscillator* unit, int count) {
    for (int i = 0; i < count; ++i) {
        if (!unit->failed) {
            const auto r = unit->circuit.process(at(unit, 0, i), at(unit, 1, i), at(unit, 2, i),
                at(unit, 3, i), at(unit, 4, i), SAMPLERATE);
            if (!r.valid) { unit->failed = true; Print("BALAG_CIRCUIT_ERROR relaxation_oscillator_v1 invalid/event failure\n"); }
            else {
                OUT(0)[i] = r.capacitorMean; OUT(1)[i] = r.comparatorMean;
                OUT(2)[i] = r.capacitorStart; OUT(3)[i] = r.directionStart; OUT(4)[i] = r.events;
            }
        }
        if (unit->failed) nan(unit, 5, i);
    }
}
static void vcaNext(BalagDifferentialVCA* unit, int count) {
    for (int i = 0; i < count; ++i) {
        if (!unit->failed) {
            const auto r = balag::differentialVCA(at(unit, 0, i), at(unit, 1, i), at(unit, 2, i),
                at(unit, 3, i), at(unit, 4, i));
            if (!r.valid) { unit->failed = true; Print("BALAG_CIRCUIT_ERROR differential_vca_v1 invalid controls\n"); }
            else { OUT(0)[i] = r.voltage; OUT(1)[i] = r.current; }
        }
        if (unit->failed) nan(unit, 2, i);
    }
}
static void rcNext(BalagRCEnvelope* unit, int count) {
    for (int i = 0; i < count; ++i) {
        if (!unit->failed) {
            const auto r = unit->circuit.process(at(unit, 0, i), at(unit, 1, i), at(unit, 2, i),
                at(unit, 3, i), at(unit, 4, i), at(unit, 5, i), at(unit, 6, i), at(unit, 7, i),
                at(unit, 8, i), SAMPLERATE);
            if (!r.valid) { unit->failed = true; Print("BALAG_CIRCUIT_ERROR rc_envelope_v1 invalid controls\n"); }
            else { OUT(0)[i] = r.voltage; OUT(1)[i] = r.phase; OUT(2)[i] = r.done; OUT(3)[i] = r.events; }
        }
        if (unit->failed) nan(unit, 4, i);
    }
}
static void BalagRelaxationOscillator_Ctor(BalagRelaxationOscillator* unit) {
    new (&unit->circuit) balag::RelaxationOscillator{};
    unit->circuit.initialVoltage = IN0(5);
    const double direction = IN0(6);
    unit->circuit.initialDirection = direction == 1 ? 1 : direction == -1 ? -1 : 0;
    unit->failed = false; SETCALC(oscillatorNext);
    for (int j = 0; j < 5; ++j) OUT0(j) = 0;
}
static void BalagDifferentialVCA_Ctor(BalagDifferentialVCA* unit) {
    unit->failed = false; SETCALC(vcaNext); OUT0(0) = 0; OUT0(1) = 0;
}
static void BalagRCEnvelope_Ctor(BalagRCEnvelope* unit) {
    new (&unit->circuit) balag::RCEnvelope{};
    unit->circuit.initialVoltage = IN0(9);
    unit->failed = false; SETCALC(rcNext);
    for (int j = 0; j < 4; ++j) OUT0(j) = 0;
}
PluginLoad(BalagVoiceCircuits) {
    ft = inTable;
    DefineSimpleUnit(BalagRelaxationOscillator);
    DefineSimpleUnit(BalagDifferentialVCA);
    DefineSimpleUnit(BalagRCEnvelope);
}
