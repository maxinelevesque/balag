// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Circuit-derived ideal OTA SVF. Physical assumptions: CIRCUIT_MODEL_NOTES.md.
// This kernel has no SC dependency; native/reference acceptance is separate.
#pragma once
#include <algorithm>
#include <cmath>

namespace balag {
struct SVFResult {
    double low = 0, band = 0, high = 0, residual = 0;
    int iterations = 0;
    bool converged = false;
};

struct OTASVF {
    // Trapezoidal companion memories in volts, not raw capacitor voltages.
    double bandMemory = 0, lowMemory = 0;

    SVFResult process(double inputVolts, double cutoffHz, double damping,
                      double voltageScale, double sampleRate,
                      int limit = 48, double tolerance = 1e-10) {
        SVFResult result;
        if (!std::isfinite(inputVolts) || std::abs(inputVolts) > 10
            || !std::isfinite(sampleRate) || sampleRate < 8000 || sampleRate > 768000
            || !std::isfinite(cutoffHz) || cutoffHz < 20
            || cutoffHz > std::min(5000.0, .45 * sampleRate)
            || !std::isfinite(damping) || damping < .1 || damping > 1.95
            || !std::isfinite(voltageScale) || voltageScale < .01 || voltageScale > 10
            || !std::isfinite(bandMemory) || !std::isfinite(lowMemory)
            || limit < 1 || limit > 48 || !std::isfinite(tolerance)
            || tolerance < 1e-14 || tolerance > 1e-8) return result;

        const double g = 3.14159265358979323846 * cutoffHz / sampleRate;
        const double excursion = g * voltageScale;
        double lo = bandMemory - excursion, hi = bandMemory + excursion;
        double band = bandMemory;
        for (int iteration = 1; iteration <= limit; ++iteration) {
            const double inner = std::tanh(band / voltageScale);
            const double low = lowMemory + excursion * inner;
            const double high = inputVolts - damping * band - low;
            const double outer = std::tanh(high / voltageScale);
            const double residual = band - bandMemory - excursion * outer;
            result.iterations = iteration;
            result.residual = std::abs(residual);
            if (result.residual <= tolerance) {
                result.low = low;
                result.band = band;
                result.high = high;
                result.converged = true;
                bandMemory = 2 * band - bandMemory;
                lowMemory = 2 * low - lowMemory;
                return result;
            }
            // F'(B) >= 1 for positive damping. The root bracket follows from
            // |tanh| <= 1. Safeguarding constrains the SOLVE, not the state.
            if (residual > 0) hi = band;
            else lo = band;
            const double jacobian = 1 + g * (1 - outer * outer)
                * (damping + g * (1 - inner * inner));
            const double candidate = band - residual / jacobian;
            band = std::isfinite(candidate) && candidate > lo && candidate < hi
                ? candidate : lo / 2 + hi / 2;
        }
        // Failure leaves state intact. The host must latch/report refusal,
        // never replace this result with silence or reset-and-continue.
        return result;
    }
};
} // namespace balag
