"""Bounded recorded-audio Gemini transport; stdlib, no environment or ledger access.

Calling ``describe`` is a network action. Its caller must first obtain separate
provider approval, validate preparation/QA, and reserve the complete experiment.
Importing this module, ``profile`` and ``reservation`` never make requests.
The optional opener is a trusted test seam: a callable (or object with ``open``)
accepting a Request and timeout, which must itself refuse redirects and retries.

Official contracts checked 2026-11-23; sources and the prospective experiment are
in docs/research/GEMINI_CONTROL_PROPOSAL.md. No live request has verified this
adapter. A completed description is neither hearing accuracy nor eligibility.
"""

import base64
import contextlib
import hashlib
import io
import json
import math
import urllib.error
import urllib.request
import wave
from decimal import Decimal

from .listener_audit import inspect_final_answer

PROVIDER = "google-gemini"
MODEL = "gemini-4-hydrogen"
TRANSPORT = "gemini-interactions-wav-v1"
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/interactions"
API_REVISION = "2026-05-20"
DOCS_CHECKED = "2026-11-23"
RATE = 24000
MAX_PCM_BYTES = RATE * 16 * 2
MAX_OUTPUT_TOKENS = 256
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_QUESTION_CHARACTERS = 4000
MAX_TIMEOUT_SECONDS = 60
INPUT_USD_PER_MILLION = Decimal("1.50")
OUTPUT_USD_PER_MILLION = Decimal("7.50")
# Deliberate planning allowance, not Google's approximate 32 audio tokens/second.
RESERVATION_AUDIO_TOKENS_PER_SECOND = 1000
RESERVATION_FRAMING_TOKENS = 2048
INSTRUCTION = (
    "Listen to the recording itself. Reply in plain text. Describe only audible sounds "
    "and transcribe any intelligible words verbatim. If there is silence or you cannot "
    "make out sounds or words, say so. Do not guess from the question."
)
QUESTION = "What sounds and words, if any, are audible in this recording?"


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("utf-8")


def _digest(value):
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _validate_output_tokens(output_tokens):
    if type(output_tokens) is not int or not 1 <= output_tokens <= MAX_OUTPUT_TOKENS:
        raise ValueError("Use an integer combined thinking/output cap from 1 through 256.")


def _validate_question(question):
    if (not isinstance(question, str) or not question.strip()
            or len(question) > MAX_QUESTION_CHARACTERS):
        raise ValueError("Use a nonempty question of at most 4000 characters.")
    try:
        question.encode("utf-8")
    except UnicodeError:
        raise ValueError("Use a valid UTF-8 question.") from None


def _validate_pcm_bytes(pcm_bytes):
    if (type(pcm_bytes) is not int or not 2 <= pcm_bytes <= MAX_PCM_BYTES
            or pcm_bytes % 2):
        raise ValueError("Use complete mono PCM16/24 kHz samples, at most 16 seconds.")


def profile(*, output_tokens=MAX_OUTPUT_TOKENS):
    """Return a fresh public profile without reading credentials or making calls."""
    _validate_output_tokens(output_tokens)
    return {
        "provider": PROVIDER, "model": MODEL, "transport": TRANSPORT,
        "endpoint": ENDPOINT, "api_revision": API_REVISION,
        "docs_checked": DOCS_CHECKED, "instruction": INSTRUCTION,
        "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
        "input_format": {"sample_rate": RATE, "channels": 1,
                         "sample_format": "s16le", "maximum_seconds": 16},
        "audio_container": "metadata-free PCM WAV; inline base64 audio/wav",
        "store": False, "stream": False, "background": False, "tools": [],
        "generation_config": {"max_output_tokens": output_tokens, "thinking_level": "low",
                              "thinking_summaries": "none", "tool_choice": "none"},
        "output_cap_includes_thinking": True,
        "continuation": False, "automatic_retries": 0, "redirects": False,
        "maximum_response_bytes": MAX_RESPONSE_BYTES,
        "input_usd_per_million": float(INPUT_USD_PER_MILLION),
        "output_usd_per_million": float(OUTPUT_USD_PER_MILLION),
        "output_rate_includes_thinking": True,
        "reservation_audio_tokens_per_second": RESERVATION_AUDIO_TOKENS_PER_SECOND,
        "reservation_framing_tokens": RESERVATION_FRAMING_TOKENS,
        "separate_provider_approval_required": True,
        "live_verified": False,
    }


def reservation(pcm_bytes, question, *, output_tokens=MAX_OUTPUT_TOKENS):
    """Pure cost allowance for a byte count; no token-counter or billing request.

    This intentionally overestimates documented audio tokenization and text.
    It is a local planning allowance, not a provider invoice guarantee. The caller
    retains it for unknown attempted usage and checks actual usage against it.
    """
    _validate_pcm_bytes(pcm_bytes)
    _validate_question(question)
    _validate_output_tokens(output_tokens)
    audio = (pcm_bytes * RESERVATION_AUDIO_TOKENS_PER_SECOND + 2 * RATE - 1) // (2 * RATE)
    text = len(INSTRUCTION.encode("utf-8")) + len(question.encode("utf-8"))
    tokens = audio + text + RESERVATION_FRAMING_TOKENS
    usd = (Decimal(tokens) * INPUT_USD_PER_MILLION
           + Decimal(output_tokens) * OUTPUT_USD_PER_MILLION) / Decimal(1_000_000)
    return {
        "audio_input_tokens": audio, "text_input_tokens": text,
        "framing_input_tokens": RESERVATION_FRAMING_TOKENS, "input_tokens": tokens,
        "output_tokens": output_tokens, "output_tokens_include_thinking": True,
        "input_usd_per_million": float(INPUT_USD_PER_MILLION),
        "output_usd_per_million": float(OUTPUT_USD_PER_MILLION),
        "reserved_usd": float(usd), "reserved_usd_decimal": str(usd),
        "basis": "1000 audio tokens/second, UTF-8 text bytes, 2048 framing tokens; no cache discount",
    }


def _wav(pcm):
    # Rebuild from decoded PCM only: no source filename, INFO, BEXT, iXML or tags.
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as target:
        target.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        target.writeframes(pcm)
    return buffer.getvalue()


def _request_spec(pcm, question, *, output_tokens, timeout):
    _validate_output_tokens(output_tokens)
    _validate_question(question)
    if not isinstance(pcm, bytes):
        raise ValueError("Use canonical PCM bytes.")
    _validate_pcm_bytes(len(pcm))
    if type(timeout) not in (int, float) or not 0 < timeout <= MAX_TIMEOUT_SECONDS:
        raise ValueError("Use a finite timeout above zero and at most 60 seconds.")
    public_profile = profile(output_tokens=output_tokens)
    wav = _wav(pcm)
    payload = {
        "model": MODEL, "system_instruction": INSTRUCTION,
        "input": [{"type": "text", "text": question},
                  {"type": "audio", "data": base64.b64encode(wav).decode("ascii"),
                   "mime_type": "audio/wav"}],
        "store": False, "stream": False, "background": False, "tools": [],
        "generation_config": public_profile["generation_config"],
    }
    body = _json_bytes(payload)
    wire_hash = hashlib.sha256(body).hexdigest()
    request = {
        "provider": PROVIDER, "transport": TRANSPORT, "model": MODEL,
        "endpoint": ENDPOINT, "api_revision": API_REVISION,
        "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
        "question_sha256": hashlib.sha256(question.encode()).hexdigest(),
        "pcm_sha256": hashlib.sha256(pcm).hexdigest(),
        "wav_sha256": hashlib.sha256(wav).hexdigest(),
        "bytes": len(pcm), "frames": len(pcm) // 2,
        "duration_seconds": len(pcm) / (2 * RATE), "sample_rate": RATE,
        "channels": 1, "sample_format": "s16le", "normalization": "none",
        "settings": {name: payload[name] for name in
                     ("store", "stream", "background", "tools", "generation_config")},
        "timeout_seconds": timeout, "wire_body_sha256": wire_hash,
    }
    metadata = {"request": request, "request_hash": _digest(request),
                "wire_body_sha256": wire_hash, "profile": public_profile,
                "reservation": reservation(len(pcm), question, output_tokens=output_tokens)}
    return metadata, body


def request_manifest(pcm, question, *, output_tokens=MAX_OUTPUT_TOKENS,
                     timeout=MAX_TIMEOUT_SECONDS):
    """Build exact public request identities without a key, HTTP or raw base64.

    Returns request, request_hash, wire_body_sha256, profile and reservation.
    Invalid inputs raise ValueError with a fixed message that never echoes data.
    The same private builder produces the body sent by ``describe``.
    """
    metadata, _body = _request_spec(pcm, question, output_tokens=output_tokens, timeout=timeout)
    return metadata


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the credential/audio, including same-host redirects.
        raise urllib.error.HTTPError(ENDPOINT, code, "redirect refused", {}, None)


def _default_open(request, *, timeout):
    # Explicit empty proxy configuration avoids reading environment proxy settings.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    return opener.open(request, timeout=timeout)


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def _constant(_value):
    raise ValueError("nonfinite JSON constant")


def _bounded_shape(value, depth=0):
    if depth > 32:
        raise ValueError("JSON nesting limit")
    if isinstance(value, dict):
        for item in value.values():
            _bounded_shape(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _bounded_shape(item, depth + 1)
    elif type(value) not in (str, int, float, bool, type(None)):
        raise ValueError("not JSON")
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("nonfinite number")


def _redact(value, key):
    if isinstance(value, str):
        return value.replace(key, "[REDACTED]")
    if isinstance(value, dict):
        return {name.replace(key, "[REDACTED]"): _redact(item, key)
                for name, item in value.items()}
    if isinstance(value, list):
        return [_redact(item, key) for item in value]
    return value


def _modality_counts(value, limit, allowed):
    if not isinstance(value, list) or len(value) > len(allowed):
        return False
    seen = set()
    total = 0
    for item in value:
        if (not isinstance(item, dict) or set(item) != {"modality", "tokens"}
                or not isinstance(item["modality"], str) or item["modality"] not in allowed
                or item["modality"] in seen or type(item["tokens"]) is not int
                or not 0 <= item["tokens"] <= limit):
            return False
        seen.add(item["modality"])
        total += item["tokens"]
    return total <= limit


def _usage(value):
    """Normalize the pinned schema, adding separately reported thoughts once."""
    allowed = {
        "total_input_tokens", "initial_input_tokens", "input_tokens_by_modality",
        "total_cached_tokens", "cached_tokens_by_modality", "total_output_tokens",
        "output_tokens_by_modality", "total_tool_use_tokens", "tool_use_tokens_by_modality",
        "total_thought_tokens", "total_tokens", "grounding_tool_count",
    }
    required = ("total_input_tokens", "total_output_tokens", "total_thought_tokens", "total_tokens")
    if not isinstance(value, dict) or set(value) - allowed:
        return None
    if any(type(value.get(name)) is not int or not 0 <= value[name] <= 2**31
           for name in required):
        return None
    incoming, visible, thought, total = (value[name] for name in required)
    if incoming <= 0 or total != incoming + visible + thought:
        return None
    for name, limit in (("initial_input_tokens", incoming), ("total_cached_tokens", incoming),
                        ("total_tool_use_tokens", 0)):
        if name in value and (type(value[name]) is not int or not 0 <= value[name] <= limit):
            return None
    for name, limit, modalities in (
        ("input_tokens_by_modality", incoming, {"text", "audio"}),
        ("cached_tokens_by_modality", value.get("total_cached_tokens", 0), {"text", "audio"}),
        ("output_tokens_by_modality", visible, {"text"}),
        ("tool_use_tokens_by_modality", 0, {"text", "audio"}),
    ):
        if name in value and not _modality_counts(value[name], limit, modalities):
            return None
    if value.get("grounding_tool_count", []) != []:
        return None
    return {"input_tokens": incoming, "output_tokens": visible + thought,
            "total_tokens": total}


def _text_content(value):
    if (not isinstance(value, list) or not 1 <= len(value) <= 256
            or any(not isinstance(item, dict) or item.get("type") != "text"
                   or set(item) - {"type", "text", "annotations"}
                   or not isinstance(item.get("text"), str)
                   or not isinstance(item.get("annotations", []), list) for item in value)):
        raise ValueError("nontext or malformed output")
    return [{"type": "output_text", "text": item["text"]} for item in value]


def _final(raw):
    # Phase names are an explicit local mapping of distinct Gemini step types,
    # not a claim that Gemini returns the OpenAI phase field.
    steps = raw.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 256:
        raise ValueError("missing or malformed steps")
    output = []
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("malformed step")
        kind = step.get("type")
        if kind == "model_output" and set(step) <= {"type", "content"}:
            content = _text_content(step.get("content"))
            phase = "final_answer"
        elif kind == "thought" and set(step) <= {"type", "signature", "summary"}:
            if "signature" in step and not isinstance(step["signature"], str):
                raise ValueError("malformed thought signature")
            if step.get("summary", []) == []:
                continue
            content = _text_content(step["summary"])
            phase = "commentary"
        else:
            raise ValueError("unexpected step or tool")
        output.append({"type": "message", "role": "assistant", "status": "completed",
                       "phase": phase, "content": content})
    return {"status": "completed", "output": output}


def describe(pcm, question, *, key, opener=None, output_tokens=MAX_OUTPUT_TOKENS,
             timeout=MAX_TIMEOUT_SECONDS):
    """Send at most one fresh, synchronous, inline WAV request; never retry.

    ``pcm`` must already be canonical mono PCM16/24 kHz. No audio is prepared,
    transformed or read from disk here. Fixed error codes never include request
    bodies, credentials, URLs supplied by a server, or exception strings.
    ``text`` preserves the selected final verbatim; thought summaries are kept
    separately. Raw JSON is retained except exact credential echoes are redacted
    and treated as an error. Caller owns private storage, budgets and approval.
    """
    result = {
        "provider": PROVIDER, "model": MODEL, "transport": TRANSPORT,
        "core_error": None, "attempted": False, "raw_response": None,
        "response_final": None, "text": None, "usage": None, "original_usage": None,
        "final_answer_inspection": {"selection_valid": False, "reason": "no_response"},
        "request": None, "request_hash": None, "wire_body_sha256": None,
        "profile": None, "reservation": None, "http_status": None,
        "raw_response_sha256": None,
    }
    try:
        metadata, body = _request_spec(pcm, question, output_tokens=output_tokens, timeout=timeout)
        result.update(metadata)
        if (not isinstance(key, str) or not 16 <= len(key) <= 256
                or any(not 33 <= ord(char) <= 126 for char in key)):
            result["core_error"] = "invalid_key"
            return result
        if key in question or key in INSTRUCTION:
            result["core_error"] = "credential_in_prompt"
            return result
        if opener is not None and not callable(opener) and not callable(getattr(opener, "open", None)):
            raise ValueError("invalid opener")
        req = urllib.request.Request(ENDPOINT, data=body, method="POST", headers={
            "x-goog-api-key": key, "Content-Type": "application/json",
            "Accept": "application/json", "Api-Revision": API_REVISION,
            "User-Agent": "balag/0.1",
        })
    except (ValueError, TypeError, UnicodeError, OverflowError):
        result["core_error"] = "invalid_request"
        return result

    open_request = _default_open if opener is None else (opener if callable(opener) else opener.open)
    result["attempted"] = True
    try:
        with open_request(req, timeout=timeout) as response:
            status = response.getcode()
            result["http_status"] = status if type(status) is int else None
            if type(status) is not int or status != 200:
                result["core_error"] = ("redirect_refused" if type(status) is int
                                        and 300 <= status < 400 else "http_error")
                return result
            if response.geturl() != ENDPOINT:
                result["core_error"] = "redirect_refused"
                return result
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                result["core_error"] = "unexpected_content_type"
                return result
            raw_bytes = response.read(MAX_RESPONSE_BYTES + 1)
            if not isinstance(raw_bytes, bytes) or len(raw_bytes) > MAX_RESPONSE_BYTES:
                result["core_error"] = "invalid_response_size"
                return result
    except urllib.error.HTTPError as error:
        code = error.code if type(error.code) is int else None
        result["http_status"] = code
        result["core_error"] = "redirect_refused" if code is not None and 300 <= code < 400 else "http_error"
        with contextlib.suppress(Exception):
            error.close()
        return result
    except (TimeoutError, urllib.error.URLError, OSError):
        result["core_error"] = "network_error"
        return result
    except Exception:
        # Custom opener/parser errors must not expose a request or key via str(e).
        result["core_error"] = "transport_error"
        return result

    result["raw_response_sha256"] = hashlib.sha256(raw_bytes).hexdigest()
    try:
        raw = json.loads(raw_bytes.decode("utf-8"), object_pairs_hook=_pairs,
                         parse_constant=_constant)
        _bounded_shape(raw)
        if not isinstance(raw, dict):
            raise ValueError("response must be an object")
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        result["core_error"] = "malformed_response_json"
        return result
    sanitized = _redact(raw, key)
    result["raw_response"] = sanitized
    result["original_usage"] = sanitized.get("usage")
    if sanitized != raw:
        result["core_error"] = "credential_echo"
        return result
    result["usage"] = _usage(raw.get("usage"))
    if raw.get("error") is not None:
        result["core_error"] = "provider_error"
        return result
    if (raw.get("model") != MODEL or raw.get("object", "interaction") != "interaction"
            or not isinstance(raw.get("id"), str) or not 1 <= len(raw["id"]) <= 512):
        result["core_error"] = "response_identity_mismatch"
        return result
    if raw.get("status") != "completed":
        result["core_error"] = "response_not_completed"
        return result
    if (raw.get("continuation_token") or raw.get("previous_interaction_id") or raw.get("agent")
            or raw.get("tools") or any(raw.get(name, False) is not False
                                       for name in ("store", "background", "stream"))
            or ("generation_config" in raw
                and raw["generation_config"] != result["profile"]["generation_config"])):
        result["core_error"] = "unexpected_response_settings"
        return result
    try:
        result["response_final"] = _final(raw)
    except (ValueError, TypeError, KeyError):
        result["core_error"] = "unsupported_response_output"
        return result
    inspection = inspect_final_answer(result["response_final"])
    result["final_answer_inspection"] = inspection
    if not inspection["selection_valid"]:
        result["core_error"] = "ambiguous_final_answer"
        return result
    selected = next(item for item in result["response_final"]["output"]
                    if item["phase"] == "final_answer")
    result["text"] = "".join(part["text"] for part in selected["content"])
    if not result["text"].strip():
        result["core_error"] = "empty_final_answer"
    elif result["usage"] is None or raw["usage"]["total_output_tokens"] <= 0:
        result["core_error"] = "unknown_usage"
        result["usage"] = None
    elif result["usage"]["output_tokens"] > output_tokens:
        result["core_error"] = "output_cap_exceeded"
    elif result["usage"]["input_tokens"] > result["reservation"]["input_tokens"]:
        result["core_error"] = "input_allowance_exceeded"
    return result
