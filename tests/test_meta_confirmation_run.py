from contextlib import closing, redirect_stderr
import hashlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from meta_research import response_meter, selection_run as selection
from meta_research.evaluator_attestation import NAMESPACE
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


def finish_fixture_selection(ledger, report):
    reservation = report["reservation"]
    # Complete only the synthetic evaluator's inputs from the reconciled fixture receipts.
    arms = [
        {"method_sha256": reservation["methods"][method], "conditions": reservation["conditions"],
         "budget": reservation["budget"],
         "observations": [{"task_id": row["task_id"], "seed": row["seed"], "success": row["success"],
                           "llm_tokens": row["provider_usage"]["total_tokens"],
                           "wall_seconds": math.ceil(row["wall_seconds"]), "trials": 1,
                           "usage_complete": True, "constraint_violation": False}
                          for row in report["observations"] if row["method"] == method]}
        for method in ("control", "candidate")
    ]
    return ledger.finish(report["study_id"], "selection", *arms)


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
            result = finish_fixture_selection(ledger, selected)
            self.assertEqual((result["control"]["success_count"], result["candidate"]["success_count"]), (0, 2))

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
                self.assertRegex(stderr.getvalue(), "attestation|attested|signature")
                self.assertEqual(opens, [])
                self.assertEqual(ledger._seen(), selection_sources)
                self.assertFalse((root / "unsigned" / "provider.sqlite").exists())

                proof = {"scoring_sha256": _digest(audited),
                         "authoritative_usage_sha256": hashlib.sha256((selection_root / "provider.sqlite").read_bytes()).hexdigest(),
                         "execution_boundary_sha256": audited["execution_sha256"],
                         "independent_suite_sha256": selected["reservation"]["suite"]["data_sha256"]}
                message = ledger.attestation_payload(study, "selection", proof)
                signed = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", NAMESPACE],
                                        input=message, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        check=True, timeout=10)
                ledger.attest(study, "selection", proof, signed.stdout.decode("ascii"))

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
            self.assertEqual(ledger.connection.execute(
                "SELECT result, completed_at FROM stages WHERE study_id=? AND stage='confirmation'", (study,)
            ).fetchall(), [(None, None)])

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
