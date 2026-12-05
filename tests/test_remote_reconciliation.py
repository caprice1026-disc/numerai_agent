from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deployment.ledger import DeploymentLedger
from deployment.reconciliation import reconcile
from registry.store import Registry


MODEL = "model-1"
ROUND = 1413
EXPECTED = 3
UPLOAD = "upload-1"
SUBMISSION = "submission-1"
PRIVATE = "fixture-provider-metadata-to-exclude"


def submission(**changes):
    return {"id": SUBMISSION, "triggerId": "trigger-1", "selected": True,
            "round": {"id": "round-1", "number": ROUND}, "tickersAcceptedCount": EXPECTED,
            "tickersSubmittedCount": EXPECTED, "privateField": PRIVATE, **changes}


def trigger(**changes):
    return {"id": "trigger-1", "computePickleUploadId": UPLOAD, "roundId": "round-1", "submissionId": SUBMISSION,
            "status": "COMPLETED", "privateField": PRIVATE, **changes}


def upload(**changes):
    return {"id": UPLOAD, "modelId": MODEL, "assignedModelSlots": [MODEL], "validationStatus": "VALID",
            "diagnosticsStatus": "VALID", "triggerStatus": "COMPLETED", "triggers": [trigger()],
            "privateField": PRIVATE, **changes}


class ReadOnlyAPI:
    def __init__(self, *, uploads=(), submissions=()):
        self.response = {"data": {"computePickles": list(uploads), "submissions": list(submissions)}}
        self.calls = []
        self.query = ""

    def raw_query(self, query, variables, authorization):
        if not query.lstrip().startswith("query"):
            raise AssertionError("remote reconciliation is read-only")
        self.query = query
        self.calls.append(("raw_query", variables, authorization))
        return self.response

    def get_current_round(self):
        self.calls.append(("get_current_round",))
        return ROUND + 1


class SyntheticDeploymentLedger(DeploymentLedger):
    def _check_holdout(self, candidate_id, query_id):
        pass

    def _check_package(self, candidate_id, package_sha256):
        pass


class RemoteReconciliationTests(unittest.TestCase):
    def setUp(self):
        fixtures = tempfile.TemporaryDirectory()
        self.addCleanup(fixtures.cleanup)
        registry = Registry(Path(fixtures.name) / "registry.sqlite")
        self.addCleanup(registry.close)
        self.ledger = SyntheticDeploymentLedger(registry)

    def start(self, *, kind="upload", remote=UPLOAD, expected=EXPECTED):
        spec = {"remote_kind": kind}
        if expected is not None:
            spec["expected_tickers"] = expected
        self.ledger.prepare("request", MODEL, ROUND, "a" * 64, "query", "b" * 64, spec)
        self.assertTrue(self.ledger.claim_send("request"))
        if remote is None:
            self.ledger.mark_unknown("request")
        else:
            self.ledger.record_remote_id("request", remote)

    def observe(self, api, observation_id="observation"):
        before = self.ledger.get_request("request")
        with (patch.object(self.ledger, "claim_send", side_effect=AssertionError("cannot claim send")),
              patch.object(self.ledger, "record_remote_id", side_effect=AssertionError("cannot infer remote ID"))):
            observed = reconcile(api, self.ledger, "request", observation_id)
        self.assertEqual(self.ledger.get_request("request"), before)
        records = {row["observation_id"]: row["observation"] for row in self.ledger.observations("request")}
        self.assertEqual(records[observation_id], observed)
        self.assertNotIn(PRIVATE, repr(observed))
        return observed

    def test_unknown_id_is_recorded_without_searching_or_resending(self):
        self.start(remote=None)
        api = ReadOnlyAPI(uploads=[upload()], submissions=[submission()])
        observed = self.observe(api)
        self.assertEqual(observed["status"], "unknown_remote_id")
        self.assertIsNone(observed["remote_id"])
        self.assertIsNone(observed["upload"])
        self.assertIsNone(observed["submission"])
        self.assertEqual(api.calls, [])

    def test_linked_upload_is_saved_without_resending_or_advancing_the_request(self):
        self.start()
        other_round = submission(id="old-submission", round={"id": "old-round", "number": ROUND - 1})
        api = ReadOnlyAPI(uploads=[upload(), upload(id="other-upload")], submissions=[other_round, submission()])
        observed = self.observe(api)
        self.assertEqual(api.calls, [("raw_query", {"model": MODEL}, True), ("get_current_round",)])
        for field in ("triggers", "computePickleUploadId", "submissionId", "triggerId", "roundId"):
            self.assertRegex(api.query, rf"\b{field}\b")
        self.assertEqual({key: observed[key] for key in ("version", "model_id", "round_number", "remote_id", "kind",
                                                         "expected_tickers", "status")},
                         {"version": "deployment-remote-v1", "model_id": MODEL, "round_number": ROUND,
                          "remote_id": UPLOAD, "kind": "upload", "expected_tickers": EXPECTED,
                          "status": "selected_with_matching_counts"})
        self.assertEqual(observed["submission"]["id"], SUBMISSION)
        self.assertEqual(observed["upload"]["id"], UPLOAD)
        self.assertEqual(observed["upload"]["validation_status"], "VALID")
        self.assertEqual(observed["upload"]["assigned_model_slots"], [MODEL])

    def test_upload_requires_exact_id_and_matching_links(self):
        self.start()
        wrong_upload = self.observe(
            ReadOnlyAPI(uploads=[upload(id="other-upload")], submissions=[submission()]), "other-upload")
        self.assertEqual(wrong_upload["status"], "not_observed")
        self.assertIsNone(wrong_upload["upload"])
        self.assertIsNone(wrong_upload["submission"])

        foreign_upload = upload(modelId="other-model", assignedModelSlots=["other-model"])
        foreign = self.observe(ReadOnlyAPI(uploads=[foreign_upload], submissions=[submission()]), "foreign-model")
        self.assertIn(foreign["status"], {"not_observed", "unverified_link"})
        self.assertIsNone(foreign["submission"])

        unlinked = self.observe(
            ReadOnlyAPI(uploads=[upload(triggers=[])], submissions=[submission()]), "missing-trigger")
        self.assertEqual(unlinked["status"], "unverified_link")
        self.assertIsNone(unlinked["submission"])

        for name, link, row in (
            ("upload-id", trigger(computePickleUploadId="other-upload"), submission()),
            ("submission-id", trigger(submissionId="other-submission"), submission()),
            ("trigger-id", trigger(), submission(triggerId="other-trigger")),
            ("round-id", trigger(roundId="other-round"), submission()),
            ("round-number", trigger(), submission(round={"id": "round-1", "number": ROUND + 1})),
        ):
            with self.subTest(field=name):
                observed = self.observe(ReadOnlyAPI(uploads=[upload(triggers=[link])], submissions=[row]), name)
                self.assertIn(observed["status"], {"not_observed", "unverified_link"})
                self.assertIsNone(observed["submission"])

    def test_competing_selected_submission_prevents_upload_attribution(self):
        self.start()
        foreign = submission(id="other-submission", triggerId="other-trigger")
        observed = self.observe(ReadOnlyAPI(uploads=[upload()], submissions=[submission(), foreign]))
        self.assertEqual(observed["status"], "ambiguous")

    def test_direct_submission_uses_exact_id_and_round_and_no_upload(self):
        self.start(kind="submission", remote=SUBMISSION)
        foreign = submission(id="other-submission")
        absent = self.observe(ReadOnlyAPI(uploads=[upload()], submissions=[foreign]), "foreign")
        self.assertEqual(absent["status"], "not_observed")
        self.assertIsNone(absent["submission"])
        wrong_round = submission(round={"id": "other-round", "number": ROUND + 1})
        wrong = self.observe(ReadOnlyAPI(uploads=[upload()], submissions=[foreign, wrong_round]), "wrong-round")
        self.assertIn(wrong["status"], {"not_observed", "unverified_link"})
        self.assertIsNone(wrong["submission"])
        observed = self.observe(ReadOnlyAPI(uploads=[upload()], submissions=[submission(triggerId=None)]))
        self.assertEqual(observed["status"], "selected_with_matching_counts")
        self.assertEqual(observed["submission"]["id"], SUBMISSION)
        self.assertIsNone(observed["upload"])

    def test_selected_submission_requires_both_counts_and_registered_expectation(self):
        self.start(kind="submission", remote=SUBMISSION)
        cases = (
            ("unselected", submission(selected=False)),
            ("unverified_selection", submission(selected=None)),
            ("unverified_coverage", submission(tickersAcceptedCount=None)),
            ("counts_mismatch", submission(tickersAcceptedCount=2)),
            ("counts_mismatch", submission(tickersSubmittedCount=4)),
            ("counts_mismatch", submission(tickersAcceptedCount=4, tickersSubmittedCount=4)),
        )
        for index, (status, row) in enumerate(cases):
            with self.subTest(status=status, row=row):
                observed = self.observe(ReadOnlyAPI(submissions=[row]), f"counts-{index}")
                self.assertEqual(observed["status"], status)

    def test_matching_provider_counts_without_expected_count_are_unverified(self):
        self.start(kind="submission", remote=SUBMISSION, expected=None)
        observed = self.observe(ReadOnlyAPI(submissions=[submission()]))
        self.assertEqual(observed["status"], "unverified_coverage")
        self.assertIsNone(observed["expected_tickers"])

    def test_repeated_observation_is_idempotent_and_changes_need_a_new_id(self):
        self.start(kind="submission", remote=SUBMISSION)
        api = ReadOnlyAPI(submissions=[submission()])
        first = self.observe(api, "first")
        saved = self.ledger.observations("request")
        self.assertEqual(self.observe(api, "first"), first)
        self.assertEqual(self.ledger.observations("request"), saved)
        changed_api = ReadOnlyAPI(submissions=[submission(tickersAcceptedCount=2)])
        with self.assertRaisesRegex(ValueError, "observation"):
            reconcile(changed_api, self.ledger, "request", "first")
        self.assertEqual(self.ledger.observations("request"), saved)
        changed = self.observe(changed_api, "second")
        self.assertEqual(changed["status"], "counts_mismatch")
        self.assertEqual(len(self.ledger.observations("request")), 2)

    def test_failed_read_adds_no_observation_and_leaves_request_in_tracking(self):
        self.start()
        before = self.ledger.get_request("request")
        api = ReadOnlyAPI()
        api.response = {"errors": [{"message": PRIVATE}]}
        with self.assertRaises(RuntimeError):
            reconcile(api, self.ledger, "request", "failed")
        self.assertEqual(self.ledger.observations("request"), [])
        self.assertEqual(self.ledger.get_request("request"), before)
