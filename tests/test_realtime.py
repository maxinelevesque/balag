"""Stdlib/mock-only. No ffmpeg, numeric stack, credentials, or network required."""
import base64
import copy
import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
import wave
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from balag.errors import BalagError
from balag.listeners import OpenAIAudio, authorize_budget, budget_status, make_listener
from balag.realtime_listener import (MODEL, RATE, OpenAIRealtime, RealtimeListenerError,
                                     _pcm_from_wav, _prepare_pcm, _transport_factory,
                                     _WebSocketTransport)


def wav_bytes(pcm=None, channels=1, rate=RATE, width=2):
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        stream.writeframes(pcm if pcm is not None else b"\x01\0" * RATE)
    return output.getvalue()


def answer(task="observe", **changes):
    result = {"choice": "unknown", "observations": ["repeating pulses"], "confidence": 0.6}
    if task == "observe":
        result["low_pulses"] = "yes"
    result.update(changes)
    return json.dumps(result)


def final_response(text=None, status="completed", usage=None):
    return {"id": "response_1", "status": status,
            "output": [{"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": answer() if text is None else text}]}],
            "usage": usage if usage is not None else {
                "input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
                "input_token_details": {"audio_tokens": 10, "text_tokens": 90, "cached_tokens": 60},
                "output_token_details": {"text_tokens": 20, "audio_tokens": 0}}}


RESEARCH = (Path(__file__).resolve().parents[1] / ".forgejo").is_dir()  # Private checkout with research records.
research_only = unittest.skipUnless(RESEARCH, "needs the private research records")


class Clock:
    now = 0

    def __call__(self):
        return self.now


class Transport:
    implementation = "mock/1"

    def __init__(self, clock, final=None):
        self.clock = clock
        self.final = final or final_response()
        self.events = deque([{"type": "session.created", "session": {"model": MODEL}}])
        self.sent = []
        self.commits = 0
        self.closed = False
        self.terminal = True
        self.session_changes = {}
        self.error_at = None
        self.raise_at = None
        self.cancel_event = None

    def send(self, event, timeout):
        assert 0 < timeout <= 5
        self.sent.append(copy.deepcopy(event))
        kind = event["type"]
        if self.raise_at and kind == self.raise_at[0]:
            raise self.raise_at[1]
        if kind == self.error_at:
            self.events.append({"type": "error", "event_id": "server_error_1", "error": {
                "type": "invalid_request_error", "code": "bad_input", "event_id": event["event_id"],
                "message": "never-show-key fake-audio-body private-input-name.wav"}})
        elif kind == "session.update":
            session = {"model": MODEL, **copy.deepcopy(event["session"]), **self.session_changes}
            self.events.append({"type": "session.updated", "session": session})
        elif kind == "conversation.item.create":
            self.events.append({"type": "conversation.item.added", "item": event["item"]})
            self.events.append({"type": "conversation.item.done", "item": event["item"]})
        elif kind == "input_audio_buffer.clear":
            self.events.append({"type": "input_audio_buffer.cleared"})
        elif kind == "input_audio_buffer.commit":
            self.commits += 1
            self.events.append({"type": "input_audio_buffer.committed", "item_id": f"audio_{self.commits}"})
        elif kind == "response.create":
            self.events.append({"type": "response.created", "response": {"id": "response_1"}})
            self.events.append({"type": "response.output_text.delta", "response_id": "response_1",
                                "delta": "Deliberately incomplete; final output is authoritative."})
            if self.terminal:
                self.events.append({"type": "response.done", "response": self.final})
        elif kind == "response.cancel":
            self.events.clear()
            self.events.append({"type": "response.done", "response": final_response(status="cancelled")})

    def recv(self, timeout):
        assert 0 < timeout <= 0.25
        self.clock.now += timeout
        if not self.events:
            raise TimeoutError
        event = self.events.popleft()
        if isinstance(event, dict) and event.get("type") == "response.created" and self.cancel_event is not None:
            self.cancel_event.set()
        return copy.deepcopy(event)

    def close(self):
        self.closed = True


class RealtimeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root), "OPENAI_API_KEY": "never-show-key"})
        env.start()
        self.addCleanup(env.stop)
        self.network = patch("socket.create_connection", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)
        authorize_budget(5)
        self.pcm = {"private-A.wav": b"\x01\0" * RATE, "private-B.wav": b"\x02\0" * RATE}
        prepare = patch("balag.realtime_listener._prepare_pcm", side_effect=lambda p, n=False: self.pcm[Path(p).name])
        self.prepare = prepare.start()
        self.addCleanup(prepare.stop)
        self.clock = Clock()
        self.transport = Transport(self.clock)
        self.factory = Mock(return_value=self.transport)

    def listener(self, **options):
        return OpenAIRealtime(transport_factory=self.factory, clock=self.clock, **options)

    def listen(self, listener=None, clips=None, question="Describe repeating low pulses.", **options):
        return (listener or self.listener()).listen(clips or [Path("private-A.wav")], question, **options)

    def failure(self, expected, **options):
        with self.assertRaisesRegex(RealtimeListenerError, expected) as raised:
            self.listen(**options)
        result = raised.exception.result
        self.assertTrue(self.transport.closed)
        self.assertEqual(result, budget_status()["calls"][-1]["response"])
        return result

    def test_manual_turn_order_pcm_payload_and_final_text(self):
        self.transport.final = final_response(answer("compare", choice="B"))
        result = self.listen(self.listener(task="compare"), [Path("private-A.wav"), Path("private-B.wav")])
        events = self.transport.sent
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds.count("response.create"), 1)
        self.assertEqual(kinds.count("input_audio_buffer.commit"), 2)
        self.assertEqual(kinds[-1], "response.create")
        inputs = events[0]["session"]["audio"]["input"]
        self.assertEqual(inputs, {"format": {"type": "audio/pcm", "rate": RATE},
                                  "turn_detection": None, "noise_reduction": None, "transcription": None})
        segments = []
        current = b""
        for event in events:
            if event["type"] == "input_audio_buffer.append":
                raw = base64.b64decode(event["audio"], validate=True)
                self.assertEqual(len(raw) % 2, 0)
                self.assertFalse(raw.startswith(b"RIFF"))
                current += raw
            if event["type"] == "input_audio_buffer.commit":
                segments.append(current)
                current = b""
        self.assertEqual(segments, list(self.pcm.values()))
        self.assertEqual(result["feedback"]["choice"], "B")
        self.assertTrue(result["feedback_valid"])
        self.assertEqual(result["raw_text"], self.transport.final["output"][0]["content"][0]["text"])
        self.assertEqual(result["provenance"]["audio_item_ids"], ["audio_1", "audio_2"])
        self.assertTrue(result["provenance"]["socket_closed"])

    def test_sequential_frames_gap_labels_and_candidate_count(self):
        result = self.listen(self.listener(task="compare", presentation="sequential"),
                             [Path("private-B.wav"), Path("private-A.wav")])
        audio = b"".join(base64.b64decode(e["audio"]) for e in self.transport.sent if "audio" in e)
        self.assertEqual(audio, self.pcm["private-B.wav"] + b"\0" * RATE + self.pcm["private-A.wav"])
        manifest = result["provenance"]["request"]["recordings"][0]
        self.assertEqual(manifest["frames"], 60000)
        self.assertEqual(manifest["segments"][1], {"label": "B", "start_frame": 36000, "end_frame": 60000})
        self.assertEqual(self.transport.commits, 1)
        self.assertEqual(len(result["provenance"]["candidates"]), 2)

    def test_privacy_and_conservative_usage_cache(self):
        result = self.listen()
        serialized = json.dumps(result)
        self.assertNotIn("never-show-key", serialized)
        self.assertNotIn("private-A.wav", serialized)
        encoded = base64.b64encode(self.pcm["private-A.wav"][:RATE]).decode()
        self.assertNotIn(encoded, serialized)
        self.assertNotIn("private-A.wav", json.dumps(self.transport.sent))
        self.assertAlmostEqual(result["accounted_upper_usd"], 100 * 32e-6 + 20 * 64e-6)
        cached = self.listen()
        self.assertTrue(cached["cached"])
        self.assertEqual(self.factory.call_count, 1)
        self.assertEqual(len(budget_status()["calls"]), 1)
        self.assertEqual((self.root / "balag/openai-budget.json").stat().st_mode & 0o777, 0o600)

    def test_preflight_key_contract_and_cancellation_do_not_reserve(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            with self.assertRaisesRegex(BalagError, "OPENAI_API_KEY"):
                self.listen()
        for listener, clips, question in [
            (self.listener(task="compare"), [Path("private-A.wav")], "question"),
            (self.listener(), [Path("private-A.wav"), Path("private-B.wav")], "question"),
            (self.listener(), [Path("private-A.wav")], " "),
            (self.listener(), [Path("private-A.wav")], "x" * 4001)]:
            with self.assertRaises(BalagError):
                self.listen(listener, clips, question)
        event = threading.Event()
        event.set()
        with self.assertRaisesRegex(BalagError, "cancelled"):
            self.listen(cancel_event=event)
        self.prepare.assert_not_called()
        self.factory.assert_not_called()
        self.assertEqual(budget_status()["calls"], [])

    def test_budget_global_and_scope_cap_prevent_connection(self):
        for listener in (self.listener(budget_scope=("diagnostic", 0.00001)), self.listener()):
            if listener.budget_scope is None:
                authorize_budget(0.00001)
            with self.assertRaisesRegex(BalagError, "budget"):
                self.listen(listener)
        self.factory.assert_not_called()
        self.assertEqual(budget_status()["calls"], [])

    def test_reservation_exists_before_connection_and_uses_shared_ledger(self):
        path = self.root / "balag/openai-budget.json"
        state = budget_status()
        state["calls"].append({"id": "historical-chat-request", "accounted_upper_usd": 0.53984})
        state["accounted_upper_usd"] = 0.53984
        path.write_text(json.dumps(state))

        def connect(key, timeout):
            calls = budget_status()["calls"]
            self.assertEqual(calls[0]["id"], "historical-chat-request")
            self.assertEqual(calls[1]["status"], "reserved")
            self.assertGreater(calls[1]["accounted_upper_usd"], 0.1)
            return self.transport

        self.factory.side_effect = connect
        result = self.listen()
        self.assertAlmostEqual(budget_status()["accounted_upper_usd"], 0.53984 + result["accounted_upper_usd"])

    def test_api_error_keeps_evidence_reservation_and_forbids_retry(self):
        self.transport.error_at = "input_audio_buffer.commit"
        result = self.failure("api_error")
        self.assertEqual(result["accounted_upper_usd"], result["reservation_usd"])
        serialized = json.dumps(result)
        self.assertIn("bad_input", serialized)
        for private in ("never-show-key", "fake-audio-body", "private-input-name.wav"):
            self.assertNotIn(private, serialized)
        with self.assertRaisesRegex(BalagError, "already attempted"):
            self.listen()
        self.assertEqual(self.factory.call_count, 1)

    def test_connection_failure_does_not_echo_exception_or_retry(self):
        self.factory.side_effect = RuntimeError("never-show-key and private-A.wav")
        with self.assertRaises(RealtimeListenerError) as raised:
            self.listen()
        result = raised.exception.result
        self.assertEqual(result["error"], "transport_error")
        self.assertNotIn("never-show-key", str(raised.exception))
        self.assertEqual(result["accounting_basis"], "reservation retained")
        self.assertEqual(result["provenance"]["events"], [])
        with self.assertRaisesRegex(BalagError, "already attempted"):
            self.listen()

    def test_deadline_includes_connect_and_closes_without_extra_response(self):
        def connect(key, timeout):
            self.clock.now += 6
            return self.transport
        self.factory.side_effect = connect
        result = self.failure("timeout", listener=self.listener(timeout=5))
        self.assertEqual(self.transport.sent, [])
        self.assertEqual(result["accounting_basis"], "reservation retained")

    def test_timeout_cancels_and_accounts_terminal_partial_usage(self):
        self.transport.terminal = False
        result = self.failure("timeout", listener=self.listener(timeout=5))
        self.assertEqual([e["type"] for e in self.transport.sent][-1], "response.cancel")
        self.assertEqual(result["provenance"]["response"]["status"], "cancelled")
        self.assertEqual(result["accounting_basis"], "reported usage at audio rates")
        self.assertLessEqual(result["provenance"]["elapsed_seconds"], 7)

    def test_cancel_grace_is_bounded_when_server_does_not_reply(self):
        self.transport.terminal = False
        original = self.transport.send

        def send(event, timeout):
            original(event, timeout)
            if event["type"] == "response.cancel":
                self.transport.events.clear()

        self.transport.send = send
        result = self.failure("timeout", listener=self.listener(timeout=5))
        self.assertEqual(result["accounting_basis"], "reservation retained")
        self.assertLessEqual(result["provenance"]["elapsed_seconds"], 7)

    def test_cooperative_cancellation_and_keyboard_interrupt(self):
        event = threading.Event()
        self.transport.cancel_event = event
        result = self.failure("cancelled", cancel_event=event)
        self.assertIn("response.cancel", [e["type"] for e in self.transport.sent])
        self.assertEqual(result["accounting_basis"], "reported usage at audio rates")
        self.clock = Clock()
        self.transport = Transport(self.clock)
        self.transport.raise_at = ("input_audio_buffer.append", KeyboardInterrupt())
        self.factory.return_value = self.transport
        result = self.failure("cancelled", question="New distinct question")
        self.assertNotIn("response.create", [e["type"] for e in self.transport.sent])
        self.assertEqual(result["accounting_basis"], "reservation retained")

    def test_effective_session_ack_is_checked_before_upload(self):
        self.transport.session_changes = {"output_modalities": ["audio"]}
        self.failure("session_config_mismatch")
        self.assertEqual([e["type"] for e in self.transport.sent], ["session.update"])

    def test_unsolicited_auto_response_fails_closed(self):
        self.transport.events.append({"type": "response.created", "response": {"id": "unsolicited"}})
        result = self.failure("unsolicited_response")
        self.assertEqual(result["accounting_basis"], "reservation retained")

    def test_noncompleted_status_is_not_valid_feedback_but_usage_is_accounted(self):
        self.transport.final["status"] = "incomplete"
        self.transport.final["status_details"] = {"reason": "max_output_tokens"}
        result = self.failure("response_incomplete")
        self.assertEqual(result["provenance"]["response"]["status_details"]["reason"], "max_output_tokens")
        self.assertEqual(result["accounting_basis"], "reported usage at audio rates")
        self.assertFalse(result["feedback_valid"])

    def test_scope_reservations_are_shared_and_cannot_be_silently_raised(self):
        self.transport.error_at = "input_audio_buffer.commit"
        self.failure("api_error", listener=self.listener(budget_scope=("fixed-run", 0.25)))
        with self.assertRaisesRegex(BalagError, "sub-budget"):
            self.listen(self.listener(budget_scope=("fixed-run", 5)), question="A different paid request")
        with self.assertRaisesRegex(BalagError, "already attempted"):
            self.listen(self.listener(timeout=120, budget_scope=("fixed-run", 0.25)))
        self.assertEqual(self.factory.call_count, 1)

    def test_extra_response_cannot_release_reservation_using_only_one_usage(self):
        self.transport.final["id"] = "response_2"
        result = self.failure("multiple_responses")
        self.assertEqual(result["provenance"]["response"]["id"], "response_1")
        self.assertEqual(result["accounting_basis"], "reservation retained")

    def test_oversized_event_and_send_timeout_fail_closed(self):
        self.transport.events.append({"type": "telemetry", "data": "x" * (1024 * 1024)})
        result = self.failure("event_limit")
        self.assertEqual(result["accounting_basis"], "reservation retained")
        self.transport = Transport(self.clock)
        self.factory.return_value = self.transport
        self.transport.raise_at = ("input_audio_buffer.append", TimeoutError())
        result = self.failure("timeout", question="Another distinct timeout case")
        self.assertFalse(result["provenance"]["events"][-1]["send_completed"])

    def test_invalid_or_missing_usage_never_releases_reservation(self):
        usages = [None, {}, {"input_tokens": -1, "output_tokens": 2},
                  {"input_tokens": True, "output_tokens": 2},
                  {"input_tokens": 1, "output_tokens": 2, "total_tokens": 4},
                  {"input_tokens": 1, "output_tokens": 2, "input_token_details": {"audio_tokens": 3}},
                  {"input_tokens": 0, "output_tokens": 0}, [1, 2]]
        for i, usage in enumerate(usages):
            with self.subTest(usage=usage):
                self.transport = Transport(self.clock)
                self.transport.final["usage"] = usage
                self.factory.return_value = self.transport
                result = self.listen(question=f"Usage case {i}")
                self.assertEqual(result["accounted_upper_usd"], result["reservation_usd"])

    def test_usage_over_reservation_is_not_clamped_or_hidden(self):
        self.transport.final["usage"] = {"input_tokens": 100000, "output_tokens": 50000}
        result = self.listen()
        self.assertTrue(result["reservation_overrun"])
        self.assertGreater(budget_status()["accounted_upper_usd"], 5)
        with self.assertRaisesRegex(BalagError, "budget"):
            self.listen(question="another request")
        self.assertEqual(self.factory.call_count, 1)

    def test_invalid_task_feedback_is_marked_and_cached_without_repair_call(self):
        for i, text in enumerate(["not JSON", "[]", answer(choice="A"), answer(low_pulses="maybe"),
                                  answer(confidence=True), answer(confidence=float("nan")),
                                  answer(observations="invented field type"), answer(extra="unexpected")]):
            with self.subTest(text=text):
                self.transport = Transport(self.clock, final_response(text))
                self.factory.return_value = self.transport
                result = self.listen(question=f"Feedback case {i}")
                self.assertFalse(result["feedback_valid"])
                self.assertTrue(self.listen(question=f"Feedback case {i}")["cached"])
        self.assertEqual(self.factory.call_count, 8)

    def test_response_identity_and_malformed_events_fail_safely(self):
        self.transport.events.append({"type": "rate_limits.updated", "rate_limits": []})
        self.transport.events.append(["invalid event"])
        self.failure("invalid_event")

    def test_shared_factory_requires_explicit_realtime_contract(self):
        self.assertIsInstance(make_listener(), OpenAIAudio)
        self.assertIsInstance(make_listener(MODEL, task="observe"), OpenAIRealtime)
        with self.assertRaisesRegex(BalagError, "requires task"):
            make_listener(MODEL)


class PcmAndWebSocketTests(unittest.TestCase):
    def test_wav_container_removed_and_format_duration_truncation_checked(self):
        pcm = b"\x01\0" * RATE
        self.assertEqual(_pcm_from_wav(wav_bytes(pcm)), pcm)
        for data in (wav_bytes(channels=2), wav_bytes(rate=48000), wav_bytes(width=1),
                     wav_bytes(b"\0\0" * 100), wav_bytes(b"\0\0" * (RATE * 16 + 1)),
                     wav_bytes(pcm)[:-2], b"not a WAV"):
            with self.subTest(size=len(data)):
                with self.assertRaises(BalagError):
                    _pcm_from_wav(data)

    def test_native_wav_fast_path_and_mocked_mono_ffmpeg_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "native.wav"
            path.write_bytes(wav_bytes())
            with patch("balag.realtime_listener.run_audio") as audio:
                self.assertEqual(_prepare_pcm(path), b"\x01\0" * RATE)
                audio.assert_not_called()
            path.write_bytes(wav_bytes(channels=2))

            def run(command, timeout):
                self.assertEqual(timeout, 30)
                self.assertIn("-nostdin", command)
                self.assertEqual(command[command.index("-ac") + 1], "1")
                self.assertEqual(command[command.index("-threads") + 1], "1")
                self.assertEqual(command[command.index("-map_metadata") + 1], "-1")
                Path(command[-1]).write_bytes(wav_bytes())

            with patch("balag.realtime_listener.run_audio", side_effect=run), patch("balag.realtime_listener.executable", return_value="ffmpeg"):
                self.assertEqual(_prepare_pcm(path), b"\x01\0" * RATE)

    def test_optional_dependency_missing_before_network(self):
        with patch.dict("sys.modules", {"websocket": None}):
            with self.assertRaisesRegex(BalagError, "optional websocket-client"):
                _transport_factory()

    def test_websocket_headers_timeouts_redirects_and_shutdown_with_mock_module(self):
        socket = Mock()
        socket.getstatus.return_value = 101
        module = SimpleNamespace(create_connection=Mock(return_value=socket),
                                 WebSocketTimeoutException=TimeoutError)
        with patch("importlib.metadata.version", return_value="1.9.0"):
            transport = _WebSocketTransport(module, "dummy-key", 5)
        args, kwargs = module.create_connection.call_args
        self.assertEqual(args[0], f"wss://api.openai.com/v1/realtime?model={MODEL}")
        self.assertEqual(kwargs["header"], {"Authorization": "Bearer dummy-key", "User-Agent": "balag/0.1"})
        self.assertTrue(kwargs["suppress_origin"])
        self.assertEqual(kwargs["redirect_limit"], 0)
        socket.recv.return_value = '{"type":"session.created"}'
        self.assertEqual(transport.recv(0.25), {"type": "session.created"})
        socket.recv.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            transport.recv(0.25)
        socket.close.side_effect = RuntimeError("close failed")
        with self.assertRaises(RuntimeError):
            transport.close()
        socket.shutdown.assert_called_once()
        socket.getstatus.return_value = 302
        with patch("importlib.metadata.version", return_value="1.9.0"), self.assertRaises(ConnectionError):
            _WebSocketTransport(module, "dummy-key", 5)
        self.assertEqual(module.create_connection.call_count, 2)


@research_only
class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        spec = importlib.util.spec_from_file_location("realtime_controls", Path(__file__).resolve().parents[1] / "scripts/realtime_controls.py")
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)
        self.protocol = json.loads(self.script.PROTOCOL.read_text())
        self.clips = {label: self.root / f"{label}.wav" for label in "AB"}
        for i, path in enumerate(self.clips.values()):
            path.write_bytes(wav_bytes(bytes((i + 1, 0)) * RATE))
        import hashlib
        self.protocol["source_sha256"] = {k: hashlib.sha256(p.read_bytes()).hexdigest() for k, p in self.clips.items()}
        protocol_path = self.root / "protocol.json"
        protocol_path.write_text(json.dumps(self.protocol))
        self.script.PROTOCOL = protocol_path

    def test_plan_is_default_no_key_conversion_budget_write_or_connection(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}), patch.object(self.script, "_prepare_pcm") as prepare, patch.object(self.script, "execute") as execute, patch.object(self.script, "budget_status") as budget, patch("sys.stdout", new_callable=io.StringIO):
            code = self.script.main(["--clip-a", str(self.clips["A"]), "--clip-b", str(self.clips["B"]),
                                     "--output-dir", str(self.root / "output")])
        self.assertEqual(code, 0)
        prepare.assert_not_called()
        execute.assert_not_called()
        budget.assert_not_called()
        self.assertFalse((self.root / "output").exists())

    def test_hash_mismatch_refuses_and_original_protocol_is_not_edited(self):
        self.clips["B"].write_bytes(wav_bytes())
        with self.assertRaisesRegex(BalagError, "hashes differ"):
            self.script.plan(self.clips)
        self.assertEqual(json.loads(self.script.PROTOCOL.read_text()), self.protocol)

    def test_eight_controls_subbudget_privacy_resume_and_separate_artifacts(self):
        env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state"), "OPENAI_API_KEY": "never-show-key"})
        with env:
            authorize_budget(5)
            declared = self.script.plan(self.clips)
            directory = self.root / "output"
            directory.mkdir()
            self.script.prepare(self.clips, directory, declared)
            transports = []

            def connect(key, timeout):
                transport = Transport(Clock())
                transports.append(transport)
                return transport

            with patch("balag.realtime_listener._transport_factory", return_value=connect), patch("sys.stdout", new_callable=io.StringIO):
                report = self.script.execute(directory, declared)
                again = self.script.execute(directory, declared)
            self.assertEqual(report["completed_controls"], 8)
            self.assertEqual(again, report)
            self.assertEqual(len(transports), 8)
            self.assertTrue(all(t.closed for t in transports))
            results = json.loads((directory / "results.json").read_text())
            self.assertEqual([t["id"] for t in results["trials"]], declared["execution_order"])
            self.assertEqual((directory / "results.json").stat().st_mode & 0o777, 0o600)
            self.assertEqual(len(budget_status()["calls"]), 8)
            self.assertLess(budget_status()["accounted_upper_usd"], 1)
            outbound = json.dumps([e for t in transports for e in t.sent])
            for forbidden in ("expected_choice", "expected_low_pulses", "source_sha256", "observe-A", str(self.root)):
                self.assertNotIn(forbidden, outbound)

    def test_prepare_and_audition_step_required_before_execution(self):
        declared = self.script.plan(self.clips)
        with self.assertRaisesRegex(BalagError, "audition"):
            self.script.execute(self.root, declared)


if __name__ == "__main__":
    unittest.main()
