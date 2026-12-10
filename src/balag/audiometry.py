"""Coarse known-answer hearing screen, generated without any external service."""
import json
import math
import random
import struct
import wave
from pathlib import Path

from .errors import BalagError
from .listeners import MODEL, OpenAIAudio
from .runtime import require_memory

QUESTIONS = {"pitch": "Which clip has the higher pitched tone? Choose A or B.",
             "missing_kick": "Which clip contains a regular low bass-drum pulse beneath the ticks? Choose A or B.",
             "clipping": "Which clip has a more distorted, buzzy tone? Choose A or B."}


def _write(path, samples, rate):
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        f.writeframes(b"".join(struct.pack("<h", round(max(-1, min(1, x)) * 32767)) for x in samples))


def prepare(directory, seed=20261113, trials_per_type=4):
    require_memory()
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    manifest_path = directory / "probes.json"
    if manifest_path.exists():
        existing = json.loads(manifest_path.read_text())
        if existing["seed"] != seed or existing.get("trials_per_type", 4) != trials_per_type:
            raise BalagError("Probe generation parameters changed; use a separate screen directory.")
        return existing
    if trials_per_type not in (4, 8):
        raise BalagError("Use the original 4-trial screen or preregistered 8-trial holdout.")
    rng, rate, duration = random.Random(seed), 24000, 2.0
    probes = []
    for kind in QUESTIONS:
        balanced = [False, True] * (trials_per_type // 2)
        if trials_per_type == 8:
            rng.shuffle(balanced)
        for trial in range(trials_per_type):
            frequency = [180, 240, 330, 410, 260, 370, 490, 610][trial]
            a, b = [], []
            noise = random.Random(seed + trial)
            for i in range(int(rate * duration)):
                t = i / rate
                fade = min(1, t / 0.01, (duration - t) / 0.01)
                if kind == "pitch":
                    low = 0.2 * math.sin(2 * math.pi * frequency * t)
                    high = 0.2 * math.sin(2 * math.pi * frequency * 1.5 * t)
                elif kind == "clipping":
                    low = 0.2 * math.sin(2 * math.pi * frequency * t)
                    high = 0.15 * max(-1, min(1, 6 * math.sin(2 * math.pi * frequency * t)))
                else:
                    tick_time = t % (60 / 132 / 2)
                    tick = 0.03 * (noise.random() * 2 - 1) * math.exp(-tick_time / 0.008)
                    kick_time = t % (60 / 132)
                    kick = 0.5 * math.sin(2 * math.pi * 55 * kick_time) * math.exp(-kick_time / 0.055)
                    low, high = tick, tick + kick
                a.append(low * fade)
                b.append(high * fade)
            swapped = balanced[trial] if trials_per_type == 8 else bool(rng.getrandbits(1))
            if swapped:
                a, b = b, a
            identifier = f"{kind}-{trial+1}"
            paths = [directory / f"{identifier}-{label}.wav" for label in "AB"]
            for path, samples in zip(paths, (a, b)):
                _write(path, samples, rate)
            probes.append({"id": identifier, "kind": kind, "clips": [str(p) for p in paths],
                           "question": QUESTIONS[kind], "answer": "A" if swapped else "B"})
    manifest = {"schema_version": 1, "seed": seed, "trials_per_type": trials_per_type, "probes": probes,
                "scope": "Coarse pitch, bass-pulse presence and strong distortion only; not fine mix audiometry."}
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def report(directory):
    path = Path(directory) / "results.json"
    if not path.exists():
        return {"status": "not_run", "eligible": False, "model": MODEL}
    results = json.loads(path.read_text())
    count = results.get("trials_per_type", 4)
    scores = {}
    for kind in QUESTIONS:
        trials = [t for t in results["trials"] if t["kind"] == kind]
        correct = sum(t["correct"] for t in trials)
        scores[kind] = {"correct": correct, "total": len(trials),
                        "accuracy": correct / len(trials) if trials else None,
                        "passed": len(trials) == count and correct >= math.ceil(count * 0.75)}
    return {"status": "complete" if len(results["trials"]) == count * 3 else "partial",
            "eligible": all(x["passed"] for x in scores.values()), "model": results["model"],
            "scores": scores, "presentation": results.get("presentation", "separate"),
            "scope": f"Coarse screening only; {count} trials/type, no general reliability claim."}


def run(directory, listener=None, model=MODEL, presentation="separate", seed=20261113, trials_per_type=4):
    directory = Path(directory)
    manifest = prepare(directory, seed, trials_per_type)
    listener = listener or OpenAIAudio(model, presentation)
    path = directory / "results.json"
    results = json.loads(path.read_text()) if path.exists() else {"model": model, "trials": [], "presentation": presentation, "trials_per_type": trials_per_type}
    if (results["model"] != model or results.get("presentation", "separate") != presentation
            or results.get("trials_per_type", 4) != trials_per_type):
        raise BalagError("Audiometry results belong to a different model; use a separate directory.")
    for probe in manifest["probes"]:
        if any(t["id"] == probe["id"] for t in results["trials"]):
            continue
        # No answer, category ID, condition, or ground truth crosses the API boundary.
        response = listener.listen([Path(p) for p in probe["clips"]], probe["question"])
        correct = response["feedback"]["choice"] == probe["answer"]
        results["trials"].append({"id": probe["id"], "kind": probe["kind"], "correct": correct,
                                  "answer": probe["answer"], "response": response})
        path.write_text(json.dumps(results, indent=2) + "\n")
    return report(directory)
