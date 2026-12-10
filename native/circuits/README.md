# Native circuit laboratory

This subtree's new owned C++ code is GPL-3.0-or-later, using the SuperCollider
server plugin API. See `COPYING`. This scoped license does not assign a new
license to the rest of the repository. No third-party filter implementation is
copied here; the linear probe follows the published circuit equations documented
in `docs/CIRCUIT_MODEL_NOTES.md`. Official API headers are installed on the worker,
with their own notices and hashes retained in the build receipt.

`CircuitProbe.cpp` is a Phase0 linear-limit build/load/sample-loop experiment,
not shipped circuit synthesis. It produces low/band/high outputs in volts plus a
sample counter. Frequency/damping are fixed scalar controls for this spike;
they are not the future production audio-rate modulation contract. Invalid
controls/voltage latch NaN outputs and a diagnostic; the controller must refuse
them even if scsynth exits zero. Long builds/renders run remotely only.

Raw four-channel probe WAVs contain the sample counter as channel4, with values
far outside audio full scale. They are diagnostic data, **not listening files**.
Never publish/play these as a musical audition. Phase1must produce separately
calibrated listening copies without diagnostic channels.
