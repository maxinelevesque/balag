// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Worker-only finite trace emitter. Same owned kernel, independent RK4 oracle.
#include "OTASVF.hpp"
#include <cstdio>
#include <cstdlib>

int main(int argc, char** argv) {
    if (argc != 8) return 2;
    double values[7];
    for (int i = 0; i < 7; ++i) {
        char* end;
        values[i] = std::strtod(argv[i + 1], &end);
        if (*end || end == argv[i + 1] || !std::isfinite(values[i])) return 2;
    }
    const double fs = values[0], cutoff = values[1], damping = values[2], scale = values[3];
    const double amplitude = values[4], tone = values[5];
    if (fs < 8000 || fs > 768000 || amplitude < 0 || amplitude > 10
        || tone < 1 || tone > fs * .45 || values[6] != std::floor(values[6])
        || values[6] < 2 || values[6] > 48000) return 2;
    balag::OTASVF filter;
    for (int i = 0; i < static_cast<int>(values[6]); ++i) {
        // Quantize to the same explicit input float32 used by the NRT buffer.
        const double input = static_cast<float>(amplitude
            * std::sin(2 * 3.14159265358979323846 * tone * i / fs));
        const auto result = filter.process(input, cutoff, damping, scale, fs);
        if (!result.converged) return 3;
        const double row[] = {input, result.low, result.band, result.high,
            result.residual, static_cast<double>(result.iterations)};
        if (std::fwrite(row, sizeof(double), 6, stdout) != 6) return 4;
    }
    return std::fflush(stdout) ? 4 : 0;
}
