"""Real audio input, blind labels, cached responses, conservative spend accounting."""
import base64
import fcntl
import hashlib
import io
import json
import math
import os
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Protocol

from .errors import BalagError
from .project import digest
from .runtime import executable, run_audio

MODEL = "gpt-audio-1.5"
# 2026-11-13 official model pricing: text $2.50/$10, audio $32/$64 per 1M.
# Charge ALL input/output tokens at audio prices, ignoring cheaper text/cache.
INPUT_USD = 32 / 1_000_000
OUTPUT_USD = 64 / 1_000_000
MAX_OUTPUT = 512
SYSTEM = ('Listen to the audio itself. Do not invent inaudible detail. Clips are labelled '
          'A and B without source metadata. Reply with JSON only: '
          '{"choice":"A|B|tie|unknown", "observations":["audible evidence, clip-relative time"], '
          '"confidence":0.0}. For a single clip choice is unknown. '
          'If uncertain, say unknown. Musical preference is subjective.')

# Preserve the original prompt/cache identities so old screens remain reproducible.
# New diagnostic tasks make candidate count independent of audio attachment count.
TASK_SYSTEMS = {
    "legacy": SYSTEM,
    "observe": (
        'Listen to one audio recording. Describe only what is audible; do not infer '
        'sounds from the question. Return JSON only: '
        '{"choice":"unknown", "low_pulses":"yes|no|unknown", '
        '"observations":["short audible description"], "confidence":0.0}. '
        'low_pulses refers to repeating low-frequency thumps or pulses in this recording. '
        'Use unknown if uncertain. There is no second candidate to compare.'
    ),
    "compare": (
        'Listen to two candidate sounds called A and B. They may be two audio '
        'attachments or two time segments in one attachment; follow the supplied '
        'candidate labels or segment boundaries. Return JSON only: '
        '{"choice":"A|B|tie|unknown", "observations":["short audible evidence"], '
        '"confidence":0.0}. Choose according to the question. Choose tie when '
        'the candidates are indistinguishable for that question, and unknown if '
        'you cannot determine an answer. Do not force a distinction. '
        'Do not invent timestamps. A single attachment may contain both candidates.'
    ),
}


class Listener(Protocol):
    def listen(self, clips: list[Path], question: str, *, normalize: bool = False) -> dict: ...


def make_listener(model=MODEL, *, task="legacy", presentation="separate") -> Listener:
    """Select a transport without changing historical Chat prompts or cache identities."""
    if model == "gpt-realtime-2.1":
        from .realtime_listener import OpenAIRealtime
        return OpenAIRealtime(model, task=task, presentation=presentation)
    return OpenAIAudio(model, task=task, presentation=presentation)


def ledger_path():
    # One cap across all projects on this machine; keys are never stored here.
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "balag/openai-budget.json"


def budget_status():
    path = ledger_path()
    if not path.exists():
        return {"limit_usd": 0, "accounted_upper_usd": 0, "calls": []}
    return json.loads(path.read_text())


def authorize_budget(limit):
    if not math.isfinite(limit) or not 0 < limit <= 5:
        raise BalagError("This build-out is authorized for at most US$5 total.")
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = budget_status()
        state["limit_usd"] = limit
        path.write_text(json.dumps(state, indent=2) + "\n")
        path.chmod(0o600)
    return state


def _update(callback):
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = budget_status()
        result = callback(state)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, indent=2) + "\n")
        temporary.chmod(0o600)
        temporary.replace(path)
        return result


def _prepare(path, normalize=False):
    with tempfile.TemporaryDirectory(prefix="balag-listen-") as tmp:
        out = Path(tmp) / "clip.wav"
        filters = []
        if normalize:
            from .analysis import analyze_file
            lufs = analyze_file(path)["integrated_lufs"]
            if lufs is None:
                raise BalagError("Cannot loudness-match a silent clip.")
            filters = ["-af", f"volume={-18 - lufs}dB"]
        run_audio([executable("ffmpeg"), "-v", "error", "-nostdin", "-y", "-threads", "1",
                   "-i", str(Path(path).resolve()), *filters, "-ac", "2", "-ar", "24000",
                   "-c:a", "pcm_s16le", "-map_metadata", "-1", str(out)])
        data = out.read_bytes()
    with wave.open(io.BytesIO(data)) as f:
        duration = f.getnframes() / f.getframerate()
    if not 0 < duration <= 16:
        raise BalagError("Listener clips must be at most 16 seconds; render a 4–8-bar excerpt.")
    return data, duration


class OpenAIAudio:
    """Only a separately billed API key; never reads Codex OAuth credentials."""
    def __init__(self, model=MODEL, presentation="separate", task="legacy"):
        if model not in (MODEL, "gpt-audio"):
            raise BalagError("Only documented audio-capable models gpt-audio-1.5 and gpt-audio are enabled.")
        self.model = model
        if presentation not in ("separate", "sequential"):
            raise BalagError("Audio presentation must be separate or sequential.")
        self.presentation = presentation
        if task not in TASK_SYSTEMS:
            raise BalagError("Listener task must be legacy, observe or compare.")
        self.task = task

    def listen(self, clips, question, *, normalize=False):
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise BalagError("OPENAI_API_KEY is absent. Supply it through a private environment binding; "
                             "Codex subscription access cannot replace this key. No API call made.")
        if len(clips) not in (1, 2) or not question or len(question) > 4000:
            raise BalagError("Use one or two clips and a focused question of at most 4000 characters.")
        if (self.task == "observe" and len(clips) != 1) or (self.task == "compare" and len(clips) != 2):
            raise BalagError("observe requires one candidate; compare requires two candidates.")
        system = TASK_SYSTEMS[self.task]
        prepared = [_prepare(path, normalize) for path in clips]
        content = [{"type": "text", "text": question}]
        api_audio = prepared
        if len(prepared) == 2 and self.presentation == "sequential":
            joined = io.BytesIO()
            with wave.open(joined, "wb") as output:
                output.setparams((2, 2, 24000, 0, "NONE", "not compressed"))
                for i, (data, _) in enumerate(prepared):
                    if i:
                        output.writeframes(b"\0" * (24000 * 2 * 2 // 2))
                    with wave.open(io.BytesIO(data)) as source:
                        output.writeframes(source.readframes(source.getnframes()))
            a, b = (seconds for _, seconds in prepared)
            content += [{"type": "text", "text":
                f"Two candidate clips in one recording: clip A at 0–{a:.3f} seconds; "
                f"clip B at {a+0.5:.3f}–{a+0.5+b:.3f} seconds. A half-second silent gap separates them. "
                + ("Choose A or B by these positions, not by recording count."
                   if self.task == "legacy" else
                   "These positions define candidate A and candidate B. Tie and unknown remain allowed.")}]
            api_audio = [(joined.getvalue(), a + 0.5 + b)]
        for i, (data, _) in enumerate(api_audio):
            content += [{"type": "text", "text": (f"Clip {'AB'[i]}:" if self.presentation == "separate"
                                                    else "Comparison recording:")},
                        {"type": "input_audio", "input_audio": {
                            "data": base64.b64encode(data).decode(), "format": "wav"}}]
        request_id = digest({"model": self.model, "system": system, "question": question,
                             "presentation": self.presentation,
                             "audio": [hashlib.sha256(d).hexdigest() for d, _ in api_audio]})
        # 1000 audio tokens/second is a deliberate large reservation, not a price quote.
        # Include byte-bound text tokens + framing and maximal output at audio prices.
        reserve = (sum(s for _, s in api_audio) * 1000 + len((system + question).encode()) + 1024) * INPUT_USD
        reserve += MAX_OUTPUT * OUTPUT_USD

        def claim(state):
            prior = next((c for c in state["calls"] if c["id"] == request_id), None)
            if prior:
                if "response" in prior:
                    return prior
                raise BalagError("This paid request was already attempted; no automatic retry. "
                                 "Its reservation remains charged in the local ledger.")
            spent = sum(c["accounted_upper_usd"] for c in state["calls"])
            if spent + reserve > state["limit_usd"]:
                raise BalagError(f"Listener budget would exceed its cap; remaining ${state['limit_usd']-spent:.3f}, "
                                 f"reservation ${reserve:.3f}. No API call made.")
            state["calls"].append({"id": request_id, "model": self.model, "timestamp": time.time(),
                                   "accounted_upper_usd": reserve, "status": "reserved"})
            state["accounted_upper_usd"] = spent + reserve
            return None
        prior = _update(claim)
        if prior:
            return {**prior["response"], "cached": True}
        payload = {"model": self.model, "modalities": ["text"], "store": False,
                   "max_completion_tokens": MAX_OUTPUT,
                   "messages": [{"role": "system", "content": system},
                                {"role": "user", "content": content}]}
        req = urllib.request.Request("https://api.openai.com/v1/chat/completions",
                    data=json.dumps(payload).encode(), headers={"Authorization": "Bearer " + key,
                    "Content-Type": "application/json", "User-Agent": "balag/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=120) as response:
                raw = json.load(response)
        except (urllib.error.URLError, TimeoutError) as e:
            code = getattr(e, "code", "network")
            raise BalagError(f"Audio API failed ({code}); no retry, reservation retained.") from None
        text = raw["choices"][0]["message"].get("content", "")
        try:
            feedback = json.loads(text.strip().removeprefix("```json").removeprefix("```").removesuffix("```"))
        except (ValueError, AttributeError):
            feedback = {"choice": "unknown", "observations": [], "parse_error": True}
        if not isinstance(feedback, dict) or feedback.get("choice") not in ("A", "B", "tie", "unknown"):
            feedback = {"choice": "unknown", "observations": [], "parse_error": True}
        usage = raw.get("usage", {})
        accounted = reserve
        if isinstance(usage.get("prompt_tokens"), int) and isinstance(usage.get("completion_tokens"), int):
            accounted = usage["prompt_tokens"] * INPUT_USD + usage["completion_tokens"] * OUTPUT_USD
        result = {"model": self.model, "request_hash": request_id, "feedback": feedback,
                  "task": self.task, "system_prompt_hash": digest(system),
                  "presentation": self.presentation,
                  "raw_text": text, "usage": usage, "accounted_upper_usd": accounted,
                  "normalization": "-18 LUFS" if normalize else "none", "cached": False}

        def complete(state):
            call = next(c for c in state["calls"] if c["id"] == request_id)
            call.update({"accounted_upper_usd": accounted, "status": "complete", "response": result})
            state["accounted_upper_usd"] = sum(c["accounted_upper_usd"] for c in state["calls"])
        _update(complete)
        return result
