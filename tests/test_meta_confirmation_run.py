from contextlib import closing, redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from meta_research import response_meter, selection_run as selection
from meta_research.evaluation_summary import summarize_evaluation
from meta_research.evaluator_attestation import NAMESPACE
from meta_research.evaluator_review import prepare_evaluation, record_evaluation
from meta_research.selection_audit import audit_selection
from meta_research.suite_ledger import SuiteLedger, _cases, _digest, _exposure_keys
from registry.store import _json
from test_meta_metered_selection import fixture_path
from test_meta_response_meter import FixtureProvider, MODEL, response


SENTINEL = "fixture-preflight-only"


class ConfirmationProvider(FixtureProvider):
    def __init__(self, api_key):
        if api_key != SENTINEL:
            raise ValueError("confirmation test requires the dummy preflight key")
        super().__init__()

    def generate(self, body, request_id):
        prompt, = [part["text"] for item in body["input"] if item["role"] == "user" for part in item["content"]
                   if part.get("text", "").startswith(selection.INSTRUCTIONS)]
        header, case_json = prompt.split("\nCase data:\n", 1)
        method = header.removeprefix(selection.INSTRUCTIONS + "\n")
        case = json.loads(case_json)
        if "question" in case or method == selection.METHODS["candidate"]:
            choice = "A"
        elif method == selection.METHODS["control"]:
            choice = "B"
        else:
            raise ValueError("unexpected fixture prompt")
        self.output = response(answer={"choice": choice}, response_id="resp_" + request_id)
        return super().generate(body, request_id)


def confirmation_worker(request_file):
    with (patch.object(selection, "OpenAIResponses", ConfirmationProvider),
          patch.object(response_meter, "HTTPSConnection", side_effect=AssertionError("network is forbidden in this test"))):
        selection._worker(request_file)


def fixture_statements(report, directory):
    # The fake provider is the source of these records for this integration test.
    stage, study = report["stage"], report["study_id"]
    usage = {"version": 1, "study_id": study, "stage": stage, "complete": True,
             "responses": [{field: row["provider_usage"][field]
                            for field in ("response_id", "input_tokens", "output_tokens", "total_tokens")}
                           for row in report["observations"]]}
    files = {name: directory.parent / f"{stage}-{name}.txt" for name in ("boundary", "independent_suite")}
    files["usage"] = directory.parent / f"{stage}-usage.json"
    files["usage"].write_text(_json(usage), encoding="utf-8")
    files["boundary"].write_bytes(f"fixture Docker execution inspected for {study} {stage}\n".encode())
    files["independent_suite"].write_bytes(f"fixture pack source commitments inspected for {study} {stage}\n".encode())
    return files


def sign(key, message):
    signed = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", NAMESPACE],
                            input=message, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10)
    return signed.stdout.decode("ascii")


def stage_record(ledger, study, stage):
    return ledger.connection.execute(
        "SELECT s.result, s.completed_at, a.attestation FROM stages s JOIN stage_attestations a "
        "USING (study_id, stage) WHERE s.study_id=? AND s.stage=?", (study, stage)).fetchone()


@unittest.skipUnless(shutil.which("ssh-keygen"), "local OpenSSH is needed to attest the fixture")
@unittest.skipUnless(os.getenv("NUMERAI_TEST_META_ISOLATION_IMAGE"), "fixed Linux SDK image is opt-in")
class ConfirmationRunTests(unittest.TestCase):
    def test_only_signed_selection_releases_one_independently_auditable_confirmation(self):
        worker = selection.WORKER.replace(
            "from meta_research.selection_run import _worker",
            "from pathlib import Path\n"
            "sys.path.insert(0, str(Path.cwd() / 'tests'))\n"
            "from test_meta_confirmation_run import confirmation_worker as _worker")
        self.assertNotEqual(worker, selection.WORKER, "fixture must replace the worker entry point")
        with (tempfile.TemporaryDirectory() as directory,
              patch.dict(os.environ, NUMERAI_META_OPENAI_API_KEY=SENTINEL),
              patch.object(selection, "WORKER", worker),
              patch.object(response_meter, "HTTPSConnection", side_effect=AssertionError("network is forbidden in this test"))):
            self.exercise(Path(directory))

    def exercise(self, root):
        context_path = root / "model-context.json"
        initial_context = {"provider": "local_meter", "meter_backend": "openai", "model": MODEL,
                           "effort": "low", "cli_version": selection.SDK_VERSION,
                           "isolation_image": os.environ["NUMERAI_TEST_META_ISOLATION_IMAGE"]}
        context_path.write_text(_json(initial_context), encoding="utf-8")
        context = selection.snapshot_context(context_path, root / "snapshot")
        key = root / "test-evaluator"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        public_key = " ".join(key.with_suffix(".pub").read_text(encoding="ascii").split()[:2])
        policy = {"public_key": public_key, "minimum_candidate_gain": 1}
        selection_pack = fixture_path("selection", "fixture-selection")
        confirmation_pack = fixture_path("confirmation", "fixture-confirmation")
        sealed = root / "sealed-confirmation.json"
        sealed.write_text(_json(confirmation_pack), encoding="utf-8")
        selection_sources = _exposure_keys(_cases(selection_pack["cases"]))
        confirmation_sources = _exposure_keys(_cases(confirmation_pack["cases"]))
        self.assertFalse(selection_sources & confirmation_sources)
        suite_path = root / "suite.sqlite"
        selection_root, confirmation_root = root / "selection", root / "confirmation"
        with closing(SuiteLedger(suite_path)) as ledger:
            study = selection.register(ledger, selection_pack, confirmation_pack, context,
                                       _digest("synthetic model holdout"), evaluation=policy)
            selected = selection.run(ledger, study, selection_pack, context, selection_root)
            audited = audit_selection(suite_path, study, selection_pack, context, selection_root)
            self.assertEqual(audited["candidate_gain"], 2)
            self.assertEqual(ledger._seen(), selection_sources)
            selected_args = (suite_path, study, selection_pack, context, selection_root)
            selected_inputs = {"stage": "selection", **fixture_statements(selected, selection_root)}
            prepared = prepare_evaluation(*selected_args, **selected_inputs)
            self.assertEqual(stage_record(ledger, study, "selection"), (None, None, None))

            opens = []
            real_open = Path.open

            def count_pack_open(path, *args, **kwargs):
                if path == sealed:
                    opens.append(path)
                return real_open(path, *args, **kwargs)

            with patch.object(Path, "open", count_pack_open):
                argv = ["selection_run", str(suite_path), str(root / "snapshot" / "context.json"),
                        "confirm", study, str(sealed), str(root / "unsigned")]
                stderr = io.StringIO()
                with patch.object(sys, "argv", argv), redirect_stderr(stderr), self.assertRaises(SystemExit) as refused:
                    selection.main()
                self.assertEqual(refused.exception.code, 1)
                self.assertRegex(stderr.getvalue(), "completed selection|attestation|attested|signature")
                self.assertEqual(opens, [])
                self.assertEqual(ledger._seen(), selection_sources)
                self.assertFalse((root / "unsigned" / "provider.sqlite").exists())

                selection_signature = sign(key, prepared["message"])
                self.assert_rejects_wrong_usage(ledger, selected_args, selected_inputs, selection_signature)
                for name in ("boundary", "independent_suite"):
                    with self.subTest(changed_statement=name):
                        changed = selected_inputs[name].with_suffix(".changed.txt")
                        changed.write_bytes(selected_inputs[name].read_bytes() + b"fixture statement amendment\n")
                        self.assert_rejects_signature(ledger, selected_args, {**selected_inputs, name: changed},
                                                      selection_signature)
                self.assert_records_evaluation(ledger, selected_args, selected_inputs, prepared, selection_signature)

                with patch.dict(os.environ):
                    os.environ.pop("NUMERAI_META_OPENAI_API_KEY")
                    with self.assertRaisesRegex(ValueError, "NUMERAI_META_OPENAI_API_KEY"):
                        selection.run_confirmation(ledger, study, sealed, context, root / "no-key")
                self.assertEqual(opens, [])
                self.assertEqual(ledger._seen(), selection_sources)

                confirmed = selection.run_confirmation(ledger, study, sealed, context, confirmation_root)
                self.assertEqual(opens, [sealed])
                with self.assertRaisesRegex(ValueError, "reserv|releas|already"):
                    selection.run_confirmation(ledger, study, sealed, context, root / "repeat")
                self.assertEqual(opens, [sealed])

            self.assertEqual(ledger._seen(), selection_sources | confirmation_sources)
            self.assertEqual(stage_record(ledger, study, "confirmation"), (None, None, None))

        self.assertEqual(confirmed["status"], "observed")
        self.assertEqual(confirmed["stage"], "confirmation")
        self.assertIs(confirmed["usage_complete"], False)
        self.assertIs(confirmed["eligible"], False)
        self.assertEqual({row["task_id"] for row in confirmed["observations"]}, {case["id"] for case in confirmation_pack["cases"]})
        self.assertEqual(len({slot for report in (selected, confirmed) for slot in report["metering"]["arms"].values()}), 4)
        all_rows = selected["observations"] + confirmed["observations"]
        self.assertEqual(len({row["provider_slot"] for row in all_rows}), 8)
        self.assertEqual(len({row["provider_usage"]["response_id"] for row in all_rows}), 8)
        self.assertTrue(all(row["container_exit_confirmed"] is True for row in confirmed["observations"]))
        provider_path = confirmation_root / "provider.sqlite"
        before = suite_path.read_bytes(), provider_path.read_bytes()
        audited_confirmation = audit_selection(suite_path, study, confirmation_pack, context, confirmation_root,
                                               stage="confirmation")
        self.assertEqual(audited_confirmation["status"], "reconciled")
        self.assertEqual(audited_confirmation["stage"], "confirmation")
        self.assertIs(audited_confirmation["confirmation_reserved"], True)
        self.assertEqual(audited_confirmation["candidate_gain"], 2)
        self.assertIs(audited_confirmation["usage_complete"], False)
        self.assertIs(audited_confirmation["eligible"], False)
        self.assertEqual(audited_confirmation["totals"]["control"]["trials"], 2)
        self.assertEqual(audited_confirmation["totals"]["candidate"]["trials"], 2)
        self.assertEqual(before, (suite_path.read_bytes(), provider_path.read_bytes()))

        confirmed_args = (suite_path, study, confirmation_pack, context, confirmation_root)
        confirmed_inputs = {"stage": "confirmation", **fixture_statements(confirmed, confirmation_root)}
        prepared_confirmation = prepare_evaluation(*confirmed_args, **confirmed_inputs)
        self.assertNotEqual(prepared["message"], prepared_confirmation["message"])
        with closing(SuiteLedger(suite_path)) as ledger:
            self.assert_rejects_signature(ledger, confirmed_args, confirmed_inputs, selection_signature)
            confirmation_signature = sign(key, prepared_confirmation["message"])
            self.assert_records_evaluation(ledger, confirmed_args, confirmed_inputs, prepared_confirmation,
                                           confirmation_signature)

        before_summary = suite_path.read_bytes()
        summary = summarize_evaluation(suite_path, study)
        self.assertEqual(summary["status"], "verified")
        self.assertIs(summary["eligible"], False)
        for stage, evaluation in (("selection", prepared), ("confirmation", prepared_confirmation)):
            self.assertEqual(summary[stage]["candidate_gain"], 2)
            for arm in ("control", "candidate"):
                self.assertEqual(summary[stage][arm], evaluation["comparison"][arm])
        self.assertEqual(suite_path.read_bytes(), before_summary)

    def assert_rejects_wrong_usage(self, ledger, args, inputs, signature):
        usage = json.loads(inputs["usage"].read_bytes())
        usage["responses"][0]["input_tokens"] += 1
        usage["responses"][0]["total_tokens"] += 1
        wrong = inputs["usage"].with_name("wrong-usage.json")
        wrong.write_text(_json(usage), encoding="utf-8")
        modified = {**inputs, "usage": wrong}
        with self.assertRaisesRegex(ValueError, "usage|token"):
            prepare_evaluation(*args, **modified)
        with self.assertRaisesRegex(ValueError, "usage|token"):
            record_evaluation(*args, signature, **modified)
        self.assertEqual(stage_record(ledger, args[1], inputs["stage"]), (None, None, None))

    def assert_rejects_signature(self, ledger, args, inputs, signature):
        with self.assertRaisesRegex(ValueError, "signature"):
            record_evaluation(*args, signature, **inputs)
        self.assertEqual(stage_record(ledger, args[1], inputs["stage"]), (None, None, None))

    def assert_records_evaluation(self, ledger, args, inputs, prepared, signature):
        result = record_evaluation(*args, signature, **inputs)
        self.assertEqual(result, prepared["comparison"])
        self.assertEqual((result["control"]["success_count"], result["candidate"]["success_count"]), (0, 2))
        self.assertEqual((result["control"]["usage"]["llm_tokens"], result["candidate"]["usage"]["llm_tokens"]), (88, 88))
        saved, completed, attestation = stage_record(ledger, args[1], inputs["stage"])
        self.assertEqual(json.loads(saved), result)
        self.assertTrue(completed)
        self.assertEqual(json.loads(attestation)["proof"], prepared["proof"])
