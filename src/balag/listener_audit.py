"""Offline inspection of the frozen realtime-pcm16-v1 client/server receipts.

Only stdlib is used. Consistent receipts do not establish server waveform decode,
hearing, task accuracy, or eligibility. No saved feedback is repaired or rescored.
"""
import base64
import hashlib
import io
import json
import math
import random
import wave
from pathlib import Path

MAX_JSON_BYTES = 8 * 1024 * 1024
RATE = 24000
CHUNK_BYTES = 24000
MAX_FRAMES = RATE * 16
MAX_WAV_BYTES = MAX_FRAMES * 2 + 65536
TRANSPORT = "realtime-pcm16-v1"


class AuditInputError(ValueError):
    """A fixed, portable error message suitable for CLI JSON output."""

    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _digest(value):
    # Exactly balag.project.digest, without importing the project or listeners.
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _same_json(actual, expected):
    # Python equality alone conflates true/1 and false/0 in manifests/settings.
    return _digest(actual) == _digest(expected)


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def _constant(_value):
    raise ValueError("nonfinite JSON constant")


def _json_shape(value, depth=0):
    if depth > 64:
        raise ValueError("JSON nesting limit")
    if isinstance(value, dict):
        if any(not isinstance(k, str) for k in value):
            raise ValueError("JSON keys must be strings")
        for item in value.values():
            _json_shape(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _json_shape(item, depth + 1)
    elif type(value) not in (str, int, float, bool, type(None)):
        raise ValueError("not JSON")
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("nonfinite number")


def _bounded_json(value):
    try:
        _json_shape(value)
        if len(json.dumps(value, allow_nan=False).encode()) > MAX_JSON_BYTES:
            raise ValueError("JSON size limit")
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise AuditInputError("invalid_json", "Use finite JSON within 8 MiB and 64 nesting levels.") from None


def load_audit_json(path):
    """Read at most 8 MiB of strict UTF-8 JSON; errors never echo paths or data."""
    try:
        with Path(path).open("rb") as source:
            raw = source.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            raise ValueError("JSON size limit")
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
        _bounded_json(value)
        return value
    except OSError:
        raise AuditInputError("unreadable_json", "Supply readable results, protocol, and prepared.json files.") from None
    except (ValueError, UnicodeError, RecursionError):
        raise AuditInputError("invalid_json", "Use UTF-8 JSON without duplicate keys or nonfinite numbers; limit 8 MiB, depth 64.") from None


def _object(value):
    if not isinstance(value, dict):
        raise TypeError("expected object")
    return value


def _list(value, limit=1000):
    if not isinstance(value, list) or len(value) > limit:
        raise TypeError("expected bounded array")
    return value


def _identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 256


def _check(checks, name, passed):
    checks[name] = bool(passed)


def inspect_final_answer(response):
    """Inspect phases and strict finite JSON object syntax, never task accuracy.

    Returns counts, hashes and booleans only, keeping commentary separate. Selects
    one explicit completed assistant final_answer, or one completed unphased
    assistant message if *all* output is unphased. No formatting is removed.
    """
    result = {"selection_valid": False, "strict_json_object": False,
              "commentary_items": 0}
    try:
        _bounded_json(response)
        if _object(response).get("status") != "completed":
            return {**result, "reason": "response_not_completed"}
        output = _list(response["output"])
        if not output:
            return {**result, "reason": "missing_output"}
        texts = []
        phases = []
        for item in output:
            item = _object(item)
            if (item.get("type") != "message" or item.get("role") != "assistant"
                    or item.get("status") != "completed"):
                return {**result, "reason": "unexpected_or_incomplete_output"}
            content = _list(item["content"])
            if not content or any(not isinstance(p, dict) or p.get("type") != "output_text"
                                  or not isinstance(p.get("text"), str) for p in content):
                return {**result, "reason": "nontext_or_malformed_output"}
            phase = item.get("phase")
            if "phase" in item and phase not in ("commentary", "final_answer"):
                return {**result, "reason": "unknown_phase"}
            phases.append(phase)
            texts.append("".join(p["text"] for p in content))
        commentary = [text for phase, text in zip(phases, texts) if phase == "commentary"]
        result.update(commentary_items=len(commentary),
                      commentary_text_digests=[_digest(text) for text in commentary])
        if any(phase is not None for phase in phases):
            if None in phases:
                return {**result, "reason": "mixed_phased_and_unphased_output"}
            finals = [text for phase, text in zip(phases, texts) if phase == "final_answer"]
            if len(finals) != 1:
                return {**result, "reason": "missing_or_ambiguous_final_answer"}
            text, selection = finals[0], "explicit_final_answer"
        elif len(texts) == 1:
            text, selection = texts[0], "legacy_single_unphased"
        else:
            return {**result, "reason": "ambiguous_unphased_output"}
        result.update(selection_valid=True, selection=selection,
                      final_text_digest=_digest(text), final_text_characters=len(text))
        try:
            value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
            _json_shape(value)
            result["strict_json_object"] = isinstance(value, dict)
        except (ValueError, TypeError, RecursionError, OverflowError):
            pass
        return result
    except (KeyError, TypeError, ValueError, RecursionError):
        return {**result, "reason": "nontext_or_malformed_output"}


def _manifest(pcm):
    return {"pcm_sha256": hashlib.sha256(pcm).hexdigest(), "bytes": len(pcm),
            "frames": len(pcm) // 2, "duration_seconds": len(pcm) / (2 * RATE),
            "sample_rate": RATE, "channels": 1, "sample_format": "s16le"}


def _read_pcm(path):
    try:
        with path.open("rb") as source:
            data = source.read(MAX_WAV_BYTES + 1)
        if len(data) > MAX_WAV_BYTES:
            raise ValueError("WAV size limit")
        with wave.open(io.BytesIO(data), "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate(),
                    source.getcomptype()) != (1, 2, RATE, "NONE"):
                raise ValueError("WAV format")
            frames = source.getnframes()
            if not 1 <= frames <= MAX_FRAMES:
                raise ValueError("WAV duration")
            pcm = source.readframes(frames)
        if len(pcm) != frames * 2:
            raise ValueError("truncated WAV")
        return pcm
    except (OSError, ValueError, wave.Error, EOFError, RuntimeError):
        raise AuditInputError("invalid_prepared_audio", "Supply complete candidate-A.wav and candidate-B.wav: mono PCM16, 24 kHz, at most 16 seconds and 833536 bytes each.") from None


def _recordings(pcms, presentation):
    candidates = [{"label": "AB"[i], **_manifest(pcm)} for i, pcm in enumerate(pcms)]
    if presentation == "sequential":
        a, b = (len(pcm) // 2 for pcm in pcms)
        segments = [{"label": "A", "start_frame": 0, "end_frame": a},
                    {"label": "B", "start_frame": a + 12000, "end_frame": a + 12000 + b}]
        label = (f"One recording contains two candidates: A at 0–{a/RATE:.6f} seconds; "
                 f"B at {(a+12000)/RATE:.6f}–{(a+12000+b)/RATE:.6f} seconds. "
                 "The half-second silent gap is not a candidate. Tie and unknown are allowed.")
        records = [(pcms[0] + b"\0" * 24000 + pcms[1], label, segments)]
    else:
        records = [(pcm, f"Candidate {'AB'[i]} is the audio item immediately after this "
                    "text item. Any timestamps must be relative to that candidate.",
                    [{"label": "AB"[i], "start_frame": 0, "end_frame": len(pcm) // 2}])
                   for i, pcm in enumerate(pcms)]
    manifests = [{**_manifest(pcm), "label_text": label, "segments": segments}
                 for pcm, label, segments in records]
    return candidates, records, manifests


def _session(prompt):
    return {"type": "realtime", "instructions": prompt, "output_modalities": ["text"],
            "max_output_tokens": 512, "audio": {"input": {
                "format": {"type": "audio/pcm", "rate": RATE}, "turn_detection": None,
                "noise_reduction": None, "transcription": None}},
            "tools": [], "tool_choice": "none", "reasoning": {"effort": "low"},
            "truncation": "disabled"}


def _effective_session(session, config, model):
    session = _object(session)
    audio = _object(_object(session.get("audio", {})).get("input", {}))
    return (session.get("model") == model and session.get("prompt") is None
            and all(key in session and _same_json(session[key], value) for key, value in config.items()
                    if key != "audio")
            and all(key in audio and _same_json(audio[key], value)
                    for key, value in config["audio"]["input"].items()))


def _text_item(text, identifier):
    return {"id": identifier, "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": text}]}


def _usage_valid(usage):
    if not isinstance(usage, dict):
        return False
    a, b, total = (usage.get(k) for k in ("input_tokens", "output_tokens", "total_tokens"))
    if not all(type(n) is int and 0 < n <= 2**53 for n in (a, b, total)) or total != a + b:
        return False
    for name, limit in (("input_token_details", a), ("output_token_details", b)):
        details = usage.get(name, {})
        if not isinstance(details, dict):
            return False
        counts = [details.get(key, 0) for key in ("text_tokens", "audio_tokens", "image_tokens")]
        if any(type(n) is not int or n < 0 for n in counts) or sum(counts) > limit:
            return False
        for key in ("cached_tokens", "reasoning_tokens"):
            n = details.get(key, 0)
            if type(n) is not int or not 0 <= n <= limit:
                return False
        cached_details = details.get("cached_tokens_details", {})
        cached = details.get("cached_tokens", 0)
        if (not isinstance(cached_details, dict)
                or any(type(n) is not int or not 0 <= n <= cached for n in cached_details.values())
                or sum(cached_details.values()) > cached):
            return False
    return True


_SERVER_TYPES = {
    "session.created", "session.updated", "input_audio_buffer.cleared",
    "input_audio_buffer.committed", "conversation.item.added", "conversation.item.done",
    "response.created", "response.done", "response.output_item.added", "response.output_item.done",
    "response.content_part.added", "response.content_part.done", "response.output_text.delta",
    "response.output_text.done",
}


def _audit_trial(trial, task, protocol, prompts, pcms, index):
    checks = {}
    response = _object(trial["response"])
    provenance = _object(response["provenance"])
    request = _object(provenance["request"])
    events = _list(provenance["events"])
    task_type = task["task"]
    presentation = task.get("presentation", "separate")
    candidate_manifests, records, manifests = _recordings(
        [pcms[k] for k in task["candidates"]], presentation)
    config = _session(prompts[task_type])
    expected_request = {"version": TRANSPORT, "model": protocol["model"], "task": task_type,
                        "presentation": presentation, "normalization": "none", "session": config,
                        "question": protocol["questions"][task_type], "recordings": manifests,
                        "chunk_bytes": CHUNK_BYTES}
    _check(checks, "request_matches_frozen_inputs", _same_json(request, expected_request))
    _check(checks, "request_hash", response.get("request_hash") == _digest(request))
    _check(checks, "candidate_manifests", _same_json(provenance.get("candidates"), candidate_manifests))
    _check(checks, "recording_manifests_and_segment_ranges", _same_json(request.get("recordings"), manifests))
    _check(checks, "response_metadata", all(response.get(k) == expected_request[k]
                                           for k in ("model", "task", "presentation", "normalization"))
           and response.get("transport") == TRANSPORT
           and response.get("system_prompt_hash") == _digest(prompts[task_type]))
    _check(checks, "original_feedback_flag_preserved", type(trial.get("feedback_valid")) is bool
           and type(response.get("feedback_valid")) is bool
           and trial["feedback_valid"] == response.get("feedback_valid"))
    _check(checks, "completed_independent_call_without_error", response.get("status") == "complete"
           and response.get("cached") is False and trial.get("independent_call") is True
           and not any("error" in obj for obj in (trial, response, provenance)))

    # Trace positions are receive order, not timestamps of server-side processing.
    client, server = [], []
    times = []
    trace_shape = True
    for i, entry in enumerate(events):
        entry = _object(entry)
        event = _object(entry["event"])
        kind = event.get("type")
        direction = entry.get("direction")
        if not isinstance(kind, str) or direction not in ("client", "server"):
            raise TypeError("invalid trace entry")
        elapsed = entry.get("elapsed_seconds")
        trace_shape &= type(elapsed) in (int, float) and elapsed >= 0
        times.append(elapsed if type(elapsed) in (int, float) else -1)
        (client if direction == "client" else server).append((i, event))
    _check(checks, "trace_clock_order", trace_shape and times == sorted(times))
    _check(checks, "all_client_sends_completed", bool(client)
           and all(events[i].get("send_completed") is True for i, _ in client))
    for direction, entries in (("client", client), ("server", server)):
        ids = [event.get("event_id") for _, event in entries]
        _check(checks, direction + "_event_ids_unique", all(_identifier(k) for k in ids)
               and len(set(_digest(k) for k in ids)) == len(ids))
    _check(checks, "no_server_errors", not any(e["type"] == "error" for _, e in server))
    _check(checks, "no_history_deletion_or_truncation", not any(
        "delet" in e["type"] or "truncat" in e["type"] for _, e in client + server))
    _check(checks, "server_event_types_supported", all(e["type"] in _SERVER_TYPES for _, e in server))

    expected_client = [{"type": "session.update", "session": config},
                       {"type": "conversation.item.create", "item": _text_item(
                           expected_request["question"], "balag_question")}]
    for j, (pcm, label, _) in enumerate(records):
        expected_client.extend([
            {"type": "conversation.item.create", "item": _text_item(label, f"balag_label_{j}")},
            {"type": "input_audio_buffer.clear"}])
        for offset in range(0, len(pcm), CHUNK_BYTES):
            # Frozen sanitizer hashes JSON-encoded base64 STRING, not raw PCM.
            encoded = base64.b64encode(pcm[offset:offset + CHUNK_BYTES]).decode("ascii")
            expected_client.append({"type": "input_audio_buffer.append",
                                    "audio": {"omitted": True, "sha256": _digest(encoded)}})
        expected_client.append({"type": "input_audio_buffer.commit"})
    expected_client.append({"type": "response.create", "response": {
        "output_modalities": ["text"], "max_output_tokens": 512}})
    actual_client = [{k: v for k, v in e.items() if k != "event_id"} for _, e in client]
    _check(checks, "client_clear_append_commit_sequence", [e["type"] for e in actual_client]
           == [e["type"] for e in expected_client])
    _check(checks, "wire_question_labels_settings_and_response", _same_json([e for e in actual_client
           if e["type"] != "input_audio_buffer.append"], [e for e in expected_client
           if e["type"] != "input_audio_buffer.append"]))
    _check(checks, "all_append_digests", _same_json([e for e in actual_client
           if e["type"] == "input_audio_buffer.append"], [e for e in expected_client
           if e["type"] == "input_audio_buffer.append"]))

    def positions(entries, kind):
        return [(i, e) for i, e in entries if e["type"] == kind]

    def one(entries, kind):
        found = positions(entries, kind)
        return found[0] if len(found) == 1 else (-1, {})

    created_at, session_created = one(server, "session.created")
    updated_at, session_updated = one(server, "session.updated")
    update_at, _ = one(client, "session.update")
    input_positions = positions(client, "conversation.item.create")
    session_id = _object(session_updated.get("session", {})).get("id")
    _check(checks, "session_acknowledged_before_input", 0 <= created_at < update_at < updated_at
           and bool(input_positions) and updated_at < input_positions[0][0]
           and _identifier(session_id)
           and _object(session_created.get("session", {})).get("id") == session_id)
    _check(checks, "effective_session_settings", _effective_session(
        session_updated.get("session", {}), config, protocol["model"])
        and _object(session_created.get("session", {})).get("model") == protocol["model"])

    request_at, response_request = one(client, "response.create")
    response_at, response_created = one(server, "response.created")
    done_at, response_done = one(server, "response.done")
    final = _object(response_done.get("response", {}))
    initial = _object(response_created.get("response", {}))
    final_output = _list(final.get("output", []))
    for item in final_output:
        _object(item)
    response_id, conversation_id = final.get("id"), final.get("conversation_id")
    override = _object(response_request.get("response", {}))
    _check(checks, "response_uses_default_conversation_without_input_override", request_at >= 0
           and "input" not in override and "conversation" not in override)
    _check(checks, "one_response_created_and_done", 0 <= request_at < response_at < done_at
           and done_at == len(events) - 1 and _identifier(response_id)
           and initial.get("id") == response_id and _identifier(conversation_id)
           and initial.get("conversation_id") == conversation_id
           and initial.get("status") == "in_progress" and final.get("status") == "completed"
           and initial.get("status_details") is None and final.get("status_details") is None
           and initial.get("usage") is None and initial.get("output") == []
           and all(r.get("output_modalities") == ["text"] and type(r.get("max_output_tokens")) is int
                   and r.get("max_output_tokens") == 512
                   for r in (initial, final)))
    _check(checks, "response_references_and_order", all(
        response_at <= i <= done_at and (e.get("response_id") == response_id
        if e["type"] not in ("response.created", "response.done") else True)
        for i, e in server if e["type"].startswith("response.")))
    _check(checks, "final_response_and_usage_match_saved_receipt", _same_json(final, provenance.get("response"))
           and _same_json(final.get("usage"), response.get("usage")) and _usage_valid(final.get("usage")))
    _check(checks, "socket_closure_recorded", provenance.get("socket_closed") is True)

    commits = positions(client, "input_audio_buffer.commit")
    acks = positions(server, "input_audio_buffer.committed")
    audio_ids = [e.get("item_id") for _, e in acks]
    _check(checks, "commit_ack_ids", len(acks) == len(records) and all(_identifier(k) for k in audio_ids)
           and len(set(_digest(k) for k in audio_ids)) == len(audio_ids)
           and not any(k in ("balag_question", "balag_label_0", "balag_label_1") for k in audio_ids)
           and provenance.get("audio_item_ids") == audio_ids)
    _check(checks, "commit_ack_parents_and_order", len(commits) == len(acks) == len(records)
           and all(commit[0] < ack[0] < (input_positions[j + 2][0]
                   if j + 2 < len(input_positions) else request_at)
                   and ack[1].get("previous_item_id") == f"balag_label_{j}"
                   for j, (commit, ack) in enumerate(zip(commits, acks))))
    clears = positions(client, "input_audio_buffer.clear")
    cleared = positions(server, "input_audio_buffer.cleared")
    appends = positions(client, "input_audio_buffer.append")
    _check(checks, "clear_ack_before_append", len(clears) == len(cleared) == len(commits)
           and all(clear[0] < ack[0] < commit[0]
                   and all(ack[0] < i for i, _ in appends if clear[0] < i < commit[0])
                   for clear, ack, commit in zip(clears, cleared, commits)))

    chain = [("balag_question", None, {**_text_item(expected_request["question"], "balag_question"),
                                      "status": "completed"})]
    parent = "balag_question"
    for j, (_, label, _) in enumerate(records):
        label_id = f"balag_label_{j}"
        chain.append((label_id, parent, {**_text_item(label, label_id), "status": "completed"}))
        # Missing ACKs remain a failed check; placeholders cannot match a real item.
        audio_id = audio_ids[j] if j < len(audio_ids) else None
        chain.append((audio_id, label_id, {"id": audio_id, "type": "message", "role": "user",
                     "status": "completed", "content": [{"type": "input_audio", "transcript": None}]}))
        parent = audio_id
    receipt_positions = {}
    input_receipts_match = True
    for kind in ("conversation.item.added", "conversation.item.done"):
        received = [(i, e) for i, e in positions(server, kind)
                    if _object(e.get("item", {})).get("role") != "assistant"]
        input_receipts_match &= len(received) == len(chain)
        for (identifier, previous, item), (i, event) in zip(chain, received):
            input_receipts_match &= (_same_json(event.get("item"), item) and "previous_item_id" in event
                                     and event["previous_item_id"] == previous)
            receipt_positions[kind, _digest(identifier)] = i
    _check(checks, "server_user_items_content_order_and_parents", input_receipts_match)
    receipt_order = True
    audio_done = []

    def position(entries, j):
        return entries[j][0] if j < len(entries) else -1

    for j, (identifier, _, _) in enumerate(chain):
        added = receipt_positions.get(("conversation.item.added", _digest(identifier)), -1)
        done = receipt_positions.get(("conversation.item.done", _digest(identifier)), -1)
        if j == 0:
            send = position(input_positions, 0)
        elif j % 2:
            send = position(input_positions, (j + 1) // 2)
        else:
            send = position(commits, j // 2 - 1)
        receipt_order &= 0 <= send < added < done < response_at
        if j == 0 or j % 2:
            following = position(clears, (j - 1) // 2) if j else position(input_positions, 1)
            receipt_order &= done < following
        else:
            audio_done.append(done)
    _check(checks, "server_input_completion_before_response_created", receipt_order)

    # Also bind assistant conversation receipts to the output items, so an extra
    # hidden conversation item cannot silently change the observed context.
    assistant_match = bool(final_output)
    output_ids = [item.get("id") for item in final_output]
    assistant_match &= all(_identifier(k) for k in output_ids)
    assistant_match &= len(set(_digest(k) for k in output_ids + [c[0] for c in chain])) == (
        len(output_ids) + len(chain))
    for kind in ("conversation.item.added", "conversation.item.done"):
        received = [(i, e) for i, e in positions(server, kind)
                    if _object(e.get("item", {})).get("role") == "assistant"]
        assistant_match &= len(received) == len(final_output)
        previous = parent
        for output, (i, event) in zip(final_output, received):
            item = _object(event["item"])
            assistant_match &= (response_at < i < done_at and event.get("previous_item_id") == previous
                                and "previous_item_id" in event
                                and output.get("type") == item.get("type") == "message"
                                and output.get("role") == item.get("role") == "assistant"
                                and output.get("status") == "completed"
                                and item.get("id") == output.get("id")
                                and item.get("phase") == output.get("phase"))
            if kind == "conversation.item.done":
                assistant_match &= _same_json(item, output)
            previous = output.get("id")
    _check(checks, "assistant_items_match_final_response", assistant_match)
    try:
        parts = [p for item in final_output for p in _list(item["content"])]
        raw_matches = (bool(parts) and all(isinstance(p, dict) and p.get("type") == "output_text"
                       and isinstance(p.get("text"), str) for p in parts)
                       and "".join(p["text"] for p in parts) == response.get("raw_text"))
    except (KeyError, TypeError):
        raw_matches = False
    _check(checks, "frozen_concatenated_text_receipt", raw_matches)

    inspection = inspect_final_answer(final)
    report = {"trial_index": index, "trial_id_digest": _digest(trial["id"]), "checks": checks,
              "client_receipt_consistent": all(checks.values()),
              "original_feedback_valid": trial.get("feedback_valid")
              if type(trial.get("feedback_valid")) is bool else None,
              "final_answer_inspection": inspection,
              "phase_concatenation_observed": raw_matches and inspection["selection_valid"]
              and inspection["commentary_items"] > 0,
              "counts": {"client_appends": len(appends), "commit_acknowledgements": len(acks)},
              "observed_order": {
                  "all_audio_done_received_before_client_response_request": bool(audio_done)
                  and all(0 <= i < request_at for i in audio_done),
                  "all_audio_done_received_before_server_response_created": bool(audio_done)
                  and all(0 <= i < response_at for i in audio_done),
                  "note": "Trace receive order; a later receipt than the client request is not proof of a race."}}
    return report, session_id, conversation_id


def audit_run(data, protocol, prepared_directory):
    """Return a portable strict-JSON report for the saved full frozen run.

    Reads only prepared.json and candidate-A/B.wav under prepared_directory.
    Malformed/oversized input raises AuditInputError; inconsistencies are failed
    named checks in the report. The inputs and saved outcomes are never modified.
    """
    _bounded_json(data)
    _bounded_json(protocol)
    try:
        return _audit_run(_object(data), _object(protocol), Path(prepared_directory))
    except AuditInputError:
        raise
    except (KeyError, TypeError, IndexError, ValueError, OverflowError, RecursionError):
        raise AuditInputError("invalid_structure", "Supply the full frozen results trace, its protocol with unique tasks, and the prepared directory; a portable live-summary is insufficient.") from None


def _audit_run(data, protocol, directory):
    checks = {}
    prompts = _object(data["system_prompts"])
    if set(prompts) != {"observe", "compare"} or any(not isinstance(p, str) for p in prompts.values()):
        raise TypeError("invalid prompts")
    identity = {"protocol": protocol, "transport": data["transport"], "system_prompts": prompts}
    protocol_hash = _digest(identity)
    _check(checks, "protocol_identity", _same_json(data.get("protocol"), protocol)
           and data.get("protocol_hash") == protocol_hash and data.get("transport") == TRANSPORT
           and data.get("schema_version") == protocol.get("schema_version") == 1
           and protocol.get("model") == "gpt-realtime-2.1"
           and protocol.get("reasoning_effort") == "low" and protocol.get("normalize") is False)
    tasks = _list(protocol["tasks"], 64)
    for task in tasks:
        task = _object(task)
        candidates = _list(task["candidates"], 2)
        if (not _identifier(task["id"]) or task["task"] not in ("observe", "compare")
                or task.get("presentation", "separate") not in ("separate", "sequential")
                or len(candidates) != (1 if task["task"] == "observe" else 2)
                or any(k not in ("A", "B") for k in candidates)
                or (task["task"] == "observe" and task.get("presentation", "separate") != "separate")
                or not isinstance(protocol["questions"][task["task"]], str)):
            raise ValueError("invalid task")
    if not tasks or len({t["id"] for t in tasks}) != len(tasks):
        raise ValueError("invalid task IDs")
    if type(protocol["task_order_seed"]) is not int:
        raise TypeError("invalid seed")
    tail = tasks[2:].copy()
    random.Random(protocol["task_order_seed"]).shuffle(tail)
    scheduled = tasks[:2] + tail
    expected_ids = [t["id"] for t in scheduled]
    trials = _list(data["trials"], 64)
    for trial in trials:
        _object(trial)
        if not _identifier(trial["id"]):
            raise ValueError("invalid trial ID")
    _check(checks, "exact_scheduled_trials_and_order", type(protocol.get("call_limit")) is int
           and protocol["call_limit"] == len(tasks) and _same_json(data.get("tasks"), scheduled)
           and data.get("execution_order") == expected_ids
           and [t["id"] for t in trials] == expected_ids)
    _check(checks, "no_recorded_run_error", "error" not in data)
    _check(checks, "source_manifest_matches_protocol", data.get("source_sha256") == protocol.get("source_sha256"))
    prepared = load_audit_json(directory / "prepared.json")
    pcms = {k: _read_pcm(directory / f"candidate-{k}.wav") for k in "AB"}
    actual = {"protocol_hash": protocol_hash, "candidates": {k: _manifest(pcms[k]) for k in "AB"}}
    _check(checks, "prepared_pcm_matches_manifests", _same_json(prepared, actual)
           and _same_json(data.get("prepared"), actual))
    by_id = {task["id"]: task for task in tasks}
    reports, sessions, conversations = [], [], []
    for i, trial in enumerate(trials):
        if trial["id"] not in by_id:
            raise ValueError("unscheduled trial")
        report, session, conversation = _audit_trial(trial, by_id[trial["id"]], protocol,
                                                      prompts, pcms, i)
        reports.append(report)
        sessions.append(session)
        conversations.append(conversation)
    _check(checks, "distinct_sessions_and_conversations", len(sessions) == len(tasks)
           and all(_identifier(k) for k in sessions + conversations)
           and len(set(_digest(k) for k in sessions)) == len(tasks)
           and len(set(_digest(k) for k in conversations)) == len(tasks))
    return {"schema_version": 1, "kind": "offline_client_receipt_consistency",
            "protocol_hash": protocol_hash, "checks": checks,
            "client_receipt_consistent": all(checks.values())
            and all(r["client_receipt_consistent"] for r in reports),
            "prepared_pcm": actual["candidates"], "trials": reports,
            "counts": {"trials": len(reports),
                       "original_feedback_valid": sum(r["original_feedback_valid"] is True for r in reports),
                       "isolated_strict_json_objects": sum(r["final_answer_inspection"]["strict_json_object"]
                                                           for r in reports),
                       "client_appends": sum(r["counts"]["client_appends"] for r in reports),
                       "commit_acknowledgements": sum(r["counts"]["commit_acknowledgements"] for r in reports)},
            "server_waveform": {"status": "unknown", "reason": "Sanitized receipts contain no verified server waveform; acknowledgements and token usage do not establish exact server decoding."},
            "scope": "Inspection only. No hearing, task accuracy, delivery proof, or eligibility conclusion; original feedback and saved outcomes unchanged."}
