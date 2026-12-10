// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Phase2 laboratory candidate. Remote build/test only; not a public instrument.
// Derivation, physical voltage states and limits: CIRCUIT_LADDER_NOTES.md.
#pragma once
#include <algorithm>
#include <array>
#include <cmath>

namespace balag {
struct LadderResult {
    std::array<double, 4> voltage{};
    double residual = 0;
    int iterations = 0, lineSearchEvaluations = 0;
    bool converged = false;
};

struct TransistorLadder {
    std::array<double, 4> initial{}, memory{}, last{};
    bool initialized = false;

    // All states and input are real differential volts. The scale is 2*VT,
    // not an attenuation-adjusted internal voltage. Input attenuation, digital
    // calibration and optional output compensation belong outside the kernel.
    LadderResult process(double inputVolts, double cutoffHz, double feedback,
                         double voltageScale, double sampleRate,
                         int limit = 48, double tolerance = 1e-10) {
        LadderResult result;
        if (!std::isfinite(inputVolts) || std::abs(inputVolts) > 10
            || !std::isfinite(sampleRate) || sampleRate < 8000 || sampleRate > 768000
            || !std::isfinite(cutoffHz) || cutoffHz < 20
            || cutoffHz > std::min(5000.0, .45 * sampleRate)
            || !std::isfinite(feedback) || feedback < 0 || feedback > 5
            || !std::isfinite(voltageScale) || voltageScale < .04 || voltageScale > .065
            || limit < 1 || limit > 48 || !std::isfinite(tolerance)
            || tolerance < 1e-14 || tolerance > 1e-8) return result;
        for (int i = 0; i < 4; ++i) {
            if (!std::isfinite(initial[i]) || std::abs(initial[i]) > .1
                || !std::isfinite(memory[i]) || !std::isfinite(last[i])) return result;
        }
        const double g = 3.14159265358979323846 * cutoffHz / sampleRate;
        const double excursion = g * voltageScale;
        if (!initialized) {
            // Sample zero IS the declared physical initial charge. Its slope
            // constructs the companion for the next sample. No fictitious
            // half-step or unreported state reset is applied at startup.
            auto nextMemory = initial;
            const double before = std::tanh((inputVolts-feedback*initial[3])/voltageScale);
            for (int i = 0; i < 4; ++i) {
                const double previous = i ? std::tanh(initial[i-1]/voltageScale) : before;
                nextMemory[i] += excursion*(previous-std::tanh(initial[i]/voltageScale));
                if (!std::isfinite(nextMemory[i])) return result;
            }
            memory = nextMemory;
            last = initial;
            initialized = true;
            result.voltage = initial;
            result.converged = true;
            return result;
        }
        struct Evaluation {
            std::array<double, 4> residual{}, tangent{};
            double feedbackTangent = 0, maximum = 0, merit = 0;
            bool finite = true;
        };
        const auto evaluate = [&](const std::array<double, 4>& x) {
            Evaluation value;
            value.feedbackTangent = std::tanh((inputVolts-feedback*x[3])/voltageScale);
            for (int i = 0; i < 4; ++i) value.tangent[i] = std::tanh(x[i]/voltageScale);
            for (int i = 0; i < 4; ++i) {
                const double previous = i ? value.tangent[i-1] : value.feedbackTangent;
                const double residual = x[i]-memory[i]-excursion*(previous-value.tangent[i]);
                value.residual[i] = residual;
                value.maximum = std::max(value.maximum, std::abs(residual));
                value.merit += residual*residual;
                value.finite = value.finite && std::isfinite(x[i]) && std::isfinite(residual);
            }
            value.finite = value.finite && std::isfinite(value.merit);
            return value;
        };
        auto x = last;
        auto current = evaluate(x);
        for (int iteration = 1; iteration <= limit; ++iteration) {
            result.iterations = iteration;
            result.residual = current.maximum;
            if (!current.finite) return result;
            if (current.maximum <= tolerance) {
                auto nextMemory = memory;
                for (int i = 0; i < 4; ++i) {
                    nextMemory[i] = 2*x[i]-memory[i];
                    if (!std::isfinite(nextMemory[i])) return result;
                }
                memory = nextMemory;
                last = x;
                result.voltage = x;
                result.converged = true;
                return result;
            }
            if (iteration == limit) break;
            // Solve the cyclic bidiagonal Jacobian exactly by eliminating
            // delta2..4 into delta1. Every diagonal and the final denominator
            // are positive for the declared nonnegative feedback range.
            std::array<double, 4> diagonal{}, offset{}, ratio{};
            for (int i = 0; i < 4; ++i)
                diagonal[i] = 1+g*(1-current.tangent[i]*current.tangent[i]);
            const double corner = g*feedback*(1-current.feedbackTangent*current.feedbackTangent);
            ratio[0] = 1;
            for (int i = 1; i < 4; ++i) {
                const double sub = g*(1-current.tangent[i-1]*current.tangent[i-1]);
                offset[i] = (-current.residual[i]+sub*offset[i-1])/diagonal[i];
                ratio[i] = sub*ratio[i-1]/diagonal[i];
            }
            const double first = (-current.residual[0]-corner*offset[3])/(diagonal[0]+corner*ratio[3]);
            std::array<double, 4> direction{};
            for (int i = 0; i < 4; ++i) direction[i] = offset[i]+ratio[i]*first;
            bool accepted = false;
            double length = 1;
            for (int halving = 0; halving <= 16; ++halving) {
                auto candidate = x;
                for (int i = 0; i < 4; ++i) candidate[i] += length*direction[i];
                auto trial = evaluate(candidate);
                ++result.lineSearchEvaluations;
                if (trial.finite && (trial.maximum <= tolerance
                    || trial.merit <= current.merit*(1-1e-4*length))) {
                    x = candidate;
                    current = trial;
                    accepted = true;
                    break;
                }
                length *= .5;
            }
            if (!accepted) return result;
        }
        // No state mutation on any solve failure. The native host must latch
        // refusal and the ordinary worker must reject the unencoded audio.
        return result;
    }
};
} // namespace balag
