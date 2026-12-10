// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Owned ideal circuit networks; equations/observation in CIRCUIT_VOICE_NOTES.md.
#pragma once
#include <algorithm>
#include <cmath>

namespace balag {
inline bool bounded(double x, double lo, double hi) {
    return std::isfinite(x) && x >= lo && x <= hi;
}
struct OscillatorResult {
    double capacitorMean = 0, comparatorMean = 0, capacitorStart = 0;
    int directionStart = 0, events = 0;
    bool valid = false;
};
struct RelaxationOscillator {
    double initialVoltage = 0, voltage = 0, previousSync = 0;
    int initialDirection = 1, direction = 1;
    bool initialized = false;
    OscillatorResult process(double up, double down, double capacitance,
                             double threshold, double sync, double rate,
                             int eventLimit = 16) {
        OscillatorResult result;
        if (!bounded(rate, 8000, 768000) || !bounded(capacitance, 1e-10, 1e-6)
            || !bounded(threshold, .1, 5) || !bounded(up, 1e-12, .1)
            || !bounded(down, 1e-12, .1) || !bounded(sync, -10, 10)
            || !bounded(initialVoltage, -threshold, threshold)
            || (initialDirection != 1 && initialDirection != -1)
            || eventLimit < 0 || eventLimit > 16) return result;
        const double period = 2*threshold*capacitance*(1/up+1/down);
        const double frequency = 1/period, duty = down/(up+down);
        if (!bounded(frequency, 20, std::min(8000., .4*rate))
            || !bounded(duty, .05, .95)) return result;
        double v = initialized ? voltage : initialVoltage;
        int d = initialized ? direction : initialDirection;
        if (previousSync <= 0 && sync > 0) { v = initialVoltage; d = initialDirection; }
        if (!bounded(v, -threshold, threshold) || (d != 1 && d != -1)) return result;
        result.capacitorStart = v;
        result.directionStart = d;
        double left = 1/rate, capArea = 0, comparatorArea = 0;
        while (left > 0) {
            const double slope = d == 1 ? up/capacitance : -down/capacitance;
            const double boundary = d*threshold;
            const double crossing = (boundary-v)/slope;
            if (!std::isfinite(crossing) || crossing < 0) return result;
            if (crossing <= left) {
                if (result.events >= eventLimit) return result;
                capArea += (v+boundary)*.5*crossing;
                comparatorArea += d*threshold*crossing;
                left -= crossing;
                v = boundary;
                d = -d;
                ++result.events;
            } else {
                const double end = v+slope*left;
                capArea += (v+end)*.5*left;
                comparatorArea += d*threshold*left;
                v = end;
                left = 0;
            }
        }
        result.capacitorMean = capArea*rate;
        result.comparatorMean = comparatorArea*rate;
        if (!std::isfinite(v) || !std::isfinite(result.capacitorMean)
            || !std::isfinite(result.comparatorMean)) return result;
        voltage = v; direction = d; previousSync = sync; initialized = true;
        result.valid = true;
        return result;
    }
};
struct VCAResult { double voltage = 0, current = 0; bool valid = false; };
inline VCAResult differentialVCA(double input, double control, double biasResistance,
                               double loadResistance, double temperature) {
    VCAResult result;
    if (!bounded(input, -10, 10) || !bounded(control, 0, 10)
        || !bounded(biasResistance, 1e3, 1e7) || !bounded(loadResistance, 1e2, 1e6)
        || !bounded(temperature, 250, 350)) return result;
    const double tail = control/biasResistance;
    if (tail > .001 || tail*loadResistance > 10) return result;
    const double thermal = 1.380649e-23*temperature/1.602176634e-19;
    result.current = tail*std::tanh(input/(2*thermal));
    result.voltage = loadResistance*result.current;
    result.valid = std::isfinite(result.voltage);
    return result;
}
struct RCResult {
    double voltage = 0;
    int phase = 0, events = 0;
    bool done = false, valid = false;
};
struct RCEnvelope {
    double initialVoltage = 0, voltage = 0;
    bool initialized = false, previousGate = false;
    int phase = 0; // 0 release; 1 attack; 2 decay/sustain
    RCResult process(double gate, double capacitance, double attackResistance,
                     double decayResistance, double releaseResistance,
                     double supply, double sustainFraction, double tripFraction,
                     double doneVoltage, double rate) {
        RCResult result;
        if (!bounded(gate, -10, 10) || !bounded(rate, 8000, 768000)
            || !bounded(capacitance, 1e-9, 1e-3)
            || !bounded(attackResistance, 100, 1e8) || !bounded(decayResistance, 100, 1e8)
            || !bounded(releaseResistance, 100, 1e8) || !bounded(supply, .1, 10)
            || !bounded(sustainFraction, 0, .95) || !bounded(tripFraction, .5, .99)
            || sustainFraction >= tripFraction || !bounded(doneVoltage, 1e-8, supply*.01)
            || !bounded(initialVoltage, 0, supply)) return result;
        for (double r : {attackResistance, decayResistance, releaseResistance})
            if (!bounded(r*capacitance, 1e-5, 60)) return result;
        double v = initialized ? voltage : initialVoltage;
        if (!bounded(v, 0, supply)) return result;
        const bool high = gate > 0;
        int mode = phase;
        const double trip = supply*tripFraction;
        if (!high) mode = 0;
        else if (!previousGate) mode = v < trip ? 1 : 2;
        // Moving the attack threshold below the retained capacitor is a
        // comparator transition, never a forced capacitor-voltage change.
        if (mode == 1 && v >= trip) mode = 2;
        result.voltage = v; result.phase = mode;
        result.done = !high && v <= doneVoltage;
        double left = 1/rate;
        if (mode == 1) {
            const double crossing = attackResistance*capacitance*std::log((supply-v)/(supply-trip));
            if (!std::isfinite(crossing) || crossing < 0) return result;
            if (crossing <= left) {
                v = trip; left -= crossing; mode = 2; result.events = 1;
            }
        }
        const double target = mode == 1 ? supply : mode == 2 ? supply*sustainFraction : 0;
        const double resistance = mode == 1 ? attackResistance : mode == 2 ? decayResistance : releaseResistance;
        v = target+(v-target)*std::exp(-left/(resistance*capacitance));
        if (!bounded(v, 0, supply)) return result;
        voltage = v; phase = mode; previousGate = high; initialized = true;
        result.valid = true;
        return result;
    }
};
} // namespace balag
