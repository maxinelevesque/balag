// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Worker-only trace over explicit binary32 input/control rows. No synthesis of
// hidden test input here: the retained fixture supplies every parameter sample.
#include "TransistorLadder.hpp"
#include <cstdint>
#include <cstdio>
#include <cstdlib>

int main(int argc, char** argv) {
    if (argc != 9) return 2;
    const double rate = std::strtod(argv[1], nullptr);
    const long frames = std::strtol(argv[2], nullptr, 10);
    if (frames < 1 || frames > 384000 || !std::isfinite(rate)) return 2;
    balag::TransistorLadder filter;
    for (int i = 0; i < 4; ++i) filter.initial[i] = std::strtod(argv[3+i], nullptr);
    FILE* input = std::fopen(argv[7], "rb");
    if (!input) return 3;
    FILE* output = std::fopen(argv[8], "wb");
    if (!output) { std::fclose(input); return 3; }
    int status = 0;
    for (long i = 0; i < frames; ++i) {
        float controls[4];
        if (std::fread(controls, sizeof(float), 4, input) != 4) { status = 4; break; }
        const auto result = filter.process(controls[0], controls[1], controls[2], controls[3], rate);
        if (!result.converged) { status = 5; break; }
        float row[7];
        for (int channel = 0; channel < 4; ++channel) row[channel] = static_cast<float>(result.voltage[channel]);
        row[4] = static_cast<float>(result.residual);
        row[5] = static_cast<float>(result.iterations);
        row[6] = static_cast<float>(result.lineSearchEvaluations);
        if (std::fwrite(row, sizeof(float), 7, output) != 7) { status = 4; break; }
    }
    if (!status && std::fgetc(input) != EOF) status = 4;
    std::fclose(input);
    if (std::fclose(output)) status = 4;
    return status;
}
