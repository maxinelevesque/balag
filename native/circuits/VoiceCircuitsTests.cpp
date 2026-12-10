// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Remote-only native invariants; independent analytic vectors live in Python.
#include "VoiceCircuits.hpp"
#include <cassert>
#include <cstdio>
#include <limits>
int main() {
    constexpr double c = 1e-8, h = 1, rate = 24000, current = 4*h*c*440;
    balag::RelaxationOscillator osc;
    auto first = osc.process(current, current, c, h, 0, rate);
    assert(first.valid && first.capacitorStart == 0 && first.directionStart == 1);
    assert(std::abs(first.capacitorMean-current/c/rate/2) < 1e-14);
    assert(first.comparatorMean == h && first.events == 0);
    balag::RelaxationOscillator negative; negative.initialDirection = -1;
    auto reflected = negative.process(current, current, c, h, 0, rate);
    assert(reflected.valid && reflected.capacitorMean == -first.capacitorMean);
    for (int i = 0; i < 100; ++i) assert(osc.process(current, current, c, h, 0, rate).valid);
    const double before = osc.voltage;
    auto sync = osc.process(current, current, c, h, 1, rate);
    assert(sync.valid && sync.capacitorStart == 0 && before != 0);
    auto high = osc.process(current, current, c, h, 1, rate);
    assert(high.valid && high.capacitorStart != 0);
    auto old = osc;
    assert(!osc.process(-current, current, c, h, 0, rate).valid);
    assert(osc.voltage == old.voltage && osc.direction == old.direction && osc.previousSync == old.previousSync);
    balag::RelaxationOscillator limited; limited.initialVoltage = h;
    assert(!limited.process(current, current, c, h, 0, rate, 0).valid);
    assert(!limited.initialized && limited.voltage == 0);
    auto boundary = limited.process(current, current, c, h, 0, rate);
    assert(boundary.valid && boundary.events == 1 && limited.direction == -1);
    int total = 0, events = 0;
    double maximum = 0;
    for (double fs : {8000., 24000., 96000.}) {
        for (double f : {20.1, std::min(7999., .399*fs)}) {
            for (double duty : {.051, .5, .949}) {
                balag::RelaxationOscillator hot;
                for (int i = 0; i < 256; ++i) {
                    const double d = i%2 ? duty : .5;
                    const auto value = hot.process(2*h*c*f/d, 2*h*c*f/(1-d), c, h, i%37 == 0, fs);
                    assert(value.valid && std::abs(value.capacitorMean) <= h+1e-12);
                    assert(std::abs(value.comparatorMean) <= h+1e-12 && value.events <= 16);
                    maximum = std::max(maximum, std::abs(value.capacitorMean));
                    events = std::max(events, value.events); ++total;
                }
            }
        }
    }
    auto vca = balag::differentialVCA(.03, 2, 100000, 10000, 300);
    auto inverse = balag::differentialVCA(-.03, 2, 100000, 10000, 300);
    assert(vca.valid && inverse.valid && vca.voltage == -inverse.voltage);
    assert(vca.voltage == vca.current*10000);
    auto off = balag::differentialVCA(10, 0, 100000, 10000, 300);
    assert(off.valid && off.voltage == 0 && off.current == 0);
    assert(!balag::differentialVCA(0, 10, 1000, 10000, 300).valid);
    assert(!balag::differentialVCA(std::numeric_limits<double>::quiet_NaN(), 1, 100000, 10000, 300).valid);
    balag::RCEnvelope rc;
    auto envelope = [&](double gate) { return rc.process(gate, 1e-6, 10000, 40000, 30000, 5, .4, .9, 1e-5, rate); };
    auto start = envelope(1);
    assert(start.valid && start.voltage == 0 && start.phase == 1 && !start.done);
    const double expected = 5*(1-std::exp(-1/rate/.01));
    assert(std::abs(rc.voltage-expected) < 1e-14);
    int switches = 0;
    for (int i = 0; i < 1000; ++i) { auto r = envelope(1); assert(r.valid); switches += r.events; }
    assert(switches == 1 && rc.phase == 2 && rc.voltage > 2);
    const double charged = rc.voltage;
    auto release = envelope(0); assert(release.valid && release.voltage == charged && release.phase == 0);
    const double retained = rc.voltage;
    auto retrigger = envelope(1); assert(retrigger.valid && retrigger.voltage == retained && retrigger.phase == 1);
    auto previous = rc;
    assert(!rc.process(1, 1e-6, -1, 40000, 30000, 5, .4, .9, 1e-5, rate).valid);
    assert(rc.voltage == previous.voltage && rc.phase == previous.phase && rc.previousGate == previous.previousGate);
    auto lowered = rc.process(1, 1e-6, 10000, 40000, 30000, 5, .4, .5, 1e-5, rate);
    assert(lowered.valid && lowered.voltage == previous.voltage && lowered.phase == 2);
    bool done = false;
    for (int i = 0; i < 12000; ++i) { auto r = envelope(0); assert(r.valid); done = done || r.done; }
    assert(done && rc.voltage > 0 && rc.voltage < 1e-5);
    std::printf("voice_invariant_groups=12 variable_control_samples=%d max_events=%d max_capacitor_mean_v=%.17g\n", total, events, maximum);
}
