"""Synthetic stdlib receipts; no private recordings, listener imports or API calls."""
import base64
import copy
import hashlib
import json
import random
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

from balag.listener_audit import AuditInputError, audit_run, inspect_final_answer, load_audit_json


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def manifest(pcm):
    return {"pcm_sha256": hashlib.sha256(pcm).hexdigest(), "bytes": len(pcm),
            "frames": len(pcm) // 2, "duration_seconds": len(pcm) / 48000,
            "sample_rate": 24000, "channels": 1, "sample_format": "s16le"}


def write_wav(path, pcm, channels=1, rate=24000, width=2):
    with wave.open(str(path), "wb") as target:
        target.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        target.writeframes(pcm)


def session_config(prompt):
    return {"type": "realtime", "instructions": prompt, "output_modalities": ["text"],
            "max_output_tokens": 512, "audio": {"input": {
                "format": {"type": "audio/pcm", "rate": 24000}, "turn_detection": None,
                "noise_reduction": None, "transcription": None}},
            "tools": [], "tool_choice": "none", "reasoning": {"effort": "low"},
            "truncation": "disabled"}


def message(text="{}", phase="final_answer", identifier="answer"):
    result = {"id": identifier, "type": "message", "role": "assistant", "status": "completed",
              "content": [{"type": "output_text", "text": text}]}
    if phase is not None:
        result["phase"] = phase
    return result


def synthetic_run(directory):
    # Different durations, signs, and byte pairs expose swaps, endianness mistakes,
    # accidental unsigned decoding, and hashes of silence/identical test signals.
    a = [-32768, 13, -211, 32767, 521, -4096, 0]
    b = [1234, -23, 27181, -31234, 819, -7, 1]
    pcms = {"A": b"".join(struct.pack("<h", a[i % len(a)]) for i in range(15007)),
            "B": b"".join(struct.pack("<h", b[i % len(b)]) for i in range(18011))}
    for label, pcm in pcms.items():
        write_wav(directory / f"candidate-{label}.wav", pcm)
    tasks = [
        {"id": "observe-A", "task": "observe", "candidates": ["A"]},
        {"id": "observe-B", "task": "observe", "candidates": ["B"]},
        *[{"id": name, "task": "compare", "presentation": presentation, "candidates": pair}
          for name, presentation, pair in [
              ("identical-AA", "separate", ["A", "A"]),
              ("identical-BB", "separate", ["B", "B"]),
              ("separate-AB", "separate", ["A", "B"]),
              ("separate-BA", "separate", ["B", "A"]),
              ("sequential-AB", "sequential", ["A", "B"]),
              ("sequential-BA", "sequential", ["B", "A"])]]]
    protocol = {"schema_version": 1, "model": "gpt-realtime-2.1", "reasoning_effort": "low",
                "normalize": False, "task_order_seed": 20261115, "tasks": tasks, "call_limit": 8,
                "source_sha256": {label: digest("synthetic-source-" + label) for label in "AB"},
                "questions": {"observe": "Describe the recording.", "compare": "Compare A and B."}}
    prompts = {"observe": "Observe system instructions.", "compare": "Compare system instructions."}
    identity = {"protocol": protocol, "transport": "realtime-pcm16-v1", "system_prompts": prompts}
    protocol_hash = digest(identity)
    prepared = {"protocol_hash": protocol_hash,
                "candidates": {label: manifest(pcm) for label, pcm in pcms.items()}}
    (directory / "prepared.json").write_text(json.dumps(prepared))
    tail = tasks[2:].copy()
    random.Random(20261115).shuffle(tail)
    scheduled = tasks[:2] + tail
    data = {"schema_version": 1, **identity, "protocol_hash": protocol_hash,
            "source_sha256": protocol["source_sha256"], "tasks": scheduled,
            "execution_order": [t["id"] for t in scheduled], "prepared": prepared, "trials": []}
    for index, task in enumerate(scheduled):
        presentation = task.get("presentation", "separate")
        selected = [pcms[label] for label in task["candidates"]]
        if presentation == "sequential":
            first, second = (len(pcm) // 2 for pcm in selected)
            label = (f"One recording contains two candidates: A at 0–{first/24000:.6f} seconds; "
                     f"B at {(first+12000)/24000:.6f}–{(first+12000+second)/24000:.6f} seconds. "
                     "The half-second silent gap is not a candidate. Tie and unknown are allowed.")
            segments = [{"label": "A", "start_frame": 0, "end_frame": first},
                        {"label": "B", "start_frame": first + 12000,
                         "end_frame": first + 12000 + second}]
            recordings = [(selected[0] + bytes(24000) + selected[1], label, segments)]
        else:
            recordings = [(pcm, f"Candidate {'AB'[i]} is the audio item immediately after this "
                           "text item. Any timestamps must be relative to that candidate.",
                           [{"label": "AB"[i], "start_frame": 0, "end_frame": len(pcm) // 2}])
                          for i, pcm in enumerate(selected)]
        config = session_config(prompts[task["task"]])
        request = {"version": "realtime-pcm16-v1", "model": protocol["model"], "task": task["task"],
                   "presentation": presentation, "normalization": "none", "session": config,
                   "question": protocol["questions"][task["task"]], "chunk_bytes": 24000,
                   "recordings": [{**manifest(pcm), "label_text": label, "segments": segments}
                                  for pcm, label, segments in recordings]}
        events = []

        def emit(direction, kind, **fields):
            event = {"type": kind, "event_id": f"{direction}-{len(events)}", **copy.deepcopy(fields)}
            entry = {"direction": direction, "elapsed_seconds": len(events) / 100, "event": event}
            if direction == "client":
                entry["send_completed"] = True
            events.append(entry)

        def input_text(identifier, text, parent):
            item = {"id": identifier, "type": "message", "role": "user",
                    "content": [{"type": "input_text", "text": text}]}
            emit("client", "conversation.item.create", item=item)
            for kind in ("conversation.item.added", "conversation.item.done"):
                emit("server", kind, previous_item_id=parent, item={**item, "status": "completed"})

        def input_audio(identifier, parent):
            item = {"id": identifier, "type": "message", "role": "user", "status": "completed",
                    "content": [{"type": "input_audio", "transcript": None}]}
            for kind in ("conversation.item.added", "conversation.item.done"):
                emit("server", kind, previous_item_id=parent, item=item)

        emit("server", "session.created", session={"id": f"session-{index}", "model": protocol["model"]})
        emit("client", "session.update", session=config)
        emit("server", "session.updated", session={**config, "id": f"session-{index}",
                                                  "model": protocol["model"]})
        input_text("balag_question", request["question"], None)
        parent, audio_ids = "balag_question", []
        for j, (pcm, label, _) in enumerate(recordings):
            label_id, audio_id = f"balag_label_{j}", f"audio-{index}-{j}"
            input_text(label_id, label, parent)
            emit("client", "input_audio_buffer.clear")
            emit("server", "input_audio_buffer.cleared")
            for offset in range(0, len(pcm), 24000):
                encoded = base64.b64encode(pcm[offset:offset + 24000]).decode("ascii")
                emit("client", "input_audio_buffer.append", audio={"omitted": True, "sha256": digest(encoded)})
            emit("client", "input_audio_buffer.commit")
            emit("server", "input_audio_buffer.committed", item_id=audio_id, previous_item_id=label_id)
            audio_ids.append(audio_id)
            parent = audio_id
            if j < len(recordings) - 1:
                input_audio(audio_id, label_id)
        emit("client", "response.create", response={"output_modalities": ["text"], "max_output_tokens": 512})
        # The final audio completion is RECEIVED after the client request, as in
        # the saved run. It still precedes observed server response creation.
        input_audio(audio_ids[-1], f"balag_label_{len(recordings)-1}")
        response_id, conversation_id = f"response-{index}", f"conversation-{index}"
        usage = {"input_tokens": 21, "output_tokens": 7, "total_tokens": 28,
                 "input_token_details": {"text_tokens": 11, "audio_tokens": 10},
                 "output_token_details": {"text_tokens": 7, "audio_tokens": 0, "reasoning_tokens": 3}}
        output = message(">{}", identifier=f"answer-{index}")
        initial = {"id": response_id, "conversation_id": conversation_id, "status": "in_progress",
                   "output_modalities": ["text"], "max_output_tokens": 512, "output": [], "usage": None}
        final = {**initial, "status": "completed", "output": [output], "usage": usage}
        emit("server", "response.created", response=initial)
        emit("server", "conversation.item.added", previous_item_id=parent,
             item={**output, "status": "in_progress", "content": []})
        emit("server", "conversation.item.done", previous_item_id=parent, item=output)
        emit("server", "response.done", response=final)
        response = {"model": protocol["model"], "transport": "realtime-pcm16-v1", "task": task["task"],
                    "presentation": presentation, "normalization": "none", "status": "complete",
                    "request_hash": digest(request), "system_prompt_hash": digest(prompts[task["task"]]),
                    "feedback_valid": False, "raw_text": ">{}", "usage": usage, "cached": False,
                    "provenance": {"request": request, "candidates": [
                        {"label": "AB"[j], **manifest(pcm)} for j, pcm in enumerate(selected)],
                        "audio_item_ids": audio_ids, "response": final, "events": events,
                        "socket_closed": True}}
        data["trials"].append({"id": task["id"], "response": response, "feedback_valid": False,
                               "correct": False, "actual": None, "independent_call": True})
    return data, protocol, pcms


class AuditTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.data, self.protocol, self.pcms = synthetic_run(self.directory)

    def audit(self):
        return audit_run(self.data, self.protocol, self.directory)

    def events(self, trial=0):
        return self.data["trials"][trial]["response"]["provenance"]["events"]

    def event(self, kind, trial=0, direction=None):
        return next(entry["event"] for entry in self.events(trial)
                    if entry["event"]["type"] == kind
                    and (direction is None or entry["direction"] == direction))

    def remove(self, kind, predicate=lambda event: True):
        events = self.events()
        index = next(i for i, entry in enumerate(events)
                     if entry["event"]["type"] == kind and predicate(entry["event"]))
        del events[index]

    def assert_fails(self, name, global_check=False):
        report = self.audit()
        self.assertFalse(report["client_receipt_consistent"])
        checks = report["checks"] if global_check else report["trials"][0]["checks"]
        self.assertFalse(checks[name], checks)
        return report

    def test_correct_separate_sequential_and_signed_pcm_receipts(self):
        before = copy.deepcopy(self.data)
        report = self.audit()
        self.assertTrue(report["client_receipt_consistent"], report)
        self.assertEqual(self.data, before)
        self.assertEqual(report["counts"]["trials"], 8)
        self.assertEqual(report["counts"]["commit_acknowledgements"], 12)
        self.assertEqual(report["counts"]["original_feedback_valid"], 0)
        self.assertEqual(report["counts"]["isolated_strict_json_objects"], 0)
        self.assertEqual(report["server_waveform"]["status"], "unknown")
        self.assertEqual(report["prepared_pcm"]["A"]["pcm_sha256"], hashlib.sha256(self.pcms["A"]).hexdigest())
        for trial in report["trials"]:
            self.assertFalse(trial["observed_order"]["all_audio_done_received_before_client_response_request"])
            self.assertTrue(trial["observed_order"]["all_audio_done_received_before_server_response_created"])
        for task, trial in zip(self.data["tasks"], self.data["trials"]):
            request = trial["response"]["provenance"]["request"]
            if task["id"] == "separate-BA":
                self.assertEqual(request["recordings"][0]["pcm_sha256"], manifest(self.pcms["B"])["pcm_sha256"])
                self.assertTrue(request["recordings"][0]["label_text"].startswith("Candidate A "))
            if task["id"] == "sequential-AB":
                combined = self.pcms["A"] + bytes(24000) + self.pcms["B"]
                self.assertEqual(request["recordings"][0]["pcm_sha256"], manifest(combined)["pcm_sha256"])
                segments = request["recordings"][0]["segments"]
                self.assertEqual(segments[1]["start_frame"] - segments[0]["end_frame"], 12000)

    def test_tampered_prepared_pcm(self):
        write_wav(self.directory / "candidate-A.wav", b"\x00\x80" + self.pcms["A"][2:][::-1])
        report = self.assert_fails("prepared_pcm_matches_manifests", global_check=True)
        self.assertFalse(report["trials"][0]["checks"]["all_append_digests"])

    def test_sanitized_digest_is_json_base64_not_raw_sha256(self):
        event = self.event("input_audio_buffer.append")
        raw_hash = hashlib.sha256(self.pcms["A"][:24000]).hexdigest()
        self.assertNotEqual(event["audio"]["sha256"], raw_hash)
        self.assertEqual(event["audio"]["sha256"], digest(base64.b64encode(self.pcms["A"][:24000]).decode()))
        event["audio"]["sha256"] = raw_hash
        self.assert_fails("all_append_digests")

    def test_missing_duplicate_and_reordered_append(self):
        original = copy.deepcopy(self.data)
        for change in ("missing", "duplicate", "reordered"):
            with self.subTest(change=change):
                self.data = copy.deepcopy(original)
                events = self.events()
                indices = [i for i, entry in enumerate(events) if entry["event"]["type"] == "input_audio_buffer.append"]
                if change == "missing":
                    del events[indices[0]]
                elif change == "duplicate":
                    events.insert(indices[0], copy.deepcopy(events[indices[0]]))
                else:
                    events[indices[0]], events[indices[1]] = events[indices[1]], events[indices[0]]
                self.assert_fails("all_append_digests")

    def test_missing_commit_ack_and_user_item(self):
        original = copy.deepcopy(self.data)
        for kind, check in (("input_audio_buffer.committed", "commit_ack_ids"),
                            ("conversation.item.done", "server_user_items_content_order_and_parents"),
                            ("conversation.item.added", "server_user_items_content_order_and_parents"),
                            ("input_audio_buffer.cleared", "clear_ack_before_append")):
            with self.subTest(kind=kind):
                self.data = copy.deepcopy(original)
                self.remove(kind, lambda e: "item" not in e or e["item"]["content"][0]["type"] == "input_audio")
                self.assert_fails(check)

    def test_audio_ack_and_item_parents_must_be_present_and_correct(self):
        original = copy.deepcopy(self.data)
        for kind in ("input_audio_buffer.committed", "conversation.item.added", "conversation.item.done"):
            for parent in ("wrong-parent", None, "missing"):
                with self.subTest(kind=kind, parent=parent):
                    self.data = copy.deepcopy(original)
                    event = next(entry["event"] for entry in self.events()
                                 if entry["event"]["type"] == kind and ("item_id" in entry["event"]
                                 or entry["event"]["item"]["content"][0]["type"] == "input_audio"))
                    if parent == "missing":
                        del event["previous_item_id"]
                    else:
                        event["previous_item_id"] = parent
                    self.assert_fails("commit_ack_parents_and_order" if kind.startswith("input_")
                                      else "server_user_items_content_order_and_parents")

    def test_question_and_later_label_parents(self):
        self.event("conversation.item.added")["previous_item_id"] = "previous-trial"
        self.assert_fails("server_user_items_content_order_and_parents")
        self.data, self.protocol, _ = synthetic_run(self.directory)
        index = next(i for i, t in enumerate(self.data["tasks"]) if t["id"] == "separate-BA")
        event = next(e["event"] for e in self.events(index) if e["event"]["type"] == "conversation.item.done"
                     and e["event"]["item"]["id"] == "balag_label_1")
        event["previous_item_id"] = "balag_label_0"
        self.assertFalse(self.audit()["trials"][index]["checks"]["server_user_items_content_order_and_parents"])

    def test_explicit_response_input_override_even_empty_is_rejected(self):
        self.event("response.create")["response"]["input"] = []
        self.assert_fails("response_uses_default_conversation_without_input_override")

    def test_explicit_response_conversation_override_is_rejected(self):
        self.event("response.create")["response"]["conversation"] = "none"
        self.assert_fails("response_uses_default_conversation_without_input_override")

    def move_before(self, kind, before_kind):
        events = self.events()
        entry = next(e for e in events if e["event"]["type"] == kind)
        events.remove(entry)
        index = next(i for i, e in enumerate(events) if e["event"]["type"] == before_kind)
        events.insert(index, entry)
        for i, item in enumerate(events):
            item["elapsed_seconds"] = i / 100

    def test_client_request_before_ack_fails(self):
        self.move_before("response.create", "input_audio_buffer.committed")
        self.assert_fails("commit_ack_parents_and_order")

    def test_server_creation_before_audio_completion_fails_without_race_claim(self):
        events = self.events()
        created = next(e for e in events if e["event"]["type"] == "response.created")
        events.remove(created)
        index = next(i for i, e in enumerate(events) if e["event"]["type"] == "conversation.item.done"
                     and e["event"]["item"]["content"][0]["type"] == "input_audio")
        events.insert(index, created)
        for i, item in enumerate(events):
            item["elapsed_seconds"] = i / 100
        report = self.assert_fails("server_input_completion_before_response_created")
        self.assertTrue(report["trials"][0]["checks"]["one_response_created_and_done"])
        self.assertFalse(report["trials"][0]["observed_order"]["all_audio_done_received_before_server_response_created"])

    def test_audio_completion_can_precede_client_request_too(self):
        events = self.events()
        request = next(e for e in events if e["event"]["type"] == "response.create")
        events.remove(request)
        index = next(i for i, e in enumerate(events) if e["event"]["type"] == "response.created")
        events.insert(index, request)
        for i, item in enumerate(events):
            item["elapsed_seconds"] = i / 100
        report = self.audit()
        self.assertTrue(report["client_receipt_consistent"], report)
        self.assertTrue(report["trials"][0]["observed_order"]["all_audio_done_received_before_client_response_request"])

    def test_send_must_complete(self):
        entry = next(e for e in self.events() if e["direction"] == "client")
        entry["send_completed"] = False
        self.assert_fails("all_client_sends_completed")

    def test_effective_settings_mismatch_or_missing_disable(self):
        original = copy.deepcopy(self.data)
        for field, value in (("reasoning", {"effort": "high"}), ("tools", [{"type": "function"}]),
                             ("output_modalities", ["audio"]), ("instructions", "changed"),
                             ("truncation", "auto"), ("tool_choice", "auto"), ("model", "other"),
                             ("max_output_tokens", 1024)):
            with self.subTest(field=field):
                self.data = copy.deepcopy(original)
                self.event("session.updated")["session"][field] = value
                self.assert_fails("effective_session_settings")
        for field, value in (("format", {"type": "audio/pcm", "rate": 48000}),
                             ("turn_detection", {}), ("noise_reduction", {}), ("transcription", {})):
            with self.subTest(audio_field=field):
                self.data = copy.deepcopy(original)
                self.event("session.updated")["session"]["audio"]["input"][field] = value
                self.assert_fails("effective_session_settings")
        self.data = copy.deepcopy(original)
        del self.event("session.updated")["session"]["audio"]["input"]["turn_detection"]
        self.assert_fails("effective_session_settings")

    def test_settings_ack_must_precede_input(self):
        self.move_before("conversation.item.create", "session.updated")
        self.assert_fails("session_acknowledged_before_input")

    def test_duplicate_missing_and_out_of_order_trials(self):
        original = copy.deepcopy(self.data)
        for change in ("duplicate", "missing", "out_of_order"):
            with self.subTest(change=change):
                self.data = copy.deepcopy(original)
                if change == "duplicate":
                    self.data["trials"][1] = copy.deepcopy(self.data["trials"][0])
                elif change == "missing":
                    self.data["trials"].pop()
                else:
                    self.data["trials"].reverse()
                self.assert_fails("exact_scheduled_trials_and_order", global_check=True)

    def test_protocol_hash_exact_identity_and_supplied_protocol(self):
        original = copy.deepcopy(self.data)
        for field in ("protocol", "system_prompts", "transport"):
            with self.subTest(field=field):
                self.data = copy.deepcopy(original)
                if field == "protocol":
                    self.data[field] = {**self.protocol, "unexpected": "changed"}
                elif field == "system_prompts":
                    self.data[field]["observe"] += " changed"
                else:
                    self.data[field] = "other-transport"
                self.assert_fails("protocol_identity", global_check=True)

    def test_no_unrecorded_error(self):
        self.data["error"] = {"response": "not-in-trials"}
        self.assert_fails("no_recorded_run_error", global_check=True)

    def test_server_error_and_history_mutations(self):
        for kind in ("error", "conversation.item.deleted", "conversation.item.truncated"):
            with self.subTest(kind=kind):
                entry = {"direction": "server", "elapsed_seconds": 0.005,
                         "event": {"type": kind, "event_id": "extra"}}
                self.events().insert(1, entry)
                self.assert_fails("no_server_errors" if kind == "error" else "no_history_deletion_or_truncation")
                self.events().pop(1)

    def test_wire_labels_are_checked_independently_of_request_claims(self):
        event = self.event("conversation.item.create")
        event["item"]["content"][0]["text"] = "Different question"
        self.assert_fails("wire_question_labels_settings_and_response")
        self.data, self.protocol, _ = synthetic_run(self.directory)
        label = next(e["event"] for e in self.events() if e["event"]["type"] == "conversation.item.create"
                     and e["event"]["item"]["id"] == "balag_label_0")
        label["item"]["content"][0]["text"] = "Candidate B instead"
        self.assert_fails("wire_question_labels_settings_and_response")

    def test_recording_segments_and_manifests_are_reconstructed(self):
        index = next(i for i, t in enumerate(self.data["tasks"]) if t.get("presentation") == "sequential")
        response = self.data["trials"][index]["response"]
        request = response["provenance"]["request"]
        request["recordings"][0]["segments"][1]["start_frame"] -= 1
        response["request_hash"] = digest(request)
        report = self.audit()
        self.assertTrue(report["trials"][index]["checks"]["request_hash"])
        self.assertFalse(report["trials"][index]["checks"]["recording_manifests_and_segment_ranges"])

    def test_prepared_recorded_frame_or_format_tampering(self):
        for field, value in (("frames", 15008), ("sample_format", "u16le"), ("channels", 2),
                             ("channels", True)):
            with self.subTest(field=field):
                prepared = copy.deepcopy(self.data["prepared"])
                prepared["candidates"]["A"][field] = value
                (self.directory / "prepared.json").write_text(json.dumps(prepared))
                self.assert_fails("prepared_pcm_matches_manifests", global_check=True)

    def test_response_id_usage_and_socket_receipts(self):
        original = copy.deepcopy(self.data)
        for mutation, check in (("id", "one_response_created_and_done"),
                                ("usage", "final_response_and_usage_match_saved_receipt"),
                                ("socket", "socket_closure_recorded"),
                                ("status", "one_response_created_and_done")):
            with self.subTest(mutation=mutation):
                self.data = copy.deepcopy(original)
                if mutation == "id":
                    self.event("response.created")["response"]["id"] = "other-response"
                elif mutation == "usage":
                    self.data["trials"][0]["response"]["usage"] = {"total_tokens": 28}
                elif mutation == "socket":
                    self.data["trials"][0]["response"]["provenance"]["socket_closed"] = False
                else:
                    self.event("response.done")["response"]["status"] = "incomplete"
                self.assert_fails(check)

    def test_missing_or_duplicate_response_events(self):
        original = copy.deepcopy(self.data)
        for kind in ("response.created", "response.done"):
            for change in ("missing", "duplicate"):
                with self.subTest(kind=kind, change=change):
                    self.data = copy.deepcopy(original)
                    events = self.events()
                    index = next(i for i, e in enumerate(events) if e["event"]["type"] == kind)
                    if change == "missing":
                        del events[index]
                    else:
                        events.insert(index, copy.deepcopy(events[index]))
                    self.assert_fails("one_response_created_and_done")

    def test_syntactic_final_inspection_never_changes_original_feedback(self):
        response = self.data["trials"][0]["response"]
        events = self.events()
        final = copy.deepcopy(response["provenance"]["response"])
        old_item = final["output"][0]
        commentary = message("Commentary, not JSON.", "commentary", old_item["id"])
        answer = message('{"syntax_only":true}', identifier="separate-final")
        final["output"] = [commentary, answer]
        for entry in events:
            event = entry["event"]
            if event["type"] in ("conversation.item.added", "conversation.item.done"):
                if event["item"]["id"] == old_item["id"]:
                    event["item"]["phase"] = "commentary"
                    if event["type"] == "conversation.item.done":
                        event["item"] = commentary
        response["provenance"]["response"] = final
        self.event("response.done")["response"] = copy.deepcopy(final)
        response["raw_text"] = "Commentary, not JSON." + '{"syntax_only":true}'
        for kind, item in (("conversation.item.added", {**answer, "status": "in_progress", "content": []}),
                           ("conversation.item.done", answer)):
            events.insert(-1, {"direction": "server", "elapsed_seconds": 0,
                               "event": {"type": kind, "event_id": kind + "-final", "item": item,
                                         "previous_item_id": commentary["id"]}})
        for i, entry in enumerate(events):
            entry["elapsed_seconds"] = i / 100
        before = copy.deepcopy(self.data)
        report = self.audit()
        self.assertTrue(report["client_receipt_consistent"], report["trials"][0]["checks"])
        self.assertEqual(report["counts"]["isolated_strict_json_objects"], 1)
        self.assertEqual(report["counts"]["original_feedback_valid"], 0)
        self.assertTrue(report["trials"][0]["phase_concatenation_observed"])
        self.assertFalse(report["trials"][0]["original_feedback_valid"])
        self.assertEqual(self.data, before)

    def test_sessions_and_conversations_must_be_independent(self):
        events = self.events(1)
        for entry in events:
            if entry["event"]["type"] in ("session.created", "session.updated"):
                entry["event"]["session"]["id"] = "session-0"
        self.assert_fails("distinct_sessions_and_conversations", global_check=True)
        self.data, self.protocol, _ = synthetic_run(self.directory)
        for kind in ("response.created", "response.done"):
            self.event(kind, trial=1)["response"]["conversation_id"] = "conversation-0"
        self.data["trials"][1]["response"]["provenance"]["response"]["conversation_id"] = "conversation-0"
        self.assert_fails("distinct_sessions_and_conversations", global_check=True)

    def test_portable_report_contains_no_text_paths_or_extra_fields(self):
        self.data["private_extra"] = {"path": str(self.directory), "api_key": "secret-sentinel"}
        report = self.audit()
        encoded = json.dumps(report, allow_nan=False)
        self.assertNotIn(str(self.directory), encoded)
        self.assertNotIn("secret-sentinel", encoded)
        self.assertNotIn(self.data["system_prompts"]["observe"], encoded)
        self.assertNotIn('"raw_text"', encoded)
        self.assertNotIn('"audio"', encoded)

    def test_malformed_structure_is_actionable_and_sanitized(self):
        with self.assertRaises(AuditInputError) as caught:
            audit_run({"trials": []}, self.protocol, self.directory)
        self.assertEqual(caught.exception.code, "invalid_structure")
        self.assertNotIn(str(self.directory), str(caught.exception))

    def test_prepared_wav_format_length_and_truncation_bounds(self):
        path = self.directory / "candidate-A.wav"
        for kwargs in ({"channels": 2}, {"rate": 48000}, {"width": 1}):
            with self.subTest(kwargs=kwargs):
                write_wav(path, self.pcms["A"], **kwargs)
                with self.assertRaisesRegex(AuditInputError, "mono PCM16"):
                    self.audit()
        write_wav(path, bytes(24000 * 2 * 16 + 2))
        with self.assertRaises(AuditInputError):
            self.audit()
        write_wav(path, self.pcms["A"])
        path.write_bytes(path.read_bytes()[:-2])
        with self.assertRaises(AuditInputError):
            self.audit()
        # A corrupt unknown chunk can make stdlib wave raise RuntimeError, not wave.Error.
        path.write_bytes(b"RIFF" + struct.pack("<I", 12) + b"WAVEJUNK" + struct.pack("<I", 0xffffffff))
        with self.assertRaises(AuditInputError) as caught:
            self.audit()
        self.assertEqual(caught.exception.code, "invalid_prepared_audio")

    def test_json_bounded_strict_reader(self):
        path = self.directory / "input.json"
        for contents in ('{"a":1,"a":2}', '{"a":NaN}', '{"a":1e999}', '[' * 66 + '0' + ']' * 66,
                         ' ' * (8 * 1024 * 1024 + 1), '\xff'):
            with self.subTest(prefix=contents[:20]):
                path.write_bytes(contents.encode("latin1"))
                with self.assertRaises(AuditInputError):
                    load_audit_json(path)

    def test_cli_report_new_output_and_sanitized_errors(self):
        script = Path(__file__).resolve().parents[1] / "scripts/audit_realtime.py"
        results = self.directory / "results.json"
        protocol = self.directory / "protocol.json"
        results.write_text(json.dumps(self.data))
        protocol.write_text(json.dumps(self.protocol))
        args = [sys.executable, str(script), "--results", str(results), "--protocol", str(protocol),
                "--prepared-dir", str(self.directory)]
        output = self.directory / "report.json"
        run = subprocess.run([*args, "--output", str(output)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout), json.loads(output.read_text()))
        self.assertEqual(run.stderr, "")
        original = results.read_bytes()
        run = subprocess.run([*args, "--output", str(results)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 2)
        self.assertEqual(results.read_bytes(), original)
        self.assertEqual(json.loads(run.stdout)["error"]["code"], "output_not_created")
        run = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 2)
        self.assertEqual(json.loads(run.stdout)["error"]["code"], "invalid_arguments")
        protocol.unlink()
        run = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(run.returncode, 2)
        self.assertNotIn(str(self.directory), run.stdout)
        self.assertEqual(json.loads(run.stdout)["error"]["code"], "unreadable_json")


class PhaseTests(unittest.TestCase):
    def inspect(self, *items):
        return inspect_final_answer({"status": "completed", "output": list(items)})

    def test_commentary_separate_from_exact_final_text(self):
        result = self.inspect(message("Thinking aloud.", "commentary"), message('{"x":1}'))
        self.assertTrue(result["selection_valid"])
        self.assertTrue(result["strict_json_object"])
        self.assertEqual(result["commentary_items"], 1)
        self.assertEqual(result["final_text_digest"], digest('{"x":1}'))
        self.assertEqual(result["commentary_text_digests"], [digest("Thinking aloud.")])
        self.assertNotIn("Thinking aloud.", json.dumps(result))

    def test_unknown_ambiguous_commentary_only_and_mixed_phases_rejected(self):
        for items in ((message("{}", "analysis"),), (message(), message()),
                      (message("{}", "commentary"),), (message(), message("{}", None)),
                      (message("{}", None), message("{}", None))):
            with self.subTest(items=items):
                self.assertFalse(self.inspect(*items)["selection_valid"])
        item = message()
        item["phase"] = None
        self.assertEqual(self.inspect(item)["reason"], "unknown_phase")

    def test_one_legacy_unphased_completed_message(self):
        result = self.inspect(message('{"legacy":true}', None))
        self.assertTrue(result["strict_json_object"])
        self.assertEqual(result["selection"], "legacy_single_unphased")

    def test_never_strip_or_repair_formatting(self):
        for text in ('```json\n{}\n```', '({})', '>{}', '{}.', 'Here: {}', '{bad}', '{"x":1,}', ''):
            with self.subTest(text=text):
                result = self.inspect(message(text))
                self.assertTrue(result["selection_valid"])
                self.assertFalse(result["strict_json_object"])
                self.assertEqual(result["final_text_digest"], digest(text))

    def test_finite_object_only_without_new_task_contract(self):
        for text in ('{"x":NaN}', '{"x":Infinity}', '{"x":[1e999]}', '{"x":1,"x":2}',
                     '[]', 'null', '1', '"text"'):
            with self.subTest(text=text):
                self.assertFalse(self.inspect(message(text))["strict_json_object"])
        self.assertTrue(self.inspect(message(' {"arbitrary":[null,false,1.5]} '))["strict_json_object"])

    def test_nontext_malformed_unexpected_role_and_incomplete_rejected(self):
        for field, value in (("role", "user"), ("status", "in_progress"), ("type", "function_call"),
                             ("content", [{"type": "output_audio", "audio": "not-audio"}]),
                             ("content", [{"type": "output_text", "text": 1}]),
                             ("content", []), ("content", None)):
            with self.subTest(field=field, value=value):
                item = message()
                item[field] = value
                self.assertFalse(self.inspect(item)["selection_valid"])
        self.assertFalse(inspect_final_answer({"status": "in_progress", "output": [message()]})["selection_valid"])
        self.assertFalse(self.inspect()["selection_valid"])
        self.assertFalse(inspect_final_answer(None)["selection_valid"])

    def test_text_parts_preserve_order(self):
        item = message()
        item["content"] = [{"type": "output_text", "text": '{"x":'},
                           {"type": "output_text", "text": '2}'}]
        result = self.inspect(item)
        self.assertTrue(result["strict_json_object"])
        self.assertEqual(result["final_text_digest"], digest('{"x":2}'))


if __name__ == "__main__":
    unittest.main()
