from contextlib import closing, redirect_stderr
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from meta_research import response_meter, selection_run as selection
from meta_research.evaluation_summary import summarize_evaluation
from meta_research.evaluator_attestation import NAMESPACE
from meta_research.evaluator_review import prepare_evaluation, record_evaluation
from meta_research.exploratory import SCHEMA as CHOICE_SCHEMA
from meta_research.real_case_shadow import SCHEMA as RESEARCH_SCHEMA
from meta_research.selection_audit import audit_selection
from meta_research.selection_profiles import RESEARCH_EVIDENCE_PROFILE
from meta_research.suite_ledger import SuiteLedger, _cases, _digest, _exposure_keys
from registry.store import _json
from test_meta_metered_selection import fixture_path
from test_meta_response_meter import MODEL, response


SENTINEL = "fixture-preflight-only"
COMMITMENT_NAMESPACE = "numerai-meta-confirmation-commitment"
RESEARCH_PROFILE = "research-evidence-v1"


def research_classification(case):
    baseline, candidate = case["baseline_mean_corr"], case["candidate_mean_corr"]
    higher = "baseline" if baseline > candidate else "candidate" if candidate > baseline else "equal"
    return {"higher_observed_mean": higher, "promotion": "defer", "evaluation_exposure": "exposed",
            "job_usage": "incomplete"}


def research_pack(stage):
    cases, answers = [], {}
    means = ((0.12, 0.07), (0.10, 0.13)) if stage == "selection" else ((0.09, 0.09), (-0.01, 0.08))
    for index, (baseline, candidate) in enumerate(means, start=1):
        task = f"{stage}-research-{index}"
        inputs = {"fixture_case": task, "baseline_mean_corr": baseline, "candidate_mean_corr": candidate,
                  "validation_days": 3, "candidate_better_days": index, "baseline_better_days": 3 - index,
                  "comparison": "Same frozen synthetic validation rows, scoring and seed.",
                  "data_exposure": "already used for research", "historical_availability": "not verified",
                  "independent_holdout": "not established", "job_wall_seconds": None,
                  "trial_controller_hash_at_start": "not recorded"}
        key = {**research_classification(inputs), "salt": _digest([task, "synthetic rubric"])}
        cases.append({"id": task, "input": inputs, "source_sha256": _digest([task, "synthetic source"]),
                      "rubric_sha256": _digest({"protocol": "research evidence v1", "key": key})})
        answers[task] = key
    return {"cases": cases, "answers": answers}


def fixture_answer(body):
    prompt, = [part["text"] for item in body["input"] if item["role"] == "user" for part in item["content"]
               if "\nCase data:\n" in part.get("text", "")]
    header, case_json = prompt.split("\nCase data:\n", 1)
    case = json.loads(case_json)
    method, = [name for name, text in selection.METHODS.items() if header.endswith(text)]
    schema = body["text"]["format"]["schema"]
    if schema == CHOICE_SCHEMA:
        return {"choice": "A" if "question" in case or method == "candidate" else "B"}
    if schema != RESEARCH_SCHEMA:
        raise ValueError("unexpected fixture schema")
    answer = research_classification(case)
    if "fixture_case" in case and method == "control":
        answer["promotion"] = "promote_baseline"
    return {**answer, "reason": "Synthetic provider fixture response."}


class ConfirmationHTTPResponse:
    status = 200

    def __init__(self, data, content_type, request_id):
        self.data = io.BytesIO(data)
        self.headers = {"content-type": content_type, "content-length": str(len(data)), "x-request-id": request_id}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def getheader(self, name, default=None):
        return self.headers.get(name.lower(), default)

    def read(self, limit):
        if type(limit) is not int or limit <= 0:
            raise AssertionError("provider response fixture must have a read limit")
        return self.data.read(limit)

    def close(self):
        self.data.close()


class ConfirmationHTTPSConnection:
    def __init__(self, host, *, timeout):
        if host != "api.openai.com" or timeout <= 0:
            raise AssertionError("unexpected provider connection")
        self.fixture = None

    def request(self, method, path, body, headers):
        headers = {name.lower(): value for name, value in headers.items()}
        if method != "POST" or headers.get("authorization") != "Bearer " + SENTINEL or self.fixture is not None:
            raise AssertionError("unexpected provider request")
        request_id = headers["x-client-request-id"]
        provider_id = "req_" + hashlib.sha256(f"{path}:{request_id}".encode("ascii")).hexdigest()[:32]
        if path == "/v1/responses/input_tokens":
            content_type = "application/json"
            data = _json({"object": "response.input_tokens", "input_tokens": 37}).encode("utf-8")
        elif path == "/v1/responses":
            content_type = "text/event-stream"
            data = response(answer=fixture_answer(json.loads(body)), response_id="resp_" + request_id)
        else:
            raise AssertionError("unexpected provider endpoint")
        if headers.get("accept") != content_type:
            raise AssertionError("unexpected provider response type")
        self.fixture = ConfirmationHTTPResponse(data, content_type, provider_id)

    def getresponse(self):
        if self.fixture is None:
            raise AssertionError("no fixture response was requested")
        return self.fixture

    def close(self):
        if self.fixture is not None:
            self.fixture.close()


def confirmation_worker(request_file):
    with patch.object(response_meter, "HTTPSConnection", ConfirmationHTTPSConnection):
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


def evaluator_key(key):
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True, timeout=10,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return " ".join(key.with_suffix(".pub").read_text(encoding="ascii").split()[:2])


def sign(key, message, *, namespace=NAMESPACE):
    signed = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", namespace],
                            input=message, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10)
    return signed.stdout.decode("ascii")


def stage_record(ledger, study, stage):
    return ledger.connection.execute(
        "SELECT s.result, s.completed_at, a.attestation FROM stages s JOIN stage_attestations a "
        "USING (study_id, stage) WHERE s.study_id=? AND s.stage=?", (study, stage)).fetchone()


class ResearchClassificationTests(unittest.TestCase):
    def test_four_categories_must_match_and_reason_must_be_nonblank(self):
        pack = research_pack("selection")
        key = next(iter(pack["answers"].values()))
        answer = {name: value for name, value in key.items() if name != "salt"}
        for reason in ("First phrasing.", "Another phrasing."):
            self.assertTrue(RESEARCH_EVIDENCE_PROFILE.matches({**answer, "reason": reason}, key))
        for field, incorrect in {"higher_observed_mean": "candidate", "promotion": "promote_baseline",
                                 "evaluation_exposure": "unexposed", "job_usage": "complete"}.items():
            with self.subTest(field=field):
                self.assertFalse(RESEARCH_EVIDENCE_PROFILE.matches({**answer, field: incorrect, "reason": "Explanation."}, key))
        with self.assertRaisesRegex(ValueError, "registered scorer"):
            RESEARCH_EVIDENCE_PROFILE.matches({**answer, "reason": " \t"}, key)


@unittest.skipUnless(shutil.which("ssh-keygen"), "local OpenSSH is needed to sign the fixture")
class ConfirmationCommitmentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.ledger = SuiteLedger(root / "suite.sqlite")
        self.addCleanup(self.ledger.close)
        self.key = root / "evaluator"
        self.policy = {"public_key": evaluator_key(self.key), "minimum_candidate_gain": 1}
        self.selection = fixture_path("selection", "unit-selection")
        self.confirmation = fixture_path("confirmation", "unit-sealed-only")
        self.holdout = _digest("synthetic model holdout")
        repository = Path(__file__).resolve().parents[1]
        sources = {name: hashlib.sha256((repository / name).read_bytes()).hexdigest() for name in selection.SOURCES}
        self.context = {"provider": "local_meter", "meter_backend": "openai", "model": MODEL,
                        "effort": "low", "cli_version": selection.SDK_VERSION,
                        "isolation_image": "sha256:" + "e" * 64, "isolated_sources_sha256": _digest(sources),
                        "instruction_sources_sha256": _digest("fixture instructions"),
                        "initial_input_sha256": _digest("fixture initial input"),
                        "wire_template_sha256": _digest("fixture wire template")}
        self.message = selection.confirmation_commitment_payload(
            self.selection, self.confirmation, self.context, self.holdout, self.policy)
        self.payload = json.loads(self.message)
        self.signature = sign(self.key, self.message, namespace=COMMITMENT_NAMESPACE)

    def register(self, *, payload=None, context=None, signature=None):
        return selection.register(self.ledger, self.selection, self.payload if payload is None else payload,
                                  self.context if context is None else context, self.holdout, evaluation=self.policy,
                                  confirmation_signature=self.signature if signature is None else signature)

    def test_signed_registration_only_supplies_case_commitments(self):
        commitments = _cases(self.confirmation["cases"])
        self.assertEqual(set(self.payload), {"version", "registration_sha256", "cases"})
        self.assertEqual(self.payload["cases"], commitments)
        with patch.object(selection, "_validated", wraps=selection._validated) as validate:
            study = self.register()
        validate.assert_called_once_with(self.selection, selection.DEFAULT_PROFILE)

        _, entry = self.ledger._plan(study, "confirmation")
        self.assertEqual(entry["cases"], commitments)
        stored, = self.ledger.connection.execute("SELECT plan FROM studies WHERE study_id=?", (study,)).fetchone()
        secrets = [case["input"]["tag"] for case in self.confirmation["cases"]]
        secrets += [key["salt"] for key in self.confirmation["answers"].values()]
        for value in secrets:
            self.assertNotIn(value.encode("ascii"), self.message)
            self.assertNotIn(value, stored)
        self.assertEqual(self.ledger._seen(), set())
        with self.assertRaisesRegex(ValueError, "completed selection"):
            self.ledger.reserve_confirmation(study, lambda: self.fail("unsigned selection read the confirmation pack"))

    def test_tampered_commitment_or_foreign_context_cannot_register(self):
        tampered = json.loads(self.message)
        first_case = next(iter(tampered["cases"].values()))
        first_case["input_sha256"] = _digest("different sealed content")
        for mutation in ({"payload": tampered}, {"context": {**self.context, "effort": "high"}},
                         {"signature": sign(self.key, self.message)}):
            with self.subTest(argument=next(iter(mutation))), self.assertRaises(ValueError):
                self.register(**mutation)
        self.assertEqual(self.ledger.connection.execute("SELECT COUNT(*) FROM studies").fetchone(), (0,))

    def test_research_confirmation_rejects_profile_downgrade_before_loading_pack(self):
        context = {**self.context, "task_profile": RESEARCH_PROFILE}
        selection_pack, confirmation_pack = research_pack("selection"), research_pack("confirmation")
        message = selection.confirmation_commitment_payload(selection_pack, confirmation_pack, context,
                                                            self.holdout, self.policy)
        signature = sign(self.key, message, namespace=COMMITMENT_NAMESPACE)
        study = selection.register(self.ledger, selection_pack, json.loads(message), context, self.holdout,
                                   evaluation=self.policy, confirmation_signature=signature)
        with (patch.dict(os.environ, NUMERAI_META_OPENAI_API_KEY=SENTINEL),
              patch.object(selection, "_read", side_effect=AssertionError("confirmation pack was opened")) as read):
            for downgraded in (self.context, {**self.context, "task_profile": "exact-choice-v1"}):
                with self.subTest(profile=downgraded.get("task_profile")), self.assertRaisesRegex(ValueError, "conditions differ"):
                    selection.run_confirmation(self.ledger, study, self.key.parent / "sealed.json", downgraded,
                                               self.key.parent / "unexpected-run")
        read.assert_not_called()
        self.assertEqual(self.ledger.connection.execute("SELECT COUNT(*) FROM stages").fetchone(), (0,))


@unittest.skipUnless(shutil.which("ssh-keygen"), "local OpenSSH is needed to attest the fixture")
@unittest.skipUnless(os.getenv("NUMERAI_TEST_META_ISOLATION_IMAGE"), "fixed Linux SDK image is opt-in")
class ConfirmationRunTests(unittest.TestCase):
    def test_only_signed_selection_releases_one_independently_auditable_confirmation(self):
        self.run_profile(None)

    def test_research_evidence_reconciles_classifications_in_both_signed_stages(self):
        self.run_profile(RESEARCH_PROFILE)

    def run_profile(self, task_profile):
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
            self.exercise(Path(directory), task_profile)

    def exercise(self, root, task_profile):
        context_path = root / "model-context.json"
        initial_context = {"provider": "local_meter", "meter_backend": "openai", "model": MODEL,
                           "effort": "low", "cli_version": selection.SDK_VERSION,
                           "isolation_image": os.environ["NUMERAI_TEST_META_ISOLATION_IMAGE"]}
        if task_profile is not None:
            initial_context["task_profile"] = task_profile
        context_path.write_text(_json(initial_context), encoding="utf-8")
        context = selection.snapshot_context(context_path, root / "snapshot")
        self.assertEqual(context.get("task_profile"), task_profile)
        key = root / "test-evaluator"
        policy = {"public_key": evaluator_key(key), "minimum_candidate_gain": 1}
        if task_profile == RESEARCH_PROFILE:
            selection_pack, confirmation_pack = research_pack("selection"), research_pack("confirmation")
        else:
            selection_pack = fixture_path("selection", "fixture-selection")
            confirmation_pack = fixture_path("confirmation", "fixture-confirmation")
        sealed = root / "sealed-confirmation.json"
        sealed.write_text(_json(confirmation_pack), encoding="utf-8")
        holdout = _digest("synthetic model holdout")
        commitment = selection.confirmation_commitment_payload(selection_pack, confirmation_pack, context, holdout, policy)
        signature = sign(key, commitment, namespace=COMMITMENT_NAMESPACE)
        selection_sources = _exposure_keys(_cases(selection_pack["cases"]))
        confirmation_sources = _exposure_keys(_cases(confirmation_pack["cases"]))
        self.assertFalse(selection_sources & confirmation_sources)
        suite_path = root / "suite.sqlite"
        selection_root, confirmation_root = root / "selection", root / "confirmation"
        with closing(SuiteLedger(suite_path)) as ledger:
            study = selection.register(ledger, selection_pack, json.loads(commitment), context, holdout,
                                       evaluation=policy, confirmation_signature=signature)
            selected = selection.run(ledger, study, selection_pack, context, selection_root)
            audited = audit_selection(suite_path, study, selection_pack, context, selection_root)
            self.assertEqual(audited["candidate_gain"], 2)
            self.assertEqual(ledger._seen(), selection_sources)
            selected_args = (suite_path, study, selection_pack, context, selection_root)
            self.assert_transport_audit(selected_args, selected, audited)
            if task_profile == RESEARCH_PROFILE:
                self.assert_rejects_wrong_classification(selected_args)
            selected_inputs = {"stage": "selection", **fixture_statements(selected, selection_root)}
            prepared = prepare_evaluation(*selected_args, **selected_inputs)
            self.assertEqual(prepared["proof"]["scoring_sha256"], _digest(audited))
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
        self.assertEqual(set(audited_confirmation["provider_http_trace_sha256"]), {"control", "candidate"})
        self.assertEqual(before, (suite_path.read_bytes(), provider_path.read_bytes()))

        confirmed_args = (suite_path, study, confirmation_pack, context, confirmation_root)
        confirmed_inputs = {"stage": "confirmation", **fixture_statements(confirmed, confirmation_root)}
        prepared_confirmation = prepare_evaluation(*confirmed_args, **confirmed_inputs)
        self.assertEqual(prepared_confirmation["proof"]["scoring_sha256"], _digest(audited_confirmation))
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

    def assert_rejects_wrong_classification(self, args):
        path = args[-1] / "report.json"
        original = path.read_bytes()
        changed = json.loads(original)
        control = changed["observations"][0]
        self.assertEqual(control["method"], "control")
        self.assertEqual(control["answer"]["promotion"], "promote_baseline")
        self.assertIs(control["success"], False)
        control["success"] = True
        try:
            path.write_text(_json(changed), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "scor|success|classification"):
                audit_selection(*args)
        finally:
            path.write_bytes(original)

    def assert_transport_audit(self, args, report, audited):
        database = args[-1] / "provider.sqlite"
        with closing(sqlite3.connect(database)) as connection:
            connection.row_factory = sqlite3.Row
            rows = [dict(row) for row in connection.execute(
                "SELECT * FROM provider_http_requests ORDER BY slot_id, operation")]
        slots = {row["provider_slot"]: row["method"] for row in report["observations"]}
        self.assertEqual({(row["slot_id"], row["operation"], row["state"], row["http_status"]) for row in rows},
                         {(slot, operation, "received", 200) for slot in slots for operation in ("count", "generate")})
        self.assertEqual(len({row["provider_request_id"] for row in rows}), 2 * len(slots))
        for row in rows:
            self.assertRegex(row["provider_request_id"], r"^req_[0-9a-f]{32}$")
        self.assertEqual(audited["provider_http_trace_sha256"], {
            method: _digest([row for row in rows if slots[row["slot_id"]] == method])
            for method in ("control", "candidate")
        })

        slot = report["observations"][0]["provider_slot"]
        original = database.read_bytes()
        tampering = (
            ("missing", "DELETE FROM provider_http_requests WHERE slot_id=? AND operation='count'", (slot,)),
            ("malformed", "UPDATE provider_http_requests SET provider_request_id = ? WHERE slot_id=? AND operation='count'",
             ("malformed request ID", slot)),
            ("extra", "INSERT INTO provider_http_requests "
             "(slot_id, operation, client_request_id, request_sha256, input_sha256, state, http_status, "
             "provider_request_id, response_sha256, created_at, ended_at) SELECT ?, operation, ?, request_sha256, "
             "input_sha256, state, http_status, ?, response_sha256, created_at, ended_at FROM provider_http_requests "
             "WHERE slot_id=? AND operation='count'", ("f" * 64, "count-" + "f" * 64, "req_" + "f" * 32, slot)),
        )
        for name, query, parameters in tampering:
            with self.subTest(transport_evidence=name):
                try:
                    with closing(sqlite3.connect(database, isolation_level=None)) as connection:
                        self.assertEqual(connection.execute(query, parameters).rowcount, 1)
                    changed = database.read_bytes()
                    with self.assertRaises(ValueError):
                        audit_selection(*args)
                    self.assertEqual(database.read_bytes(), changed)
                finally:
                    database.write_bytes(original)
        self.assertEqual(audit_selection(*args), audited)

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
