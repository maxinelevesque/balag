"""Versioned plain-text positive controls, isolated from historical listeners/gates."""
import base64
import hashlib
import io
import json
import math
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

from .errors import BalagError
from .listener_audit import inspect_final_answer, load_audit_json
from .listeners import INPUT_USD, OUTPUT_USD, _update, budget_status
from .project import digest
from .realtime_listener import (CHUNK_BYTES, _Exchange, _Stop, _manifest,
                                _pcm_from_wav, _safe, _transport_factory, _usage_cost)

VERSION = "positive-audio-core-v1"
CHAT_URL = "https://api.openai.com/v1/chat/completions"
MAX_BODY = 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open_chat(request, timeout):
    return urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout)


def _reject_constant(_value):
    raise ValueError("nonfinite JSON")


def write_private(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".positive-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(value, output, indent=2, allow_nan=False)
            output.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def words(text):
    return re.findall(r"[a-z]+(?:'[a-z]+)?", text.casefold())


def wav_container(pcm):
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return output.getvalue()


def _source_identity():
    paths = {"control_code": Path(__file__), "phase_helper": Path(__file__).with_name("listener_audit.py"),
             "transport_helpers": Path(__file__).with_name("realtime_listener.py"),
             "ledger_helpers": Path(__file__).with_name("listeners.py"),
             "runner": Path(__file__).resolve().parents[2] / "scripts/positive_controls.py"}
    return {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in paths.items()}


def build_plan(protocol, directory):
    """No key, sockets, subprocesses, numerical imports, or ledger writes."""
    if (protocol.get("version") != VERSION or protocol.get("call_limit") != 4
            or protocol.get("output_tokens") != 256 or protocol.get("timeout_seconds") != 60
            or protocol.get("retrieval_timeout_seconds") != 5
            or protocol.get("maximum_additional_accounted_usd") != 1
            or protocol.get("shared_total_limit_usd") != 5):
        raise BalagError("Positive-control protocol/version mismatch. No calls made.")
    expected = [("chat", "speech", "gpt-audio-1.5"), ("realtime", "speech", "gpt-realtime-2.1"),
                ("chat", "silence", "gpt-audio-1.5"), ("realtime", "silence", "gpt-realtime-2.1")]
    if [(c["route"], c["input"], c["model"]) for c in protocol["cases"]] != expected:
        raise BalagError("Positive-control case order/model mismatch. No calls made.")
    expected_chat = {"modalities": ["text"], "max_completion_tokens": 256, "store": False,
                     "n": 1, "stream": False, "tools": [], "tool_choice": "none"}
    expected_realtime = {"output_modalities": ["text"], "max_output_tokens": 256,
        "reasoning": {"effort": "low"}, "truncation": "disabled", "tools": [], "tool_choice": "none",
        "audio": {"input": {"format": {"type": "audio/pcm", "rate": 24000},
                            "turn_detection": None, "noise_reduction": None, "transcription": None}}}
    if protocol["chat_settings"] != expected_chat or protocol["realtime_settings"] != expected_realtime:
        raise BalagError("Positive-control fixed route settings differ. No calls made.")
    directory = Path(directory)
    preparation = load_audit_json(directory / "preparation.json")
    expected_words = preparation.get("expected_spoken_words")
    if (not isinstance(expected_words, list) or not expected_words
            or not all(isinstance(w, str) and words(w) == [w] for w in expected_words)):
        raise BalagError("Private expected speech words are absent/invalid. No calls made.")
    inputs, pcms = {}, {}
    for label in ("speech", "silence"):
        path = directory / f"{label}.wav"
        if path.stat().st_size > MAX_BODY:
            raise BalagError("Control WAV exceeds its fixed size. No calls made.")
        data = path.read_bytes()
        pcm = _pcm_from_wav(data)
        manifest = _manifest(pcm)
        original = preparation["inputs"][label]
        declared = protocol["inputs"][label]
        if (manifest["frames"] != 48000 or manifest["pcm_sha256"] != declared["pcm_sha256"]
                or manifest["pcm_sha256"] != original["pcm_sha256"]
                or hashlib.sha256(data).hexdigest() != declared["source_wav_sha256"]
                or hashlib.sha256(data).hexdigest() != original["wav_sha256"]):
            raise BalagError("Control source/PCM hashes differ from the fixed plan. No calls made.")
        if label == "silence" and any(pcm):
            raise BalagError("The silence control must be digital zero. No calls made.")
        inputs[label] = {**manifest, "source_wav_sha256": declared["source_wav_sha256"],
                         "chat_wav_sha256": hashlib.sha256(wav_container(pcm)).hexdigest()}
        pcms[label] = pcm
    reserve = round((2000 + len((protocol["instruction"] + protocol["question"]).encode())
                     + 2048) * INPUT_USD + 256 * OUTPUT_USD, 9)
    identity = {"version": VERSION, "protocol": protocol, "inputs": inputs,
                "implementation_sha256": _source_identity(),
                "private_expected_words_hash": digest(expected_words),
                "reservation_per_request_usd": reserve, "total_reservation_usd": round(4 * reserve, 9)}
    plan_hash = digest(identity)
    cases = [{**case, "request_hash": digest({"version": VERSION, "plan_hash": plan_hash,
                                               "case": case, "input": inputs[case["input"]]})}
             for case in protocol["cases"]]
    return {**identity, "plan_hash": plan_hash, "cases": cases}, pcms, expected_words


def preflight(plan, state=None):
    state = budget_status() if state is None else state
    values = [state["limit_usd"], state["accounted_upper_usd"],
              *(c["accounted_upper_usd"] for c in state["calls"])]
    if any(isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v)
           or v < 0 for v in values):
        raise BalagError("Invalid shared budget accounting. No calls made.")
    spent = sum(c["accounted_upper_usd"] for c in state["calls"])
    if abs(spent - state["accounted_upper_usd"]) > 1e-9:
        raise BalagError("Shared budget totals disagree. No calls made.")
    reserved = plan["total_reservation_usd"]
    available = min(state["limit_usd"], 5) - spent
    attempted = any(c.get("scope_id") == plan["plan_hash"] for c in state["calls"])
    return {"plan_hash": plan["plan_hash"], "limit_usd": state["limit_usd"],
            "accounted_upper_usd": round(spent, 9), "ledger_call_count": len(state["calls"]),
            "total_block_reservation_usd": reserved,
            "accounted_plus_block_usd": round(spent + reserved, 9),
            "scope_limit_usd": 1, "full_block_fits": reserved <= 1 and reserved <= available,
            "already_reserved_or_attempted": attempted,
            "budget_allows_new_block": not attempted and reserved <= 1 and reserved <= available}


def validate_qa(qa, plan, expected_words):
    if (qa.get("plan_hash") != plan["plan_hash"]
            or qa.get("speech_pcm_sha256") != plan["inputs"]["speech"]["pcm_sha256"]
            or qa.get("root_execution_authorized") is not True
            or not isinstance(qa.get("human_confirmation_date"), str)
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", qa["human_confirmation_date"])
            or not isinstance(qa.get("human_transcription"), str)
            or words(qa["human_transcription"]) != expected_words):
        raise BalagError("Matching human speech QA/root authorization is pending or mismatched. No calls made.")


def _reserve_block(plan):
    def claim(state):
        check = preflight(plan, state)
        ids = {case["request_hash"] for case in plan["cases"]}
        if check["already_reserved_or_attempted"] or any(c["id"] in ids for c in state["calls"]):
            raise BalagError("This positive-control block is already reserved/attempted; no retry or replay.")
        if not check["full_block_fits"]:
            raise BalagError("The complete four-request block cannot fit both budget caps. No calls made.")
        for case in plan["cases"]:
            state["calls"].append({"id": case["request_hash"], "model": case["model"],
                "scope_id": plan["plan_hash"], "scope_limit_usd": 1, "transport": VERSION,
                "timestamp": time.time(), "status": "reserved", "attempted": False,
                "accounted_upper_usd": plan["reservation_per_request_usd"]})
        state["accounted_upper_usd"] = sum(c["accounted_upper_usd"] for c in state["calls"])
        return check
    return _update(claim)


def _ledger_case(case, callback):
    def update(state):
        call = next(c for c in state["calls"] if c["id"] == case["request_hash"])
        callback(call)
        state["accounted_upper_usd"] = sum(c["accounted_upper_usd"] for c in state["calls"])
    _update(update)


def inspect_text(final):
    inspection = inspect_final_answer(final)
    selected = None
    if inspection["selection_valid"]:
        output = final["output"]
        item = (next(i for i in output if i.get("phase") == "final_answer")
                if inspection["selection"] == "explicit_final_answer" else output[0])
        selected = "".join(part["text"] for part in item["content"])
    return {"inspection": inspection, "selected_final_text": selected,
            "nonempty_selected_text": bool(selected and selected.strip())}


def _session(protocol):
    return {"type": "realtime", "instructions": protocol["instruction"],
            **protocol["realtime_settings"]}


def _validate_settings(session, config):
    if session.get("model") != "gpt-realtime-2.1":
        raise _Stop("session_model_mismatch")
    for name, value in config.items():
        if name == "audio":
            if session.get("audio", {}).get("input") != value["input"]:
                raise _Stop("session_audio_config_mismatch")
        elif session.get(name) != value:
            raise _Stop("session_config_mismatch")


def _validate_input(event, identifier, parent, content):
    item = event.get("item", {})
    if (event.get("previous_item_id", "missing") != parent or item.get("id") != identifier
            or item.get("type") != "message" or item.get("role") != "user"
            or item.get("status") != "completed" or item.get("content") != content):
        raise _Stop("input_item_or_parent_mismatch")


def _retrieve(exchange, item_id, pcm, directory, timeout):
    result = {"attempted": True, "after_completed_response": True,
              "input_pcm": _manifest(pcm), "server_waveform_verified": False,
              "verification_scope": "Retrieved item representation only; not internal model features/perception"}
    exchange.deadline = exchange.clock() + timeout
    try:
        exchange.send({"type": "conversation.item.retrieve", "item_id": item_id})
        event = exchange.wait("conversation.item.retrieved")
        item = event.get("item", {})
        content = item.get("content", [])
        if (item.get("id") != item_id or item.get("type") != "message"
                or item.get("role") != "user" or item.get("status") != "completed"
                or len(content) != 1 or content[0].get("type") != "input_audio"):
            return {**result, "status": "invalid_retrieved_item"}
        audio = content[0].get("audio")
        if not isinstance(audio, str) or not audio:
            return {**result, "status": "audio_absent"}
        blob = base64.b64decode(audio, validate=True)
        if not blob or len(blob) > MAX_BODY:
            return {**result, "status": "invalid_audio_size"}
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(directory / "retrieved-audio.bin", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(blob)
        result.update(status="received_audio", returned_bytes=len(blob),
                      returned_bytes_sha256=hashlib.sha256(blob).hexdigest())
        if blob.startswith(b"RIFF"):
            with wave.open(io.BytesIO(blob)) as wav:
                rate, channels, width, frames = (wav.getframerate(), wav.getnchannels(),
                                                 wav.getsampwidth(), wav.getnframes())
                result["returned_format"] = {"container": "wav", "sample_rate": rate,
                    "channels": channels, "sample_width_bytes": width, "compression": wav.getcomptype(),
                    "frames": frames, "samples": frames * channels, "basis": "returned WAV header"}
            if (rate, channels, width) != (24000, 1, 2):
                return {**result, "status": "returned_wav_format_differs"}
            returned = _pcm_from_wav(blob)
            basis = "returned WAV header; mono PCM16 at 24 kHz"
        else:
            if len(blob) % 2:
                return {**result, "status": "odd_raw_audio_length"}
            returned = blob
            basis = "session input audio/pcm, 24 kHz mono s16le; no returned container header"
            result["returned_format"] = {"container": "raw", "sample_rate": 24000,
                "channels": 1, "sample_width_bytes": 2, "frames": len(blob) // 2,
                "samples": len(blob) // 2, "basis": basis}
        result.update(returned_pcm=_manifest(returned), format_basis=basis,
                      same_pcm_as_input=returned == pcm, server_waveform_verified=returned == pcm)
        fd = os.open(directory / "retrieved-audio.wav", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(wav_container(returned))
        return result
    except _Stop as error:
        return {**result, "status": "retrieval_" + str(error)}
    except KeyboardInterrupt:
        return {**result, "status": "retrieval_cancelled", "user_cancelled": True}
    except Exception:
        return {**result, "status": "retrieval_decode_transport_or_local_save_error"}


def realtime_case(protocol, pcm, key, factory, directory, clock=time.monotonic):
    transport = exchange = None
    failure = None
    auxiliary = {"attempted": False, "status": "core_response_not_completed"}
    closed = False
    completed_final = None
    start = clock()
    try:
        transport = factory(key, 5)
        exchange = _Exchange(transport, key, protocol["timeout_seconds"] - (clock() - start), None, clock)
        exchange.wait("session.created")
        config = _session(protocol)
        exchange.send({"type": "session.update", "session": config})
        _validate_settings(exchange.wait("session.updated")["session"], config)
        question_id = "input_question"
        content = [{"type": "input_text", "text": protocol["question"]}]
        exchange.send({"type": "conversation.item.create", "item": {
            "id": question_id, "type": "message", "role": "user", "content": content}})
        for kind in ("conversation.item.added", "conversation.item.done"):
            _validate_input(exchange.wait(kind, question_id), question_id, None, content)
        exchange.send({"type": "input_audio_buffer.clear"})
        exchange.wait("input_audio_buffer.cleared")
        for offset in range(0, len(pcm), CHUNK_BYTES):
            exchange.send({"type": "input_audio_buffer.append",
                           "audio": base64.b64encode(pcm[offset:offset+CHUNK_BYTES]).decode()})
        exchange.send({"type": "input_audio_buffer.commit"})
        ack = exchange.wait("input_audio_buffer.committed")
        item_id = ack.get("item_id")
        if (not isinstance(item_id, str) or not item_id or item_id == question_id
                or ack.get("previous_item_id") != question_id):
            raise _Stop("commit_parent_or_id_mismatch")
        for kind in ("conversation.item.added", "conversation.item.done"):
            _validate_input(exchange.wait(kind, item_id), item_id, question_id,
                            [{"type": "input_audio", "transcript": None}])
        exchange.send({"type": "response.create", "response": {
            "output_modalities": ["text"], "max_output_tokens": protocol["output_tokens"]}})
        final = exchange.wait("response.done")["response"]
        if final.get("status") != "completed":
            raise _Stop("noncompleted_response")
        completed_final = final
        auxiliary = _retrieve(exchange, item_id, pcm, directory, protocol["retrieval_timeout_seconds"])
        if auxiliary["status"] in ("retrieval_multiple_responses", "retrieval_unexpected_audio_or_transcription"):
            failure = "post_response_core_anomaly"
    except _Stop as error:
        failure = str(error)
    except KeyboardInterrupt:
        failure = "user_cancelled"
    except Exception:
        failure = "transport_error"
    finally:
        if exchange is not None and failure:
            exchange.cancel()
        if transport is not None:
            try:
                transport.close()
                closed = True
            except (Exception, KeyboardInterrupt):
                failure = failure or "socket_close_error"
    final = completed_final or (exchange.final if exchange else None)
    return {"core_error": failure, "response_final": _safe(final, key),
            "usage": _safe(final.get("usage") if final else None, key),
            "text": inspect_text(final or {}), "retrieval": auxiliary,
            "events": exchange.trace if exchange else [], "socket_closed": closed,
            "implementation": getattr(transport, "implementation", None),
            "elapsed_seconds": clock() - start}


def chat_case(protocol, pcm, key, opener=_open_chat):
    payload = {"model": "gpt-audio-1.5", **protocol["chat_settings"], "messages": [
        {"role": "system", "content": protocol["instruction"]}, {"role": "user", "content": [
            {"type": "text", "text": protocol["question"]},
            {"type": "input_audio", "input_audio": {"format": "wav",
                "data": base64.b64encode(wav_container(pcm)).decode()}}]}]}
    request = urllib.request.Request(CHAT_URL, data=json.dumps(payload).encode(), headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "balag/0.1"})
    raw = None
    body_hash = None
    failure = None
    final = {"status": "failed", "output": []}
    start = time.monotonic()
    try:
        with opener(request, timeout=protocol["timeout_seconds"]) as response:
            body = response.read(MAX_BODY + 1)
        body_hash = hashlib.sha256(body).hexdigest()
        if len(body) > MAX_BODY:
            raise _Stop("response_too_large")
        raw = json.loads(body, parse_constant=_reject_constant)
        choices = raw.get("choices", [])
        if len(choices) != 1 or raw.get("model", "").split("-202")[0] != "gpt-audio-1.5":
            raise _Stop("chat_model_or_choice_mismatch")
        choice = choices[0]
        if choice.get("finish_reason") != "stop":
            raise _Stop("noncompleted_response")
        message = choice.get("message", {})
        if message.get("tool_calls") or message.get("function_call") or message.get("audio"):
            raise _Stop("unexpected_tool_or_audio_output")
        item = {"type": "message", "role": message.get("role"), "status": "completed",
                "content": [{"type": "output_text", "text": message.get("content")}],
                **({"phase": message["phase"]} if "phase" in message else {})}
        final = {"status": "completed", "output": [item]}
    except _Stop as error:
        failure = str(error)
    except urllib.error.HTTPError as error:
        failure = f"http_{error.code}"
        try:
            body = error.read(MAX_BODY + 1)
            body_hash = hashlib.sha256(body).hexdigest()
            parsed = json.loads(body, parse_constant=_reject_constant) if len(body) <= MAX_BODY else {}
            error_fields = parsed.get("error", {})
            raw = {"http_status": error.code, "error_response_hash": body_hash,
                   "error": {k: error_fields[k] for k in ("code", "type", "param") if k in error_fields}}
        except Exception:
            pass
    except KeyboardInterrupt:
        failure = "user_cancelled"
    except Exception:
        failure = "transport_or_invalid_response"
    usage = raw.get("usage") if isinstance(raw, dict) else None
    mapped = ({"input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
               **({"total_tokens": usage["total_tokens"]} if "total_tokens" in usage else {})}
              if isinstance(usage, dict) else None)
    return {"core_error": failure, "raw_response": _safe(raw, key), "response_body_sha256": body_hash,
            "request": {"model": payload["model"], **protocol["chat_settings"],
                        "instruction": protocol["instruction"], "question": protocol["question"],
                        "input_pcm": _manifest(pcm), "wav_sha256": hashlib.sha256(wav_container(pcm)).hexdigest()},
            "response_final": _safe(final, key), "usage": _safe(usage, key),
            "accounting_usage": mapped, "text": inspect_text(final),
            "elapsed_seconds": time.monotonic() - start}


def execute_block(plan, pcms, expected_words, qa, directory, *, factory=None,
                  opener=_open_chat, realtime_runner=realtime_case, clock=time.monotonic):
    identity_keys = ("version", "protocol", "inputs", "implementation_sha256",
                     "private_expected_words_hash", "reservation_per_request_usd", "total_reservation_usd")
    if (digest({k: plan[k] for k in identity_keys}) != plan["plan_hash"]
            or _source_identity() != plan["implementation_sha256"]
            or digest(expected_words) != plan["private_expected_words_hash"]):
        raise BalagError("Frozen plan/code/private reference changed. No calls made.")
    for label in ("speech", "silence"):
        if (_manifest(pcms[label])["pcm_sha256"] != plan["inputs"][label]["pcm_sha256"]
                or hashlib.sha256(wav_container(pcms[label])).hexdigest() != plan["inputs"][label]["chat_wav_sha256"]):
            raise BalagError("Frozen PCM/WAV changed before execution. No calls made.")
    validate_qa(qa, plan, expected_words)
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise BalagError("OPENAI_API_KEY is absent; use the existing private wrapper. No calls made.")
    factory = factory or _transport_factory()  # Fail before reservations if optional dependency is absent.
    directory = Path(directory)
    if (directory / "results.json").exists():
        raise BalagError("This positive-control result file already exists; no retry or replay.")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Read and reserve all four under the shared ledger lock immediately before any network call.
    before = _reserve_block(plan)
    results = {"plan_hash": plan["plan_hash"], "version": VERSION, "ledger_before": before,
               "human_qa": {"confirmed": True, "speech_pcm_sha256": qa["speech_pcm_sha256"],
                            "date": qa["human_confirmation_date"], "receipt_hash": digest(qa)},
               "trials": []}
    try:
        write_private(directory / "results.json", results)
        for case in plan["cases"]:
            def attempted(call):
                call.update(attempted=True, timestamp=time.time())
            _ledger_case(case, attempted)
            pcm = pcms[case["input"]]
            if case["route"] == "chat":
                outcome = chat_case(plan["protocol"], pcm, key, opener)
            else:
                outcome = realtime_runner(plan["protocol"], pcm, key, factory,
                                          directory / case["id"], clock)
            usage = outcome.get("accounting_usage", outcome.get("usage"))
            cost = _usage_cost(usage)
            reserve = plan["reservation_per_request_usd"]
            if outcome.get("core_error") in ("multiple_responses", "unexpected_audio_or_transcription",
                                              "post_response_core_anomaly"):
                cost = None
            if usage and isinstance(usage, dict) and outcome.get("core_error") is None and (
                    not usage.get("input_tokens") or not usage.get("output_tokens")):
                cost = None
            accounted = reserve if cost is None else cost
            final_text = outcome["text"]["selected_final_text"]
            tokens = words(final_text) if final_text is not None else None
            match = (any(tokens[i:i+len(expected_words)] == expected_words
                         for i in range(len(tokens) - len(expected_words) + 1)) if tokens is not None else None)
            trial = {"id": case["id"], "route": case["route"], "model": case["model"],
                     "input": case["input"], "request_hash": case["request_hash"],
                     "outcome": _safe(outcome, key), "cached": False,
                     "expected_tokens_contiguous_in_selected_final": match if case["input"] == "speech" else None,
                     "accounted_upper_usd": accounted, "reservation_usd": reserve,
                     "accounting_basis": "reservation retained" if cost is None else "reported totals at audio rates",
                     "reservation_overrun": accounted > reserve}
            def complete(call):
                call.update(status="failed" if outcome["core_error"] else "complete",
                            accounted_upper_usd=accounted, response=trial)
            _ledger_case(case, complete)
            results["trials"].append(trial)
            results["ledger_after"] = _snapshot(plan)
            write_private(directory / "results.json", results)
            if outcome["core_error"] or outcome.get("retrieval", {}).get("user_cancelled") or accounted > reserve:
                results["stopped"] = case["id"]
                break
        return results
    finally:
        def release(state):
            for call in state["calls"]:
                if call.get("scope_id") == plan["plan_hash"] and not call.get("attempted"):
                    call.update(status="not_attempted", accounted_upper_usd=0)
            state["accounted_upper_usd"] = sum(c["accounted_upper_usd"] for c in state["calls"])
        _update(release)
        results["ledger_after"] = _snapshot(plan)
        write_private(directory / "results.json", results)


def _snapshot(plan):
    check = preflight(plan)
    return {k: check[k] for k in ("limit_usd", "accounted_upper_usd", "ledger_call_count")}
