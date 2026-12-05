from contextlib import closing
import hashlib
from http.client import HTTPResponse
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from meta_research import response_meter
from meta_research.response_meter import BudgetRefused, GenerationSlot, ResponseMeter, wire_template_sha256
from orchestrator.budget import Budget
from orchestrator.sdk_probe import SCHEMA
from registry.store import Registry, _json


MODEL = "gpt-6.2-sol"
REQUEST = {"model": MODEL, "store": False, "stream": True,
           "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Return zero."}]}]}


def response(input_tokens=37, output_tokens=7, *, answer=None, response_id="resp_fixture"):
    if answer is None:
        answer = {"result": 0}
    message = {"type": "message", "id": "msg_fixture", "role": "assistant", "status": "completed",
               "content": [{"type": "output_text", "text": _json(answer), "annotations": [], "logprobs": []}]}
    usage = {"input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": input_tokens + output_tokens,
             "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}
    terminal = {"id": response_id, "status": "completed", "model": MODEL, "usage": usage}
    events = [{"type": "response.created", "response": {"id": terminal["id"], "status": "in_progress"}},
              {"type": "response.output_item.done", "item": message, "output_index": 0},
              {"type": "response.completed", "response": terminal}]
    return "".join(f"data: {_json(event)}\n\n" for event in events).encode("utf-8")


class FixtureProvider:
    def __init__(self):
        self.counted = []
        self.sent = []
        self.output = response()
        self.check = None

    def count(self, body, _):
        self.counted.append(body)
        return 37

    def generate(self, body, request_id):
        self.sent.append(body)
        if self.check:
            self.check(body, request_id)
        if isinstance(self.output, Exception):
            raise self.output
        return self.output


class MeterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "ledger.sqlite"
        self.provider = FixtureProvider()
        self.meter = ResponseMeter(self.path, "arm", model=MODEL, token_budget=53, request_budget=2, output_limit=16,
                                   upstream=self.provider)

    def test_reserves_both_resources_before_generation_and_refuses_one_more(self):
        def inside_send(body, request_id):
            with closing(Registry(self.path)) as registry:
                record = registry.get_attempt(request_id)
                self.assertEqual(record["status"], "running")
                fingerprint = hashlib.sha256(_json(body).encode("utf-8")).hexdigest()
                self.assertEqual(record["external_job_id"], f"{request_id}:{fingerprint}")
                self.assertEqual(Budget(registry).remaining("arm"), {"llm_tokens": 0, "requests": 1})

        self.provider.check = inside_send
        self.assertEqual(self.meter.send(REQUEST), self.provider.output)
        self.assertEqual(self.provider.sent[0], {**self.provider.counted[0], "stream": True, "store": False,
                                                "max_output_tokens": 16})
        with self.assertRaisesRegex(BudgetRefused, "budget exceeded"):
            self.meter.send(REQUEST)
        self.assertEqual(len(self.provider.sent), 1)
        with closing(Registry(self.path)) as registry:
            saved, = registry.connection.execute("SELECT result FROM attempts WHERE status='succeeded'").fetchone()
            self.assertEqual(json.loads(saved)["total_tokens"], 44)

    def test_missing_response_keeps_reservation_and_prevents_retry_after_restart(self):
        self.provider.output = OSError("fixture connection lost")
        with self.assertRaises(OSError):
            self.meter.send(REQUEST)
        reopened = ResponseMeter(self.path, "arm", model=MODEL, token_budget=53, request_budget=2, output_limit=16,
                                 upstream=self.provider)
        with self.assertRaisesRegex(BudgetRefused, "unresolved usage"):
            reopened.send(REQUEST)
        with closing(Registry(self.path)) as registry:
            self.assertEqual(Budget(registry).remaining("arm"), {"llm_tokens": 0, "requests": 1})
            self.assertEqual(registry.connection.execute("SELECT actual_json FROM budget_reservations").fetchone(), (None,))
        self.assertEqual(len(self.provider.sent), 1)

    def test_overrun_is_recorded_and_stops_new_requests(self):
        self.provider.output = response(output_tokens=17)
        with self.assertRaisesRegex(ValueError, "differs from its admitted bound"):
            self.meter.send(REQUEST)
        with closing(Registry(self.path)) as registry:
            self.assertEqual(Budget(registry).remaining("arm"), {"llm_tokens": -1, "requests": 1})
        with self.assertRaises(BudgetRefused):
            self.meter.send(REQUEST)
        self.assertEqual(len(self.provider.sent), 1)

    def test_output_limit_and_input_count_can_refuse_before_generation(self):
        request = dict(REQUEST, max_output_tokens=33)
        with self.assertRaisesRegex(BudgetRefused, "budget exceeded"):
            meter = ResponseMeter(self.path, "other-arm", model=MODEL, token_budget=60, request_budget=2,
                                  output_limit=40, upstream=self.provider)
            meter.send(request)
        self.assertEqual(len(self.provider.counted), 1)
        self.assertEqual(self.provider.sent, [])

    def test_duplicate_provider_response_preserves_both_reservations(self):
        meter = ResponseMeter(self.path, "other-arm", model=MODEL, token_budget=159, request_budget=3, output_limit=16,
                              upstream=self.provider)
        meter.send(REQUEST)
        with self.assertRaisesRegex(ValueError, "repeated a response identity"):
            meter.send(REQUEST)
        with self.assertRaises(BudgetRefused):
            meter.send(REQUEST)
        with closing(Registry(self.path)) as registry:
            self.assertEqual(Budget(registry).remaining("other-arm"), {"llm_tokens": 53, "requests": 1})
        self.assertEqual(len(self.provider.sent), 2)

    def test_refuses_server_side_conversation_and_tools_before_counting(self):
        for request in (dict(REQUEST, previous_response_id="resp_unknown"), dict(REQUEST, tools=[{"type": "web_search"}])):
            with self.assertRaises(BudgetRefused):
                self.meter.send(request)
        self.assertEqual(self.provider.counted, [])
        self.assertEqual(self.provider.sent, [])

    def test_slot_binds_prompt_schema_and_attempt_before_sending(self):
        slot = GenerationSlot("fixed-trial", "Return zero.", SCHEMA, time.monotonic() + 5)
        schema = {"format": {"type": "json_schema", "strict": True, "schema": SCHEMA}}
        for bad in (REQUEST, dict(REQUEST, text=schema, input=[{"type": "message", "role": "user",
                                                                 "content": [{"type": "input_text", "text": "wrong"}]}])):
            with self.assertRaisesRegex(BudgetRefused, "prompt or schema"):
                self.meter.send(bad, slot=slot)
        self.assertEqual(self.provider.counted, [])
        self.meter.send(dict(REQUEST, text=schema), slot=slot)
        with self.assertRaisesRegex(BudgetRefused, "already consumed"):
            self.meter.send(dict(REQUEST, text=schema), slot=slot)
        self.assertEqual(len(self.provider.sent), 1)

    def test_wire_template_replaces_exactly_one_user_text_without_mutating_payload(self):
        user = REQUEST["input"][0]
        developer = dict(user, role="developer")
        payload, _ = response_meter._payload(dict(REQUEST, input=[developer, user]), MODEL, 16)
        original = _json(payload)
        sentinel = dict(user, content=[{"type": "input_text", "text": None}])
        expected = dict(payload, input=[developer, sentinel])
        self.assertEqual(wire_template_sha256(payload, "Return zero."), hashlib.sha256(_json(expected).encode()).hexdigest())
        self.assertEqual(_json(payload), original)
        with self.assertRaisesRegex(BudgetRefused, "exactly one"):
            wire_template_sha256(payload, "Missing prompt.")
        with self.assertRaisesRegex(BudgetRefused, "exactly one"):
            wire_template_sha256(dict(payload, input=[user, developer, user]), "Return zero.")

    def test_slot_checks_frozen_template_before_counting(self):
        schema = {"format": {"type": "json_schema", "strict": True, "schema": SCHEMA}}
        developer = {"type": "message", "role": "developer",
                     "content": [{"type": "input_text", "text": "Follow the rubric."}]}
        capture = dict(REQUEST, text=schema, input=[developer, *REQUEST["input"]], instructions="Fixed instructions.")
        payload, _ = response_meter._payload(capture, MODEL, 16)
        prompt = "Return one."
        user = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": prompt}]}
        request = dict(capture, input=[developer, user])
        slot = GenerationSlot("template-slot", prompt, SCHEMA, time.monotonic() + 5,
                              template_sha256=wire_template_sha256(payload, "Return zero."))
        for changed in (dict(request, instructions="Changed instructions."), dict(request, input=[user, developer])):
            with self.assertRaisesRegex(BudgetRefused, "provider input template"):
                self.meter.send(changed, slot=slot)
        self.assertEqual(self.provider.counted, [])
        self.assertEqual(self.provider.sent, [])
        self.assertEqual(self.meter.send(request, slot=slot), self.provider.output)
        with closing(Registry(self.path)) as registry:
            result = registry.get_attempt(slot.id)["result"]
            self.assertEqual(result["answer_sha256"], hashlib.sha256(_json({"result": 0}).encode()).hexdigest())

    def test_completed_response_without_structured_answer_retains_usage_and_fails_slot(self):
        request = dict(REQUEST, text={"format": {"type": "json_schema", "strict": True, "schema": SCHEMA}})
        payload, _ = response_meter._payload(request, MODEL, 16)
        slot = GenerationSlot("missing-answer", "Return zero.", SCHEMA, time.monotonic() + 5,
                              template_sha256=wire_template_sha256(payload, "Return zero."))
        self.provider.output = b"\n\n".join(line for line in self.provider.output.split(b"\n\n")
                                             if b"response.output_item.done" not in line)
        with self.assertRaisesRegex(ValueError, "unique structured answer"):
            self.meter.send(request, slot=slot)
        with closing(Registry(self.path)) as registry:
            attempt = registry.get_attempt(slot.id)
            self.assertEqual(attempt["status"], "failed")
            self.assertIsNone(attempt["result"]["answer_sha256"])
            self.assertEqual(attempt["result"]["total_tokens"], 44)
            self.assertEqual(Budget(registry).remaining("arm"), {"llm_tokens": 0, "requests": 1})

    def test_slot_deadline_during_count_prevents_generation(self):
        request = dict(REQUEST, text={"format": {"type": "json_schema", "strict": True, "schema": SCHEMA}})
        slot = GenerationSlot("short-slot", "Return zero.", SCHEMA, 1)
        with patch.object(response_meter, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 2]))):
            with self.assertRaisesRegex(BudgetRefused, "deadline elapsed"):
                self.meter.send(request, slot=slot)
        self.assertEqual(self.provider.sent, [])
        with closing(Registry(self.path)) as registry:
            self.assertEqual(Budget(registry).remaining("arm"), {"llm_tokens": 53, "requests": 2})

    def test_late_terminal_usage_is_retained_without_accepting_the_response(self):
        request = dict(REQUEST, text={"format": {"type": "json_schema", "strict": True, "schema": SCHEMA}})
        slot = GenerationSlot("late-slot", "Return zero.", SCHEMA, 1)
        with patch.object(response_meter, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 0, 0, 2]))):
            with self.assertRaisesRegex(BudgetRefused, "response arrived after"):
                self.meter.send(request, slot=slot)
        with closing(Registry(self.path)) as registry:
            row = registry.get_attempt(slot.id)
            self.assertEqual(row["status"], "interrupted")
            self.assertEqual(row["result"]["total_tokens"], 44)
            self.assertEqual(Budget(registry).remaining("arm"), {"llm_tokens": 0, "requests": 1})

    @unittest.skipUnless(os.getenv("NUMERAI_TEST_META_PROVIDER") == "1", "local Codex provider integration is opt-in")
    def test_sdk_uses_the_meter_and_cannot_send_after_exhaustion(self):
        from meta_research.meter_probe import exercise_sdk

        self.assertEqual(exercise_sdk(self.path.parent / "allowed", self.meter),
                         {"input_tokens": 37, "output_tokens": 7, "total_tokens": 44})
        with self.assertRaises(RuntimeError):
            exercise_sdk(self.path.parent / "blocked", self.meter)
        self.assertEqual(len(self.provider.sent), 1)


class OpenAITransportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "provider.sqlite"
        self.meter = ResponseMeter(self.path, "http-arm", model=MODEL, token_budget=106, request_budget=1,
                                   output_limit=16, upstream=None)
        self.meter.upstream = self.open_transport()
        self.count = b'{"object":"response.input_tokens","input_tokens":37}'

    def open_transport(self, request_budget=1):
        return response_meter.OpenAIResponses("fixture-secret", path=self.path, study_arm="http-arm",
                                             request_budget=request_budget)

    def http_response(self, body, content_type, supplier_id, *, length=None, status=200):
        length = len(body) if length is None else length
        header_id = "" if supplier_id is None else f"x-request-id: {supplier_id}\r\n"
        header = (f"HTTP/1.1 {status} Test\r\nContent-Type: {content_type}\r\n"
                  f"Content-Length: {length}\r\n{header_id}\r\n").encode("ascii")
        socket = Mock()
        socket.makefile.return_value = BytesIO(header + body)
        result = HTTPResponse(socket)
        result.begin()
        return result

    def trace(self):
        with closing(Registry(self.path)) as registry:
            return registry.connection.execute(
                "SELECT operation, state, http_status, provider_request_id, response_sha256 "
                "FROM provider_http_requests ORDER BY operation"
            ).fetchall()

    def test_reserves_and_records_count_and_generation_at_the_https_boundary(self):
        generation = response()
        connection = Mock()
        connection.getresponse.side_effect = [
            self.http_response(self.count, "application/json", "req_count"),
            self.http_response(generation, "text/event-stream", "req_generation"),
        ]
        visited = []

        def inside_request(method, path, *, body, headers):
            self.assertEqual(method, "POST")
            request_id = headers["X-Client-Request-Id"]
            with closing(Registry(self.path)) as registry:
                row = registry.connection.execute(
                    "SELECT operation, state, request_sha256, input_sha256 FROM provider_http_requests "
                    "WHERE client_request_id=?", (request_id,)
                ).fetchone()
                self.assertEqual(row[1], "dispatching")
                self.assertEqual(row[2], hashlib.sha256(body).hexdigest())
                visited.append((path, request_id, row[3]))

        connection.request.side_effect = inside_request
        with patch.object(response_meter, "HTTPSConnection", return_value=connection) as factory:
            self.assertEqual(self.meter.send(REQUEST), generation)
        self.assertEqual(factory.call_count, 2)
        factory.assert_called_with("api.openai.com", timeout=30)
        self.assertEqual([item[0] for item in visited], ["/v1/responses/input_tokens", "/v1/responses"])
        self.assertEqual(visited[0][1], "count-" + visited[1][1])
        self.assertEqual(visited[0][2], visited[1][2])
        self.assertEqual(self.trace(), [
            ("count", "received", 200, "req_count", hashlib.sha256(self.count).hexdigest()),
            ("generate", "received", 200, "req_generation", hashlib.sha256(generation).hexdigest()),
        ])
        for secret in (b"fixture-secret", b"Return zero."):
            self.assertNotIn(secret, self.path.read_bytes())

    def test_count_with_no_response_keeps_its_allowance_consumed_after_restart(self):
        connection = Mock()
        connection.getresponse.side_effect = TimeoutError("fixture timeout")
        with patch.object(response_meter, "HTTPSConnection", return_value=connection) as factory:
            with self.assertRaises(TimeoutError):
                self.meter.send(REQUEST)
            self.assertEqual(self.trace(), [("count", "unknown", None, None, None)])
            self.meter.upstream = self.open_transport()
            with self.assertRaisesRegex(BudgetRefused, "HTTP request budget"):
                self.meter.send(REQUEST)
            self.meter.upstream = self.open_transport(request_budget=2)
            with self.assertRaisesRegex(ValueError, "budget"):
                self.meter.send(REQUEST)
            factory.assert_called_once()
        with closing(Registry(self.path)) as registry:
            self.assertEqual(Budget(registry).remaining("http-arm"), {"llm_tokens": 106, "requests": 1})

    def test_truncated_generation_retains_ids_and_generation_reservation(self):
        connection = Mock()
        connection.getresponse.side_effect = [
            self.http_response(self.count, "application/json", "req_count"),
            self.http_response(b"truncated body", "text/event-stream", "req_generation", length=64),
        ]
        with patch.object(response_meter, "HTTPSConnection", return_value=connection) as factory:
            with self.assertRaisesRegex(OSError, "length does not match"):
                self.meter.send(REQUEST)
            with self.assertRaisesRegex(BudgetRefused, "unresolved usage"):
                self.meter.send(REQUEST)
            self.assertEqual(factory.call_count, 2)
        self.assertEqual(self.trace()[-1], ("generate", "unknown", 200, "req_generation", None))
        with closing(Registry(self.path)) as registry:
            self.assertEqual(Budget(registry).remaining("http-arm"), {"llm_tokens": 53, "requests": 0})
