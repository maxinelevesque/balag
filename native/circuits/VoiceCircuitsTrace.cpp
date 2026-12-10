// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (c) 2026 balag contributors. No warranty; see COPYING.
// Retained little-endian float32 control rows, no internally generated fixtures.
#include "VoiceCircuits.hpp"
#include <cstdio>
#include <cstdlib>
#include <cstring>
int main(int argc, char** argv) {
    if (argc != 9) return 2;
    const bool osc = std::strcmp(argv[1], "oscillator") == 0;
    const bool rc = std::strcmp(argv[1], "envelope") == 0;
    const bool vca = std::strcmp(argv[1], "vca") == 0;
    if (!osc && !rc && !vca) return 2;
    const double rate = std::strtod(argv[2], nullptr);
    const long frames = std::strtol(argv[3], nullptr, 10);
    if (!balag::bounded(rate, 8000, 768000) || frames < 1 || frames > 768000) return 2;
    balag::RelaxationOscillator oscillator;
    balag::RCEnvelope envelope;
    oscillator.initialVoltage = envelope.initialVoltage = std::strtod(argv[4], nullptr);
    const double initialDirection = std::strtod(argv[5], nullptr);
    oscillator.initialDirection = initialDirection == 1 ? 1 : initialDirection == -1 ? -1 : 0;
    const int inputs = rc ? 9 : 5, outputs = osc ? 5 : rc ? 4 : 2;
    // argv[6] is an explicit versioned binary row protocol, not an ignored flag.
    if (std::strcmp(argv[6], "voice-f32-v1") != 0) return 2;
    FILE* incoming = std::fopen(argv[7], "rb"); if (!incoming) return 3;
    FILE* outgoing = std::fopen(argv[8], "wb"); if (!outgoing) { std::fclose(incoming); return 3; }
    int status = 0;
    for (long i = 0; i < frames; ++i) {
        float c[9]{}, row[5]{};
        if (std::fread(c, sizeof(float), inputs, incoming) != static_cast<size_t>(inputs)) { status = 4; break; }
        if (osc) {
            const auto r = oscillator.process(c[0], c[1], c[2], c[3], c[4], rate);
            if (!r.valid) { status = 5; break; }
            row[0] = r.capacitorMean; row[1] = r.comparatorMean; row[2] = r.capacitorStart;
            row[3] = r.directionStart; row[4] = r.events;
        } else if (rc) {
            const auto r = envelope.process(c[0], c[1], c[2], c[3], c[4], c[5], c[6], c[7], c[8], rate);
            if (!r.valid) { status = 5; break; }
            row[0] = r.voltage; row[1] = r.phase; row[2] = r.done; row[3] = r.events;
        } else {
            const auto r = balag::differentialVCA(c[0], c[1], c[2], c[3], c[4]);
            if (!r.valid) { status = 5; break; }
            row[0] = r.voltage; row[1] = r.current;
        }
        if (std::fwrite(row, sizeof(float), outputs, outgoing) != static_cast<size_t>(outputs)) { status = 4; break; }
    }
    if (!status && std::fgetc(incoming) != EOF) status = 4;
    std::fclose(incoming);
    if (std::fclose(outgoing)) status = 4;
    return status;
}
