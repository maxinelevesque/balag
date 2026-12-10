// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Laboratory invariants. Compile/run on the serial remote worker only.
#include "TransistorLadder.hpp"
#include <cassert>
#include <cstdio>
#include <limits>

int main() {
    const double rate = 24000, cutoff = 500, scale = .05170399957287107;
    balag::TransistorLadder zero;
    for (int i = 0; i < 32; ++i) {
        auto value = zero.process(0, cutoff, 3, scale, rate);
        assert(value.converged && value.residual == 0);
        for (double voltage : value.voltage) assert(voltage == 0);
    }
    balag::TransistorLadder charged;
    charged.initial = {.001, .001, .001, .001};
    for (int i = 0; i < 32; ++i) {
        auto value = charged.process(.001, cutoff, 0, scale, rate);
        assert(value.converged && value.residual == 0 && value.voltage == charged.initial);
    }
    balag::TransistorLadder positive, negative;
    int maxIterations = 0, maxSearchEvaluations = 0;
    for (int i = 0; i < 64; ++i) {
        auto a = positive.process(.075, cutoff, 3, scale, rate);
        auto b = negative.process(-.075, cutoff, 3, scale, rate);
        assert(a.converged && b.converged && a.residual <= 1e-10 && b.residual <= 1e-10);
        for (int channel = 0; channel < 4; ++channel) assert(a.voltage[channel] == -b.voltage[channel]);
        maxIterations = std::max(maxIterations, a.iterations);
        maxSearchEvaluations = std::max(maxSearchEvaluations, a.lineSearchEvaluations);
    }
    const auto previousMemory = positive.memory, previousLast = positive.last;
    for (double input : {10.01, std::numeric_limits<double>::quiet_NaN()}) {
        auto value = positive.process(input, cutoff, 3, scale, rate);
        assert(!value.converged && value.iterations == 0);
        assert(positive.memory == previousMemory && positive.last == previousLast && positive.initialized);
    }
    balag::TransistorLadder exhausted;
    assert(exhausted.process(0, cutoff, 3, scale, rate).converged);
    auto failure = exhausted.process(.75, cutoff, 3, scale, rate, 1, 1e-14);
    assert(!failure.converged && failure.iterations == 1);
    const std::array<double, 4> empty{};
    assert(exhausted.memory == empty && exhausted.last == empty);
    balag::TransistorLadder initial;
    initial.initial = {0, 0, 0, 1e-5};
    auto start = initial.process(0, cutoff, 4.5, scale, rate);
    assert(start.converged && start.iterations == 0 && start.voltage == initial.initial);
    assert(initial.memory != initial.initial);
    balag::TransistorLadder invalidInitial;
    invalidInitial.initial[3] = .10001;
    assert(!invalidInitial.process(0, cutoff, 4.5, scale, rate).converged && !invalidInitial.initialized);
    int samples = 0;
    double peak = 0, residual = 0;
    for (double fs : {8000., 24000., 96000.}) {
        for (double width : {.04, scale, .065}) {
            balag::TransistorLadder hot;
            for (int i = 0; i < 256; ++i) {
                const double fc = i % 2 ? 20 : std::min(5000., .45*fs);
                auto value = hot.process(i % 4 < 2 ? 10 : -10, fc, i % 3 ? 0 : 5, width, fs);
                assert(value.converged && value.residual <= 1e-10 && value.iterations <= 48);
                assert(value.lineSearchEvaluations <= 47*17);
                for (double voltage : value.voltage) {
                    assert(std::isfinite(voltage));
                    peak = std::max(peak, std::abs(voltage));
                }
                residual = std::max(residual, value.residual);
                maxIterations = std::max(maxIterations, value.iterations);
                maxSearchEvaluations = std::max(maxSearchEvaluations, value.lineSearchEvaluations);
                ++samples;
            }
        }
    }
    std::printf("ladder_invariant_groups=8 variable_control_samples=%d max_abs_state_v=%.17g residual_v=%.17g iterations=%d line_search_evaluations=%d\n",
        samples, peak, residual, maxIterations, maxSearchEvaluations);
}
