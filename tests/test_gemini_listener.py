"""Gemini transport and proposal tests: synthetic bytes, stdlib and mock HTTP only."""

import base64
import hashlib
import io
import json
import subprocess
import sys
import unittest
import urllib.error
import urllib.request
import wave
from decimal import Decimal
from pathlib import Path
from unittest import mock

from balag import gemini_listener as gemini
from balag.listener_audit import inspect_final_answer

ROOT = Path(__file__).resolve().parents[1]
KEY = "fake-key-for-offline-mock-tests-only"
PCM = b"\x00\x80\xff\x7f\x7b\x00\x00\x00" * 3000


def answer(text="  A sound is audible.\n"):
    return {
        "id": "synthetic-interaction", "object": "interaction", "model": gemini.MODEL,
        "status": "completed", "steps": [
            {"type": "model_output", "content": [{"type": "text", "text": text}]}],
        "usage": {"total_input_tokens": 100, "total_output_tokens": 23,
                  "total_thought_tokens": 49, "total_tokens": 172,
                  "total_cached_tokens": 0, "total_tool_use_tokens": 0,
                  "input_tokens_by_modality": [{"modality": "audio", "tokens": 16},
                                               {"modality": "text", "tokens": 84}],
                  "output_tokens_by_modality": [{"modality": "text", "tokens": 23}]},
    }


RESEARCH = (Path(__file__).resolve().parents[1] / ".forgejo").is_dir()  # Private checkout with research records.
research_only = unittest.skipUnless(RESEARCH, "needs the private research records")


class Reply(io.BytesIO):
    def __init__(self, data=None, *, status=200, url=gemini.ENDPOINT,
                 content_type="application/json; charset=utf-8"):
        self.status = status
        self.url = url
        self.headers = {"Content-Type": content_type}
        self.read_limits = []
        if data is None:
            data = answer()
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        super().__init__(raw)

    def getcode(self):
        return self.status

    def geturl(self):
        return self.url

    def read(self, size=-1):
        self.read_limits.append(size)
        return super().read(size)


class Opener:
    def __init__(self, reply=None, error=None):
        self.reply = reply or Reply()
        self.error = error
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append((request, timeout))
        if self.error is not None:
            raise self.error
        return self.reply


def describe(data=None, **kwargs):
    opener = Opener(Reply(data))
    result = gemini.describe(PCM, gemini.QUESTION, key=KEY, opener=opener, **kwargs)
    return result, opener


class GeminiListenerTests(unittest.TestCase):
    @research_only
    def test_exact_neutral_instruction_matches_executed_contract(self):
        contract = json.loads((ROOT / "experiments/listener-music-context-20261116-v1/contract.json")
                              .read_text())
        self.assertEqual(gemini.INSTRUCTION, contract["instruction"])
        self.assertEqual(gemini.QUESTION, contract["question"])

    def test_success_preserves_final_and_normalizes_thoughts_once(self):
        raw = answer()
        result, opener = describe(raw)
        self.assertIsNone(result["core_error"])
        self.assertTrue(result["attempted"])
        self.assertEqual(result["raw_response"], raw)
        self.assertEqual(result["text"], "  A sound is audible.\n")
        self.assertEqual(result["original_usage"], raw["usage"])
        self.assertEqual(result["usage"], {"input_tokens": 100, "output_tokens": 72,
                                           "total_tokens": 172})
        self.assertTrue(inspect_final_answer(result["response_final"])["selection_valid"])
        self.assertEqual(len(opener.requests), 1)
        self.assertTrue(opener.reply.closed)

    def test_request_is_one_anonymous_inline_wav_and_exact_settings(self):
        result, opener = describe()
        request, timeout = opener.requests[0]
        body = json.loads(request.data)
        self.assertEqual(request.full_url, gemini.ENDPOINT)
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.get_header("X-goog-api-key"), KEY)
        self.assertEqual(request.get_header("Api-revision"), "2026-05-20")
        self.assertEqual(request.get_header("User-agent"), "balag/0.1")
        self.assertEqual(timeout, 60)
        self.assertEqual(set(body), {"model", "system_instruction", "input", "store", "stream",
                                     "background", "tools", "generation_config"})
        self.assertEqual(body["model"], gemini.MODEL)
        self.assertEqual(body["system_instruction"], gemini.INSTRUCTION)
        self.assertEqual(body["input"][0], {"type": "text", "text": gemini.QUESTION})
        self.assertEqual(body["generation_config"], {
            "max_output_tokens": 256, "thinking_level": "low", "thinking_summaries": "none",
            "tool_choice": "none"})
        for name in ("store", "stream", "background"):
            self.assertIs(body[name], False)
        self.assertEqual(body["tools"], [])
        audio = body["input"][1]
        self.assertEqual(set(audio), {"type", "mime_type", "data"})
        self.assertEqual(audio["mime_type"], "audio/wav")
        wav = base64.b64decode(audio["data"], validate=True)
        self.assertEqual(len(wav), len(PCM) + 44)
        self.assertEqual(wav[12:16], b"fmt ")
        self.assertEqual(wav[36:40], b"data")
        with wave.open(io.BytesIO(wav)) as source:
            self.assertEqual((source.getnchannels(), source.getsampwidth(), source.getframerate()),
                             (1, 2, 24000))
            self.assertEqual(source.readframes(source.getnframes()), PCM)
        self.assertEqual(result["request"]["pcm_sha256"], hashlib.sha256(PCM).hexdigest())
        self.assertEqual(result["request"]["wav_sha256"], hashlib.sha256(wav).hexdigest())
        self.assertEqual(result["wire_body_sha256"], hashlib.sha256(request.data).hexdigest())
        self.assertEqual(opener.reply.read_limits, [gemini.MAX_RESPONSE_BYTES + 1])
        portable = json.dumps(result)
        self.assertNotIn(KEY, portable)
        self.assertNotIn(audio["data"], portable)

    def test_identity_changes_with_pcm_question_cap_and_timeout(self):
        original, _ = describe()
        variants = [
            gemini.describe(PCM[:-2] + b"\x01\x00", gemini.QUESTION, key=KEY, opener=Opener()),
            gemini.describe(PCM, "Describe the recording.", key=KEY, opener=Opener()),
            gemini.describe(PCM, gemini.QUESTION, key=KEY, opener=Opener(), output_tokens=128),
            gemini.describe(PCM, gemini.QUESTION, key=KEY, opener=Opener(), timeout=30),
        ]
        identities = [original["request_hash"], *(item["request_hash"] for item in variants)]
        self.assertEqual(len(set(identities)), len(identities))
        changed_key = gemini.describe(PCM, gemini.QUESTION, key="another-offline-fake-key",
                                     opener=Opener())
        self.assertEqual(original["request_hash"], changed_key["request_hash"])

    def test_keyless_manifest_is_identical_to_describe_and_contains_no_audio(self):
        with mock.patch.object(urllib.request, "build_opener", side_effect=AssertionError("network")):
            planned = gemini.request_manifest(PCM, gemini.QUESTION)
        result, opener = describe()
        for name, value in planned.items():
            self.assertEqual(result[name], value)
        self.assertEqual(set(planned), {"request", "request_hash", "wire_body_sha256", "profile",
                                        "reservation"})
        encoded = json.loads(opener.requests[0][0].data)["input"][1]["data"]
        self.assertNotIn(encoded, json.dumps(planned))
        self.assertNotIn(KEY, json.dumps(planned))
        planned["profile"]["tools"].append("mutation")
        self.assertEqual(gemini.request_manifest(PCM, gemini.QUESTION)["profile"]["tools"], [])

    def test_keyless_manifest_invalid_input_errors_are_fixed(self):
        for pcm, question, options in [(b"\x00", gemini.QUESTION, {}),
                                       (PCM, "secret-invalid-surrogate-\ud800", {}),
                                       (PCM, gemini.QUESTION, {"output_tokens": 257}),
                                       (PCM, gemini.QUESTION, {"timeout": float("inf")})]:
            with self.subTest(options=options):
                with self.assertRaises(ValueError) as caught:
                    gemini.request_manifest(pcm, question, **options)
                self.assertNotIn("secret-invalid-surrogate", str(caught.exception))

    def test_thought_summaries_remain_commentary(self):
        raw = answer("Final alone.")
        raw["steps"].insert(0, {"type": "thought", "signature": "synthetic-signature",
                                 "summary": [{"type": "text", "text": "Separate commentary."}]})
        result, _ = describe(raw)
        self.assertIsNone(result["core_error"])
        self.assertEqual(result["text"], "Final alone.")
        self.assertEqual(result["final_answer_inspection"]["commentary_items"], 1)
        self.assertEqual(result["response_final"]["output"][0]["phase"], "commentary")

    def test_signature_only_thought_does_not_create_an_answer(self):
        raw = answer()
        raw["steps"].insert(0, {"type": "thought", "signature": "synthetic-signature"})
        result, _ = describe(raw)
        self.assertIsNone(result["core_error"])
        self.assertEqual(len(result["response_final"]["output"]), 1)

    def test_multiple_model_outputs_are_ambiguous_and_never_joined(self):
        raw = answer()
        raw["steps"].append({"type": "model_output", "content": [{"type": "text", "text": "Second"}]})
        result, _ = describe(raw)
        self.assertEqual(result["core_error"], "ambiguous_final_answer")
        self.assertIsNone(result["text"])
        self.assertEqual(len(result["response_final"]["output"]), 2)

    def test_nontext_tools_unknown_steps_and_malformed_parts_fail_closed(self):
        steps = [[], [{}], [{"type": "function_call", "name": "unexpected"}],
                 [{"type": "processing_call", "id": "unexpected"}],
                 [{"type": "model_output", "content": [{"type": "audio", "data": "AAAA"}]}],
                 [{"type": "model_output", "content": [{"type": "text", "text": 7}]}],
                 [{"type": "model_output", "content": [{"type": "text", "text": "x",
                                                          "phase": "commentary"}]}],
                 [{"type": "model_output", "content": [{"type": "text", "text": "x",
                                                          "thought": True}]}],
                 [{"type": "thought", "summary": [{"type": "image", "data": "AA"}]}]]
        for value in steps:
            with self.subTest(steps=value):
                raw = answer()
                raw["steps"] = value
                result, opener = describe(raw)
                self.assertEqual(result["core_error"], "unsupported_response_output")
                self.assertIsNone(result["text"])
                self.assertEqual(len(opener.requests), 1)
                self.assertEqual(result["raw_response"], raw)

    def test_incomplete_blocked_failed_and_continuation_never_trigger_more_requests(self):
        for status in ("failed", "cancelled", "incomplete", "requires_action", "in_progress",
                       "requires_continuation", "blocked"):
            with self.subTest(status=status):
                raw = answer()
                raw["status"] = status
                raw["error"] = None
                result, opener = describe(raw)
                self.assertEqual(result["core_error"], "response_not_completed")
                self.assertIsNone(result["text"])
                self.assertEqual(result["raw_response"]["status"], status)
                self.assertEqual(len(opener.requests), 1)

    def test_provider_error_is_retained_without_error_message_echo(self):
        raw = answer()
        raw["status"] = "failed"
        raw["error"] = {"code": "blocked", "message": "Synthetic provider explanation."}
        result, _ = describe(raw)
        self.assertEqual(result["core_error"], "provider_error")
        self.assertEqual(result["raw_response"]["error"], raw["error"])
        self.assertIsNone(result["text"])

    def test_model_identity_and_unexpected_context_are_rejected(self):
        for changes, error in [
            ({"model": "gemini-flash-latest"}, "response_identity_mismatch"),
            ({"id": None}, "response_identity_mismatch"),
            ({"object": "different"}, "response_identity_mismatch"),
            ({"continuation_token": "unexpected"}, "unexpected_response_settings"),
            ({"previous_interaction_id": "unexpected"}, "unexpected_response_settings"),
            ({"tools": [{"type": "google_search"}]}, "unexpected_response_settings"),
            ({"background": True}, "unexpected_response_settings"),
            ({"generation_config": {"max_output_tokens": 65536}}, "unexpected_response_settings"),
        ]:
            with self.subTest(changes=changes):
                raw = {**answer(), **changes}
                result, _ = describe(raw)
                self.assertEqual(result["core_error"], error)
                self.assertIsNone(result["text"])

    def test_unknown_usage_preserves_selected_text_and_reservation(self):
        mutations = [None, {}, {"total_input_tokens": 100},
                     {**answer()["usage"], "new_billable_tokens": 9},
                     {**answer()["usage"], "total_thought_tokens": None},
                     {**answer()["usage"], "total_input_tokens": True},
                     {**answer()["usage"], "total_tokens": 999},
                     {**answer()["usage"], "total_output_tokens": -1},
                     {**answer()["usage"], "total_output_tokens": 0, "total_tokens": 149,
                      "output_tokens_by_modality": []},
                     {**answer()["usage"], "total_tool_use_tokens": 10},
                     {**answer()["usage"], "grounding_tool_count": [{"type": "google_search", "count": 1}]},
                     {**answer()["usage"], "output_tokens_by_modality": [{"modality": "audio", "tokens": 23}]}]
        for usage in mutations:
            with self.subTest(usage=usage):
                raw = answer()
                raw["usage"] = usage
                result, _ = describe(raw)
                self.assertEqual(result["core_error"], "unknown_usage")
                self.assertIsNone(result["usage"])
                self.assertEqual(result["original_usage"], usage)
                self.assertEqual(result["text"], "  A sound is audible.\n")
                self.assertGreater(result["reservation"]["reserved_usd"], 0)

    def test_output_and_input_allowances_detect_overage_with_usage_retained(self):
        raw = answer()
        raw["usage"].update(total_output_tokens=208, total_thought_tokens=49, total_tokens=357)
        result, _ = describe(raw)
        self.assertEqual(result["core_error"], "output_cap_exceeded")
        self.assertEqual(result["usage"]["output_tokens"], 257)
        raw = answer()
        raw["usage"].update(total_input_tokens=99999, total_tokens=100071)
        result, _ = describe(raw)
        self.assertEqual(result["core_error"], "input_allowance_exceeded")
        self.assertEqual(result["usage"]["input_tokens"], 99999)

    def test_empty_answer_is_not_accepted(self):
        result, _ = describe(answer(" \n"))
        self.assertEqual(result["core_error"], "empty_final_answer")
        self.assertEqual(result["text"], " \n")

    def test_invalid_inputs_make_no_attempt_and_never_echo_values(self):
        cases = [
            {"pcm": b""}, {"pcm": b"\x00"}, {"pcm": b"\x00" * (gemini.MAX_PCM_BYTES + 2)},
            {"pcm": bytearray(PCM)}, {"question": ""}, {"question": "x" * 4001},
            {"question": "\ud800"}, {"output_tokens": True}, {"output_tokens": 257},
            {"output_tokens": 0}, {"timeout": True}, {"timeout": float("nan")},
            {"timeout": 61}, {"timeout": 0}, {"key": ""}, {"key": KEY + "\n"},
            {"question": "Private " + KEY}, {"opener": 3},
        ]
        for changes in cases:
            with self.subTest(fields=list(changes)):
                opener = Opener()
                kwargs = {"pcm": PCM, "question": gemini.QUESTION, "key": KEY, "opener": opener}
                kwargs.update(changes)
                result = gemini.describe(**kwargs)
                self.assertIsNotNone(result["core_error"])
                self.assertFalse(result["attempted"])
                self.assertEqual(opener.requests, [])
                self.assertNotIn(KEY, json.dumps(result))

    def test_16_second_limit_is_accepted_without_transforming_samples(self):
        pcm = b"\x7f\x00" * (24000 * 16)
        opener = Opener()
        result = gemini.describe(pcm, gemini.QUESTION, key=KEY, opener=opener)
        self.assertIsNone(result["core_error"])
        self.assertEqual(result["request"]["frames"], 384000)

    def test_http_and_network_errors_are_one_attempt_without_body_or_secret_leaks(self):
        errors = [urllib.error.HTTPError("https://invalid/" + KEY, 403, KEY, {}, io.BytesIO(KEY.encode())),
                  urllib.error.HTTPError("https://invalid/" + KEY, 429, KEY, {}, None),
                  urllib.error.URLError(KEY), TimeoutError(KEY), RuntimeError(KEY)]
        for error in errors:
            with self.subTest(error_type=type(error).__name__):
                opener = Opener(error=error)
                result = gemini.describe(PCM, gemini.QUESTION, key=KEY, opener=opener)
                self.assertIn(result["core_error"], {"http_error", "network_error", "transport_error"})
                self.assertEqual(len(opener.requests), 1)
                self.assertTrue(result["attempted"])
                self.assertIsNone(result["usage"])
                self.assertIsNone(result["raw_response"])
                self.assertNotIn(KEY, json.dumps(result))

    def test_redirects_are_refused_for_any_host_without_reading_body(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                handler = gemini._NoRedirect()
                request = urllib.request.Request(gemini.ENDPOINT)
                with self.assertRaises(urllib.error.HTTPError):
                    handler.redirect_request(request, None, status, KEY, {}, gemini.ENDPOINT)
                opener = Opener(Reply(status=status))
                result = gemini.describe(PCM, gemini.QUESTION, key=KEY, opener=opener)
                self.assertEqual(result["core_error"], "redirect_refused")
                self.assertEqual(opener.reply.read_limits, [])
                self.assertTrue(opener.reply.closed)
                error = urllib.error.HTTPError("https://invalid/" + KEY, status, KEY, {}, None)
                result = gemini.describe(PCM, gemini.QUESTION, key=KEY, opener=Opener(error=error))
                self.assertEqual(result["core_error"], "redirect_refused")
                self.assertNotIn(KEY, json.dumps(result))
        opener = Opener(Reply(url="https://invalid/" + KEY))
        result = gemini.describe(PCM, gemini.QUESTION, key=KEY, opener=opener)
        self.assertEqual(result["core_error"], "redirect_refused")
        self.assertEqual(opener.reply.read_limits, [])

    def test_default_opener_disables_environment_proxy_and_installs_redirect_refusal(self):
        opener = Opener()
        with mock.patch.object(urllib.request, "build_opener", return_value=opener) as build:
            result = gemini.describe(PCM, gemini.QUESTION, key=KEY)
        self.assertIsNone(result["core_error"])
        handlers = build.call_args.args
        self.assertEqual(handlers[0].proxies, {})
        self.assertIsInstance(handlers[1], gemini._NoRedirect)
        self.assertEqual(len(opener.requests), 1)

    def test_callable_opener_is_supported(self):
        opener = Opener()
        result = gemini.describe(PCM, gemini.QUESTION, key=KEY, opener=opener.open)
        self.assertIsNone(result["core_error"])
        self.assertEqual(len(opener.requests), 1)

    def test_strict_bounded_json_rejects_duplicate_nonfinite_deep_or_nonobject(self):
        cases = [b'{"status":"completed","status":"failed"}', b'{"n":NaN}', b'{"n":1e999}',
                 b"[]", b"null", b"not JSON", b"\xff", b"[" * 40 + b"0" + b"]" * 40]
        for raw in cases:
            with self.subTest(kind=hashlib.sha256(raw).hexdigest()):
                result, opener = describe(raw)
                self.assertEqual(result["core_error"], "malformed_response_json")
                self.assertIsNone(result["raw_response"])
                self.assertTrue(opener.reply.closed)
        result, _ = describe(b" " * (gemini.MAX_RESPONSE_BYTES + 1))
        self.assertEqual(result["core_error"], "invalid_response_size")

    def test_wrong_content_type_is_rejected_without_reading(self):
        opener = Opener(Reply(content_type="text/event-stream"))
        result = gemini.describe(PCM, gemini.QUESTION, key=KEY, opener=opener)
        self.assertEqual(result["core_error"], "unexpected_content_type")
        self.assertEqual(opener.reply.read_limits, [])

    def test_credential_echo_redacts_every_retained_string_and_fails_closed(self):
        raw = answer("Unexpected " + KEY)
        raw["extra"] = {KEY: [KEY, "prefix " + KEY + " suffix"]}
        result, _ = describe(raw)
        self.assertEqual(result["core_error"], "credential_echo")
        self.assertNotIn(KEY, json.dumps(result))
        self.assertIn("[REDACTED]", json.dumps(result["raw_response"]))
        self.assertIsNone(result["text"])
        self.assertIsNone(result["usage"])

    def test_profile_is_fresh_and_reservation_is_exact_without_network(self):
        with mock.patch.object(urllib.request, "build_opener", side_effect=AssertionError("network")):
            a = gemini.profile()
            a["tools"].append("bad mutation")
            self.assertEqual(gemini.profile()["tools"], [])
            allowance = gemini.reservation(96000, gemini.QUESTION)
        self.assertEqual(allowance["audio_input_tokens"], 2000)
        self.assertEqual(allowance["text_input_tokens"],
                         len((gemini.INSTRUCTION + gemini.QUESTION).encode()))
        expected = (Decimal(allowance["input_tokens"]) * Decimal("1.5")
                    + Decimal(256) * Decimal("7.5")) / Decimal(1_000_000)
        self.assertEqual(Decimal(allowance["reserved_usd_decimal"]), expected)
        self.assertEqual(gemini.reservation(349092, gemini.QUESTION)["audio_input_tokens"], 7273)

    def test_import_uses_stdlib_only_without_site_packages(self):
        code = ("import sys; from balag.gemini_listener import profile; "
                "assert not any(k in sys.modules for k in "
                "('numpy', 'scipy', 'soundfile', 'supriya')); "
                "assert profile()['live_verified'] is False")
        run = subprocess.run([sys.executable, "-S", "-c", code], cwd=ROOT, capture_output=True,
                             env={"PYTHONPATH": str(ROOT / "src")}, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr.decode())

    @research_only
    def test_proposal_pins_exact_existing_inputs_qa_neutral_text_and_cap(self):
        contract = json.loads((ROOT / "experiments/listener-gemini-control-v1/contract.json").read_text())
        music = json.loads((ROOT / "experiments/listener-music-context-20261116-v1/frozen-plan.json")
                           .read_text())
        positive = json.loads((ROOT / "experiments/listener-positive-controls-20261115-v1/preflight.json")
                              .read_text())["plan"]
        qa = json.loads((ROOT / "experiments/listener-music-context-20261116-v1/human-qa-summary.json")
                        .read_text())
        self.assertEqual(contract["kind"], "prospective-contract-not-authorized-not-frozen")
        self.assertEqual(contract["instruction"], gemini.INSTRUCTION)
        self.assertEqual(contract["question"], gemini.QUESTION)
        self.assertEqual(contract["call_limit"], 3)
        self.assertEqual([case["input"] for case in contract["cases"]], ["speech", "silence", "music"])
        self.assertEqual(contract["maximum_additional_accounted_usd"], 0.10)
        self.assertFalse(contract["execution_authorized"])
        profile = gemini.profile(output_tokens=contract["output_tokens"])
        for field in ("model", "provider", "transport", "endpoint", "api_revision", "docs_checked"):
            self.assertEqual(contract[field], profile[field])
        for name, value in contract["settings"].items():
            self.assertEqual(value, profile[name])
        for path, sha256 in contract["evidence_file_sha256"].items():
            self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), sha256)
        for name, reference in (("speech", music["inputs"]), ("music", music["inputs"]),
                                ("silence", positive["inputs"])):
            for field in ("pcm_sha256", "source_wav_sha256", "frames", "bytes"):
                self.assertEqual(contract["inputs"][name][field], reference[name][field])
        for name in ("speech", "music"):
            self.assertEqual(contract["inputs"][name]["normalized_qa_receipt_digest"],
                             qa["normalized_qa_receipt_digests"][name])
        self.assertEqual(contract["inputs"]["silence"]["pcm_sha256"],
                         hashlib.sha256(bytes(96000)).hexdigest())
        planned = [gemini.reservation(contract["inputs"][case["input"]]["bytes"], gemini.QUESTION)
                   for case in contract["cases"]]
        total = sum(Decimal(item["reserved_usd_decimal"]) for item in planned)
        self.assertEqual(Decimal(str(contract["reservation"]["total_reserved_usd"])), total)
        self.assertLess(total, Decimal(str(contract["maximum_additional_accounted_usd"])))


if __name__ == "__main__":
    unittest.main()
