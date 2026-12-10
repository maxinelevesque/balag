"""Persisted preregistration, snapshots, blind comparisons and honest pass/fail."""
import json
import random
import shutil
from pathlib import Path

from .errors import BalagError
from .project import digest, identifier


def _state(project, protocol_path):
    protocol = json.loads(Path(protocol_path).read_text())
    directory = project.root / ".balag-cache/milestone"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {
        "protocol_hash": digest(protocol), "iterations": [], "comparisons": [], "feedback": {}}
    if state["protocol_hash"] != digest(protocol):
        raise BalagError("Milestone protocol changed after starting; use a fresh project/run.")
    if project.config["bars"] != protocol["bars"] or project.config["tempo"] != protocol["tempo"]:
        raise BalagError("Milestone requires the preregistered bar count and tempo.")
    return directory, path, state, protocol


def record(project, label, protocol_path):
    from .analysis import analyze_render, score_targets
    from .render import render
    identifier(label, "iteration label")
    directory, path, state, protocol = _state(project, protocol_path)
    if any(i["label"] == label for i in state["iterations"]):
        raise BalagError("Iteration label already recorded; snapshots are immutable.")
    manifest = render(project, stems=True)
    analysis = analyze_render(manifest, project=project)
    metrics = analysis["mix"]
    targets = score_targets(metrics, protocol["numeric_targets"])
    snapshot = directory / label
    snapshot.mkdir()
    for source in [project.root / "balag.toml", project.root / "patterns.toml",
                   project.root / "arrangement.toml", *(project.root / "instruments").glob("*.toml")]:
        destination = snapshot / "source" / source.relative_to(project.root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    shutil.copyfile(manifest["mix"], snapshot / "mix.wav")
    (snapshot / "analysis.json").write_text(json.dumps(analysis, indent=2) + "\n")
    iteration = {"label": label, "project_hash": project.identity, "render_hash": manifest["render_hash"],
                 "metrics": metrics, "targets": targets, "mix": str(snapshot / "mix.wav")}
    state["iterations"].append(iteration)
    path.write_text(json.dumps(state, indent=2) + "\n")
    return iteration


def _clip(project, source, window, path):
    from .runtime import executable, run_audio
    start = project.frame_at_bar(window[0])
    end = project.frame_at_bar(window[1] + 1)
    run_audio([executable("ffmpeg"), "-v", "error", "-y", "-nostdin", "-threads", "1",
               "-i", str(source), "-af", f"atrim=start_sample={start}:end_sample={end},asetpts=PTS-STARTPTS",
               "-c:a", "pcm_f32le", str(path)])


def critique(project, label, protocol_path, listener=None):
    from .audiometry import report
    from .listeners import OpenAIAudio
    directory, path, state, protocol = _state(project, protocol_path)
    if not report(project.root / ".balag-cache/audiometry" / protocol["listener_model"])["eligible"]:
        raise BalagError("Listener has not passed this project's audiometry screen.")
    if label in state["feedback"]:
        return state["feedback"][label]
    iteration = next((i for i in state["iterations"] if i["label"] == label), None)
    if not iteration:
        raise BalagError("Record this iteration before asking for feedback.")
    clip = directory / label / "critique.wav"
    _clip(project, iteration["mix"], [13, 16], clip)
    question = ("Describe the audible groove, balance, low end and harshness of this techno clip. "
                "Suggest at most three concrete improvements, cite clip-relative times, and flag uncertainty.")
    result = (listener or OpenAIAudio(protocol["listener_model"])).listen([clip], question, normalize=True)
    state["feedback"][label] = result
    path.write_text(json.dumps(state, indent=2) + "\n")
    return result


def compare(project, previous, current, protocol_path, listener=None):
    from .audiometry import report
    from .listeners import OpenAIAudio
    from .analysis import score_targets
    directory, path, state, protocol = _state(project, protocol_path)
    if not report(project.root / ".balag-cache/audiometry" / protocol["listener_model"])["eligible"]:
        raise BalagError("Listener has not passed this project's audiometry screen.")
    labels = [i["label"] for i in state["iterations"]]
    if previous not in labels or current not in labels or labels.index(current) != labels.index(previous) + 1:
        raise BalagError("Compare adjacent recorded iterations, in chronological order.")
    old, new = (next(i for i in state["iterations"] if i["label"] == label)
                for label in (previous, current))
    comparison = next((c for c in state["comparisons"]
                       if c["previous"] == previous and c["current"] == current), None)
    if comparison is None:
        comparison = {"previous": previous, "current": current, "trials": []}
        state["comparisons"].append(comparison)
    listener = listener or OpenAIAudio(protocol["listener_model"])
    for index, window in enumerate(protocol["pairwise_windows"]):
        if any(t["window"] == window for t in comparison["trials"]):
            continue
        paths = [directory / previous / f"pair-{index}.wav", directory / current / f"pair-{index}.wav"]
        for iteration, clip in zip((old, new), paths):
            _clip(project, iteration["mix"], window, clip)
        swapped = bool(random.Random(protocol["seed"] + 100 * labels.index(current) + index).getrandbits(1))
        if swapped:
            paths.reverse()
        response = listener.listen(paths, protocol["pairwise_question"], normalize=True)
        winner = "A" if swapped else "B"
        comparison["trials"].append({"window": window, "current_label": winner,
                                     "current_wins": response["feedback"]["choice"] == winner,
                                     "response": response})
        path.write_text(json.dumps(state, indent=2) + "\n")
    old_score = score_targets(old["metrics"], protocol["numeric_targets"])
    new_score = score_targets(new["metrics"], protocol["numeric_targets"])
    comparison.update({"current_wins": sum(t["current_wins"] for t in comparison["trials"]),
                       "numeric_before": old_score, "numeric_after": new_score})
    comparison["numeric_improved"] = (new_score["mean_distance"] is not None and old_score["mean_distance"] is not None and
                                        new_score["mean_distance"] < old_score["mean_distance"])
    comparison["passed"] = (comparison["numeric_improved"] and comparison["current_wins"] >= 2
                             and new["metrics"].get("true_peak_dbtp", 1) <= -1)
    path.write_text(json.dumps(state, indent=2) + "\n")
    return comparison


def status(project, protocol_path):
    _, path, state, protocol = _state(project, protocol_path)
    iterations = state["iterations"]
    comparisons = state["comparisons"]
    complete = (len(iterations) == 4 and len(comparisons) == 3 and
                all(c.get("passed", False) for c in comparisons) and
                iterations[-1]["targets"].get("all_passed", False))
    return {"milestone_complete": complete, "state": str(path),
            "protocol_hash": state["protocol_hash"], "iterations": iterations,
            "comparisons": comparisons,
            "remaining": max(0, protocol["iterations_after_baseline"] - len(comparisons))}
