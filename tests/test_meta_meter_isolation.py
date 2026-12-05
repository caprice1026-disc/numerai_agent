import os
from pathlib import Path
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from meta_research import meter_isolation, response_meter
from meta_research.meter_isolation import _decode, run_probe
from meta_research.response_meter import ResponseMeter
from test_meta_response_meter import FixtureProvider, MODEL


def exercise(root, image):
    fixture = FixtureProvider()
    capture = run_probe(root / "capture", image, MODEL)
    meter = ResponseMeter(root / "ledger.sqlite", "isolated-fixture", model=MODEL, token_budget=53,
                          request_budget=2, output_limit=16, upstream=fixture)
    wrong = run_probe(root / "wrong-input", image, MODEL, meter=meter, wire_sha256="0" * 64)
    observed = run_probe(root / "admitted", image, MODEL, meter=meter, wire_sha256=capture["wire_sha256"])
    refused = run_probe(root / "budget-refusal", image, MODEL, meter=meter, wire_sha256=capture["wire_sha256"])
    return (capture, wrong, observed, refused), fixture


class IsolatedMeterTests(unittest.TestCase):
    def test_rejects_partial_or_non_object_frames(self):
        for frame in (b'{"kind":"request"}', b"[]\n", b""):
            with self.subTest(frame=frame), self.assertRaises(ValueError):
                _decode(frame)

    def test_creation_timeout_recovers_only_a_container_with_the_trial_label(self):
        for same_label in (True, False):
            with self.subTest(same_label=same_label), tempfile.TemporaryDirectory() as directory:
                with (patch.object(meter_isolation, "_docker", side_effect=subprocess.TimeoutExpired("create", 1)) as create,
                      patch.object(meter_isolation, "_listed_container") as lookup,
                      patch.object(meter_isolation, "_remove") as remove):

                    def listed(name):
                        args = create.call_args.args
                        self.assertEqual(name, args[args.index("--name") + 1])
                        label = args[args.index("--label") + 1].split("=", 1)[1]
                        return {"labels": {"numerai.isolated_sources": label if same_label else "mismatched"}}

                    lookup.side_effect = listed
                    with self.assertRaises(TimeoutError), meter_isolation.isolated_container(
                            Path(directory) / "trial", "sha256:" + "a" * 64, MODEL, time.monotonic() + 60):
                        self.fail("a failed create must not start the trial")
                    if same_label:
                        remove.assert_called_once_with(lookup.call_args.args[0])
                    else:
                        remove.assert_not_called()

    @unittest.skipUnless(os.getenv("NUMERAI_TEST_META_ISOLATION_IMAGE"), "fixed Linux SDK image is opt-in")
    def test_linux_sdk_can_generate_only_via_frozen_host_meter(self):
        with tempfile.TemporaryDirectory() as directory:
            reports, fixture = exercise(Path(directory), os.environ["NUMERAI_TEST_META_ISOLATION_IMAGE"])
        capture, wrong, observed, refused = reports
        self.assertEqual([report["admitted"] for report in reports], [False, False, True, False])
        self.assertTrue(all(report["container_exit_confirmed"] and not report["usage_complete"] for report in reports))
        self.assertEqual({report["wire_sha256"] for report in reports}, {capture["wire_sha256"]})
        self.assertEqual({tuple(report["sdk"]["interfaces"]) for report in reports}, {("lo",)})
        self.assertEqual(observed["sdk"]["usage"], {"input_tokens": 37, "output_tokens": 7, "total_tokens": 44})
        self.assertEqual((wrong["sdk"]["status"], refused["sdk"]["status"]), ("refused", "refused"))
        self.assertEqual(len(fixture.sent), 1)
        self.assertEqual(len(fixture.counted), 1)

    @unittest.skipUnless(os.getenv("NUMERAI_TEST_META_ISOLATION_IMAGE"), "fixed Linux SDK image is opt-in")
    def test_deadline_expires_while_host_is_counting(self):
        from contextlib import closing

        from registry.store import Registry

        expired = False

        def monotonic():
            return time.monotonic() + (120 if expired else 0)

        class DeadlineCount(FixtureProvider):
            def count(self, body, request_id):
                nonlocal expired
                value = super().count(body, request_id)
                expired = True
                return value

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = os.environ["NUMERAI_TEST_META_ISOLATION_IMAGE"]
            capture = run_probe(root / "capture", image, MODEL)
            fixture = DeadlineCount()
            path = root / "deadline.sqlite"
            meter = ResponseMeter(path, "deadline-fixture", model=MODEL, token_budget=53,
                                  request_budget=1, output_limit=16, upstream=fixture)
            clock = SimpleNamespace(monotonic=monotonic)
            with (patch.object(meter_isolation, "time", clock), patch.object(response_meter, "time", clock),
                  self.assertRaises(TimeoutError)):
                run_probe(root / "timeout", image, MODEL, meter=meter, wire_sha256=capture["wire_sha256"])
            with closing(Registry(path)) as registry:
                self.assertEqual(registry.connection.execute("SELECT status FROM attempts").fetchall(), [("cancelled",)])
                self.assertEqual(registry.connection.execute("SELECT COUNT(*) FROM budget_reservations").fetchone(), (0,))
        self.assertEqual(len(fixture.counted), 1)
        self.assertEqual(fixture.sent, [])
