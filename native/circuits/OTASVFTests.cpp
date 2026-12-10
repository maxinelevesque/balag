// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Short native invariant checks; compile/run on the remote worker ONLY.
#include "OTASVF.hpp"
#include <cassert>
#include <cstdio>
#include <limits>

int main() {
    const double fs = 24000, cutoff = 500, damping = .5, scale = .5170399957287107;
    balag::OTASVF zero;
    auto value = zero.process(0, cutoff, damping, scale, fs);
    assert(value.converged && value.low == 0 && value.band == 0 && value.high == 0);
    assert(value.iterations == 1 && value.residual == 0);

    balag::OTASVF dc;
    dc.lowMemory = .2;
    value = dc.process(.2, cutoff, damping, scale, fs);
    assert(value.converged && value.band == 0 && value.low == .2);
    assert(dc.lowMemory == .2 && dc.bandMemory == 0);

    balag::OTASVF positive, negative;
    for (int i = 0; i < 32; ++i) {
        const auto a = positive.process(.75, cutoff, damping, scale, fs);
        const auto b = negative.process(-.75, cutoff, damping, scale, fs);
        assert(a.converged && b.converged && a.residual <= 1e-10 && b.residual <= 1e-10);
        assert(a.low == -b.low && a.band == -b.band && a.high == -b.high);
        assert(std::abs(.75 - damping * a.band - a.low - a.high) < 1e-15);
    }
    const auto oldBand = positive.bandMemory, oldLow = positive.lowMemory;
    value = positive.process(.3, 0, damping, scale, fs);
    assert(!value.converged && value.iterations == 0);
    assert(positive.bandMemory == oldBand && positive.lowMemory == oldLow);
    value = positive.process(std::numeric_limits<double>::quiet_NaN(), cutoff, damping, scale, fs);
    assert(!value.converged && positive.bandMemory == oldBand && positive.lowMemory == oldLow);
    balag::OTASVF insufficient;
    value = insufficient.process(.75, cutoff, damping, scale, fs, 1, 1e-14);
    assert(!value.converged && value.iterations == 1);
    assert(insufficient.bandMemory == 0 && insufficient.lowMemory == 0);
    int processed = 0;
    double maximum = 0;
    for (double rate : {8000.0, 24000.0, 96000.0}) {
        for (double width : {.01, scale, 10.0}) {
            balag::OTASVF hot;
            for (int i = 0; i < 256; ++i) {
                const double frequency = i % 2 ? 20 : std::min(5000.0, .45 * rate);
                const double k = i % 3 ? .1 : 1.95;
                const auto sample = hot.process(i % 4 < 2 ? 10 : -10, frequency, k, width, rate);
                assert(sample.converged && sample.residual <= 1e-10 && sample.iterations <= 48);
                assert(std::isfinite(sample.low) && std::isfinite(sample.band) && std::isfinite(sample.high));
                maximum = std::max(maximum, std::abs(sample.low));
                ++processed;
            }
        }
    }
    std::printf("native invariant groups=7 hot_variable_control_samples=%d max_abs_low_v=%.17g\n",
        processed, maximum);
    return 0;
}
