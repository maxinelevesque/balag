# Circuit voice register study

Explicit opt-in source19 capacitor/Schmitt oscillator → transistor ladder →
differential-pair VCA, biased by a switched-RC envelope. Eight literal notes.
Use `balag --project examples/circuit-voice lint --json` and
`balag circuit inspect examples/circuit-voice/instruments/lead.toml --source-version 19 --json`.
Rendering needs an explicit verified native-v2 bundle containing the three voice
models and ladder. No native compilation or stock-filter fallback occurs.
Envelope voltage biases the VCA directly; its done signal frees the note.
Raw component values, volts/full-scale calibration, output gain and4xquality
are all written in the patch. Physical realism for a particular hardware synth,
zero alias, qualified hearing and musical preference are not asserted.
