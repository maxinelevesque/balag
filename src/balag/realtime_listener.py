"""Bounded recorded-input Realtime listener. No microphone, worker, reconnect, or retry.

The optional websocket-client dependency is loaded only for a real connection.
All protocol, validation and accounting tests can run with the Python stdlib.
"""
import base64
import hashlib
import importlib.metadata
import io
import json
import math
import os
import tempfile
import time
import wave
from pathlib import Path
from typing import Protocol

from .errors import BalagError
from .listeners import INPUT_USD, MAX_OUTPUT, OUTPUT_USD, TASK_SYSTEMS, _update
from .project import digest
from .runtime import executable, run_audio

MODEL = "gpt-realtime-2.1"
VERSION = "realtime-pcm16-v1"
URL = f"wss://api.openai.com/v1/realtime?model={MODEL}"
RATE = 24000
CHUNK_BYTES = RATE  # Half a second, complete little-endian int16 samples.
POLL_SECONDS = 0.25
CANCEL_SECONDS = 2
MAX_EVENT_BYTES = 1024 * 1024
MAX_TRACE_BYTES = 2 * 1024 * 1024


class EventTransport(Protocol):
    """Blocking operations must respect their timeout; recv timeout is recoverable."""
    implementation: str

    def send(self, event: dict, timeout: float) -> None: ...
    def recv(self, timeout: float) -> dict: ...
    def close(self) -> None: ...


class RealtimeListenerError(BalagError):
    """Safe to display; sanitized evidence is also saved in the shared ledger."""
    def __init__(self, result):
        self.result = result
        super().__init__(f"Realtime listener failed ({result['error']}); no retry. "
                         f"{result['accounting_basis']}. Request {result['request_hash']}; "
                         "provenance saved in the budget ledger.")


class _Stop(Exception):
    pass


class _WebSocketTransport:
    def __init__(self, websocket, key, timeout):
        self.module = websocket
        self.implementation = "websocket-client/" + importlib.metadata.version("websocket-client")
        self.socket = websocket.create_connection(
            URL, timeout=timeout, header={"Authorization": "Bearer " + key,
                                         "User-Agent": "balag/0.1"},
            suppress_origin=True, redirect_limit=0)
        # websocket-client treats an un-followed redirect as connected. Refuse it.
        if self.socket.getstatus() != 101:
            self.socket.shutdown()
            raise ConnectionError("WebSocket upgrade refused")

    def send(self, event, timeout):
        self.socket.settimeout(timeout)
        try:
            self.socket.send(json.dumps(event, allow_nan=False))
        except self.module.WebSocketTimeoutException:
            raise TimeoutError from None

    def recv(self, timeout):
        self.socket.settimeout(timeout)
        try:
            message = self.socket.recv()
        except self.module.WebSocketTimeoutException:
            raise TimeoutError from None
        if not isinstance(message, str) or not message:
            raise ConnectionError("WebSocket closed or sent non-text data")
        if len(message.encode()) > MAX_EVENT_BYTES:
            raise _Stop("event_too_large")
        return json.loads(message)

    def close(self):
        try:
            self.socket.settimeout(POLL_SECONDS)
            self.socket.close(timeout=POLL_SECONDS)
        finally:
            self.socket.shutdown()


def _transport_factory():
    try:
        import websocket
    except ImportError:
        raise BalagError("Realtime needs optional websocket-client==1.9.0. "
                         "Use the bounded command in docs/research/REALTIME_TRANSPORT.md. "
                         "No API call made.") from None
    return lambda key, timeout: _WebSocketTransport(websocket, key, timeout)


def _pcm_from_wav(data):
    try:
        with wave.open(io.BytesIO(data)) as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate(),
                    source.getcomptype()) != (1, 2, RATE, "NONE"):
                raise BalagError("Realtime input must be mono PCM16 WAV at 24 kHz.")
            frames = source.getnframes()
            if not RATE // 10 <= frames <= RATE * 16:
                raise BalagError("Realtime clips must be 0.1–16 seconds each.")
            pcm = source.readframes(frames)
    except (wave.Error, EOFError):
        raise BalagError("Cannot decode the prepared Realtime WAV.") from None
    if len(pcm) != frames * 2:
        raise BalagError("Prepared Realtime WAV is truncated.")
    return pcm


def _prepare_pcm(path, normalize=False):
    # Use a separate mono conversion; never reinterpret the Chat adapter's stereo WAV.
    path = Path(path)
    if not normalize and path.suffix.lower() == ".wav" and path.stat().st_size <= 1024 * 1024:
        data = path.read_bytes()
        try:
            with wave.open(io.BytesIO(data)) as source:
                native = (source.getnchannels(), source.getsampwidth(), source.getframerate(),
                          source.getcomptype()) == (1, 2, RATE, "NONE")
        except (wave.Error, EOFError):
            native = False
        if native:
            return _pcm_from_wav(data)
    with tempfile.TemporaryDirectory(prefix="balag-realtime-") as tmp:
        output = Path(tmp) / "clip.wav"
        filters = []
        if normalize:
            from .analysis import analyze_file
            lufs = analyze_file(path)["integrated_lufs"]
            if lufs is None:
                raise BalagError("Cannot loudness-match a silent clip.")
            filters = ["-af", f"volume={-18 - lufs}dB"]
        run_audio([executable("ffmpeg"), "-v", "error", "-nostdin", "-y", "-threads", "1",
                   "-i", str(Path(path).resolve()), "-map", "0:a:0", "-vn", *filters,
                   "-t", "16.01", "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le",
                   "-map_metadata", "-1", str(output)], timeout=30)
        return _pcm_from_wav(output.read_bytes())


def _manifest(pcm):
    return {"pcm_sha256": hashlib.sha256(pcm).hexdigest(), "bytes": len(pcm),
            "frames": len(pcm) // 2, "duration_seconds": len(pcm) / (2 * RATE),
            "sample_rate": RATE, "channels": 1, "sample_format": "s16le"}


def _inputs(prepared, presentation):
    candidates = [{"label": "AB"[i], **_manifest(pcm)} for i, pcm in enumerate(prepared)]
    if len(prepared) == 2 and presentation == "sequential":
        a, b = (len(pcm) // 2 for pcm in prepared)
        ranges = [{"label": "A", "start_frame": 0, "end_frame": a},
                  {"label": "B", "start_frame": a + RATE // 2,
                   "end_frame": a + RATE // 2 + b}]
        label = (f"One recording contains two candidates: A at 0–{a/RATE:.6f} seconds; "
                 f"B at {(a+RATE//2)/RATE:.6f}–{(a+RATE//2+b)/RATE:.6f} seconds. "
                 "The half-second silent gap is not a candidate. Tie and unknown are allowed.")
        recordings = [(b"".join((prepared[0], b"\0" * RATE, prepared[1])), label, ranges)]
    else:
        recordings = [(pcm, f"Candidate {'AB'[i]} is the audio item immediately after this "
                       "text item. Any timestamps must be relative to that candidate.",
                       [{"label": "AB"[i], "start_frame": 0, "end_frame": len(pcm) // 2}])
                      for i, pcm in enumerate(prepared)]
    return candidates, recordings


def _feedback(text, task):
    fallback = {"choice": "unknown", "observations": [], "parse_error": True}
    try:
        value = json.loads(text)
        required = {"choice", "observations", "confidence"}
        if task == "observe":
            required.add("low_pulses")
        if not isinstance(value, dict) or value.keys() != required:
            return fallback
        confidence = value["confidence"]
        if (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
                or not math.isfinite(confidence) or not 0 <= confidence <= 1):
            return fallback
        if (not isinstance(value["observations"], list)
                or not all(isinstance(item, str) for item in value["observations"])
                or value["choice"] not in ("A", "B", "tie", "unknown")):
            return fallback
        if task == "observe" and (value["choice"] != "unknown"
                                  or value["low_pulses"] not in ("yes", "no", "unknown")):
            return fallback
        return value
    except (ValueError, TypeError):
        return fallback


def _usage_cost(usage):
    # Counts include cached tokens; never subtract cache or use the cheaper text price.
    if not isinstance(usage, dict):
        return None
    counts = [usage.get("input_tokens"), usage.get("output_tokens")]
    if any(type(n) is not int or not 0 <= n <= 2**53 for n in counts):
        return None
    if "total_tokens" in usage and (type(usage["total_tokens"]) is not int
                                    or usage["total_tokens"] != sum(counts)):
        return None
    for name, total in zip(("input_token_details", "output_token_details"), counts):
        details = usage.get(name, {})
        if not isinstance(details, dict):
            return None
        values = [details[k] for k in ("text_tokens", "audio_tokens", "image_tokens") if k in details]
        if any(type(n) is not int or n < 0 for n in values) or sum(values) > total:
            return None
        cached = details.get("cached_tokens", 0)
        if type(cached) is not int or not 0 <= cached <= total:
            return None
    return counts[0] * INPUT_USD + counts[1] * OUTPUT_USD


def _safe(value, key):
    """Preserve event structure, but no auth, raw audio, or error-message echoes."""
    if isinstance(value, dict):
        audio_delta = "audio" in str(value.get("type", ""))
        result = {}
        for name, item in value.items():
            if (name.lower() in ("authorization", "api_key", "cookie", "audio")
                    and not isinstance(item, dict)) or (name == "delta" and audio_delta):
                result[name] = {"omitted": True, "sha256": digest(item)}
            elif name == "message" and "error" in value:
                result[name] = {"omitted": True, "sha256": digest(item)}
            else:
                result[name] = _safe(item, key)
        # Error objects have type/code/message; don't persist a potentially echoed payload.
        if "message" in result and ("code" in value or str(value.get("type", "")).endswith("error")):
            result["message"] = {"omitted": True, "sha256": digest(value["message"])}
        return result
    if isinstance(value, list):
        return [_safe(item, key) for item in value]
    if isinstance(value, str):
        return value.replace(key, "[credential omitted]") if key else value
    return value


class _Exchange:
    def __init__(self, transport, key, timeout, cancelled, clock):
        self.transport, self.key, self.clock = transport, key, clock
        self.start = clock()
        self.deadline = self.start + timeout
        self.cancelled = cancelled
        self.trace = []
        self.trace_bytes = 0
        self.response_requested = False
        self.response_id = None
        self.final = None
        self.serial = 0

    def check(self):
        if self.cancelled is not None and self.cancelled.is_set():
            raise _Stop("cancelled")
        if self.clock() >= self.deadline:
            raise _Stop("timeout")

    def record(self, direction, event):
        size = len(json.dumps(event, allow_nan=False).encode())
        safe = _safe(event, self.key)
        self.trace_bytes += len(json.dumps(safe).encode())
        if size > MAX_EVENT_BYTES or self.trace_bytes > MAX_TRACE_BYTES or len(self.trace) >= 1000:
            raise _Stop("event_limit")
        self.trace.append({"direction": direction, "elapsed_seconds": self.clock() - self.start,
                           "event": safe})

    def send(self, event):
        self.check()
        self.serial += 1
        event = {"event_id": f"balag_{self.serial}", **event}
        self.record("client", event)
        self.trace[-1]["send_completed"] = False
        if event["type"] == "response.create":
            # Set before send: a failed send may still have delivered the request.
            self.response_requested = True
        self.transport.send(event, min(5, max(0.001, self.deadline - self.clock())))
        self.trace[-1]["send_completed"] = True

    def receive(self):
        while True:
            self.check()
            try:
                event = self.transport.recv(min(POLL_SECONDS, self.deadline - self.clock()))
            except TimeoutError:
                continue
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise _Stop("invalid_event")
            self.record("server", event)
            kind = event["type"]
            if kind == "error":
                raise _Stop("api_error")
            if kind.startswith("response."):
                if not self.response_requested:
                    raise _Stop("unsolicited_response")
                response = event.get("response", {})
                if not isinstance(response, dict):
                    raise _Stop("invalid_response")
                identifier = response.get("id") if kind in ("response.created", "response.done") else event.get("response_id")
                if kind in ("response.created", "response.done") and (not isinstance(identifier, str) or not identifier):
                    raise _Stop("invalid_response_id")
                if identifier:
                    if self.response_id and identifier != self.response_id:
                        raise _Stop("multiple_responses")
                    self.response_id = identifier
                if kind == "response.done":
                    self.final = response
            if kind.startswith("response.output_audio") or kind.startswith("conversation.item.input_audio_transcription"):
                raise _Stop("unexpected_audio_or_transcription")
            return event

    def wait(self, kind, item_id=None):
        while True:
            event = self.receive()
            if event["type"] == kind and (item_id is None or event.get("item", {}).get("id") == item_id):
                return event
            if event["type"] == "response.done":
                raise _Stop("early_response")

    def text_item(self, text, identifier):
        self.send({"type": "conversation.item.create", "item": {
            "id": identifier, "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": text}]}})
        self.wait("conversation.item.done", identifier)

    def cancel(self):
        if not self.response_requested or self.final is not None:
            return
        # A separate, bounded grace period collects billed partial usage if possible.
        self.deadline = self.clock() + CANCEL_SECONDS
        self.cancelled = None
        try:
            self.send({"type": "response.cancel", **({"response_id": self.response_id}
                                                      if self.response_id else {})})
            self.wait("response.done")
        except (Exception, KeyboardInterrupt):
            pass


def _validate_session(session, config):
    audio = session.get("audio", {}).get("input", {})
    expected_audio = config["audio"]["input"]
    if (session.get("model") != MODEL or session.get("output_modalities") != ["text"]
            or session.get("max_output_tokens") != MAX_OUTPUT
            or session.get("instructions") != config["instructions"]
            or session.get("reasoning") != config["reasoning"]
            or audio.get("format") != expected_audio["format"]
            or "turn_detection" not in audio or audio["turn_detection"] is not None
            or audio.get("noise_reduction") is not None or audio.get("transcription") is not None
            or session.get("tools", []) or session.get("tool_choice") != "none"
            or session.get("truncation") != "disabled"):
        raise _Stop("session_config_mismatch")


class OpenAIRealtime:
    """Implements Listener with explicit observe/compare contracts and manual turns."""
    def __init__(self, model=MODEL, *, task="observe", presentation="separate",
                 timeout=60, transport_factory=None, clock=None, budget_scope=None):
        if model != MODEL:
            raise BalagError("Only gpt-realtime-2.1 is enabled in this Realtime adapter.")
        if task not in ("observe", "compare") or presentation not in ("separate", "sequential"):
            raise BalagError("Realtime requires task observe or compare, and presentation separate or sequential.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 120:
            raise BalagError("Realtime transport timeout must be 1–120 seconds.")
        self.model, self.task, self.presentation = model, task, presentation
        self.timeout, self.factory, self.clock = timeout, transport_factory, clock or time.monotonic
        if budget_scope is not None:
            scope_id, cap = budget_scope
            if (not isinstance(scope_id, str) or not scope_id or isinstance(cap, bool)
                    or not isinstance(cap, (int, float)) or not math.isfinite(cap) or not 0 < cap <= 5):
                raise BalagError("Realtime budget scope needs a stable ID and a cap within US$5.")
        self.budget_scope = budget_scope

    def listen(self, clips, question, *, normalize=False, cancel_event=None):
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise BalagError("OPENAI_API_KEY is absent; use the private environment binding. No API call made.")
        if len(clips) != (1 if self.task == "observe" else 2):
            raise BalagError("Realtime observe requires one candidate; compare requires two candidates.")
        if not isinstance(question, str) or not question.strip() or len(question) > 4000:
            raise BalagError("Use a focused question of 1–4000 characters.")
        if cancel_event is not None and cancel_event.is_set():
            raise BalagError("Realtime request cancelled before preparation. No API call made.")
        factory = self.factory or _transport_factory()
        prepared = [_prepare_pcm(path, normalize) for path in clips]
        if any(len(pcm) % 2 or not RATE // 10 * 2 <= len(pcm) <= RATE * 16 * 2 for pcm in prepared):
            raise BalagError("Prepared audio must be complete PCM16 samples, 0.1–16 seconds each.")
        candidates, recordings = _inputs(prepared, self.presentation)
        config = {"type": "realtime", "instructions": TASK_SYSTEMS[self.task],
                  "output_modalities": ["text"], "max_output_tokens": MAX_OUTPUT,
                  "audio": {"input": {"format": {"type": "audio/pcm", "rate": RATE},
                                      "turn_detection": None, "noise_reduction": None,
                                      "transcription": None}},
                  "tools": [], "tool_choice": "none", "reasoning": {"effort": "low"},
                  "truncation": "disabled"}
        manifests = [{**_manifest(pcm), "label_text": label, "segments": segments}
                     for pcm, label, segments in recordings]
        request = {"version": VERSION, "model": MODEL, "task": self.task,
                   "presentation": self.presentation, "normalization": "-18 LUFS" if normalize else "none",
                   "session": config, "question": question, "recordings": manifests,
                   "chunk_bytes": CHUNK_BYTES}
        request_id = digest(request)
        seconds = sum(m["duration_seconds"] for m in manifests)
        text_bytes = len((config["instructions"] + question + "".join(m["label_text"] for m in manifests)).encode())
        reserve = (seconds * 1000 + text_bytes + 2048) * INPUT_USD + MAX_OUTPUT * OUTPUT_USD

        def claim(state):
            prior = next((c for c in state["calls"] if c["id"] == request_id), None)
            if prior:
                if prior["status"] == "complete":
                    return {**prior["response"], "cached": True}
                raise BalagError("This Realtime request was already attempted; no retry. "
                                 "Inspect its provenance/reservation in the shared ledger.")
            spent = sum(c["accounted_upper_usd"] for c in state["calls"])
            if spent + reserve > min(state["limit_usd"], 5):
                raise BalagError("Realtime listener budget would exceed its cap. No API call made.")
            scope = {}
            if self.budget_scope is not None:
                scope_id, cap = self.budget_scope
                calls = [c for c in state["calls"] if c.get("scope_id") == scope_id]
                cap = min([cap, *(c["scope_limit_usd"] for c in calls)])
                if sum(c["accounted_upper_usd"] for c in calls) + reserve > cap:
                    raise BalagError("Realtime diagnostic sub-budget would be exceeded. No API call made.")
                scope = {"scope_id": scope_id, "scope_limit_usd": cap}
            state["calls"].append({"id": request_id, "model": MODEL, "transport": VERSION,
                                   "timestamp": time.time(), "accounted_upper_usd": reserve,
                                   "status": "reserved", **scope})
            state["accounted_upper_usd"] = spent + reserve

        if cancel_event is not None and cancel_event.is_set():
            raise BalagError("Realtime request cancelled before reservation. No API call made.")
        prior = _update(claim)
        if prior is not None:
            return prior
        transport = exchange = None
        failure = None
        closed = False
        items = []
        start = self.clock()
        try:
            transport = factory(key, min(5, self.timeout))
            remaining = self.timeout - (self.clock() - start)
            exchange = _Exchange(transport, key, remaining, cancel_event, self.clock)
            exchange.wait("session.created")
            exchange.send({"type": "session.update", "session": config})
            _validate_session(exchange.wait("session.updated")["session"], config)
            exchange.text_item(question, "balag_question")
            for i, (pcm, label, _) in enumerate(recordings):
                exchange.text_item(label, f"balag_label_{i}")
                exchange.send({"type": "input_audio_buffer.clear"})
                exchange.wait("input_audio_buffer.cleared")
                for offset in range(0, len(pcm), CHUNK_BYTES):
                    exchange.send({"type": "input_audio_buffer.append",
                                   "audio": base64.b64encode(pcm[offset:offset+CHUNK_BYTES]).decode()})
                exchange.send({"type": "input_audio_buffer.commit"})
                item_id = exchange.wait("input_audio_buffer.committed").get("item_id")
                if not isinstance(item_id, str) or not item_id or item_id in items:
                    raise _Stop("invalid_commit_ack")
                items.append(item_id)
            exchange.send({"type": "response.create", "response": {
                "output_modalities": ["text"], "max_output_tokens": MAX_OUTPUT}})
            final = exchange.wait("response.done")["response"]
            if final.get("status") != "completed":
                status = final.get("status")
                raise _Stop("response_" + (status if status in ("failed", "cancelled", "incomplete")
                                          else "invalid_status"))
        except _Stop as error:
            failure = str(error)
        except KeyboardInterrupt:
            failure = "cancelled"
        except TimeoutError:
            failure = "timeout"
        except Exception:
            # Exceptions can contain auth headers, paths, or echoed provider bodies.
            failure = "transport_error"
        finally:
            if exchange is not None and failure:
                exchange.cancel()
            if transport is not None:
                try:
                    transport.close()
                    closed = True
                except (Exception, KeyboardInterrupt):
                    pass
        final = exchange.final if exchange is not None else None
        usage = final.get("usage") if final else None
        cost = _usage_cost(usage)
        if failure in ("multiple_responses", "unsolicited_response", "unexpected_audio_or_transcription"):
            # A terminal response cannot settle extra/unsolicited response or STT charges.
            cost = None
        text = ""
        if final:
            try:
                parts = [part for item in final.get("output", []) for part in item.get("content", [])]
                if any(part.get("type") != "output_text" for part in parts):
                    failure = failure or "unexpected_output"
                text = "".join(part["text"] for part in parts if part.get("type") == "output_text")
            except (TypeError, KeyError, AttributeError):
                failure = failure or "invalid_response"
            if final.get("status") == "completed" and not text:
                failure = failure or "empty_response"
            if final.get("status") == "completed" and (not isinstance(usage, dict) or not usage.get("input_tokens")
                                                        or not usage.get("output_tokens")):
                cost = None
        accounted = reserve if cost is None else cost
        feedback = _feedback(text, self.task)
        result = {"model": MODEL, "transport": VERSION, "request_hash": request_id,
                  "task": self.task, "presentation": self.presentation,
                  "system_prompt_hash": digest(config["instructions"]),
                  "feedback": _safe(feedback, key), "feedback_valid": not failure and "parse_error" not in feedback,
                  "raw_text": _safe(text, key), "usage": _safe(usage, key),
                  "accounted_upper_usd": accounted, "reservation_usd": reserve,
                  "accounting_basis": "reservation retained" if cost is None else "reported usage at audio rates",
                  "reservation_overrun": accounted > reserve, "cached": False,
                  "normalization": request["normalization"],
                  "status": "failed" if failure else "complete",
                  "provenance": {"request": _safe(request, key), "candidates": candidates,
                                 "audio_item_ids": items, "response": _safe(final, key),
                                 "events": exchange.trace if exchange else [], "socket_closed": closed,
                                 "implementation": getattr(transport, "implementation", None),
                                 "elapsed_seconds": self.clock() - start}}
        if failure:
            result["error"] = failure

        def finish(state):
            call = next(c for c in state["calls"] if c["id"] == request_id)
            call.update({"accounted_upper_usd": accounted, "status": result["status"],
                         "response": result})
            state["accounted_upper_usd"] = sum(c["accounted_upper_usd"] for c in state["calls"])

        _update(finish)
        if failure:
            raise RealtimeListenerError(result) from None
        return result
