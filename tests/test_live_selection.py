import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from deployment.ledger import DeploymentLedger
from deployment.live_selection import NAMESPACE, appoint, appointment_payload, configure_authority
from deployment.reconciliation import reconcile
from registry.model_selections import ModelSelections
from registry.store import Registry, _json
from test_remote_reconciliation import ReadOnlyAPI


OPENSSH = shutil.which("ssh-keygen")
MODEL = "model-slot"


class SyntheticDeploymentLedger(DeploymentLedger):
    def _check_holdout(self, candidate_id, query_id):
        pass

    def _check_package(self, candidate_id, package_sha256):
        pass


@unittest.skipUnless(OPENSSH, "OpenSSH is required for live selection operator signature tests")
class LiveSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.key, cls.other_key = (Path(temporary.name) / name for name in ("operator", "other"))
        for key in (cls.key, cls.other_key):
            subprocess.run([OPENSSH, "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                           capture_output=True, check=True, timeout=10)

    @staticmethod
    def public_key(key):
        return " ".join(key.with_suffix(".pub").read_text(encoding="ascii").split()[:2])

    def setUp(self):
        registry = Registry(":memory:")
        self.addCleanup(registry.close)
        self.ledger = SyntheticDeploymentLedger(registry)
        self.selections = ModelSelections(registry)
        configure_authority(self.selections, MODEL, self.public_key(self.key))

    def start(self, request_id, round_number, *, kind="submission", candidate="a", package="b"):
        remote_id = kind + ":" + request_id
        self.ledger.prepare(request_id, MODEL, round_number, candidate * 64, "holdout-query", package * 64,
                            {"remote_kind": kind, "expected_tickers": 3})
        self.assertTrue(self.ledger.claim_send(request_id))
        self.ledger.record_remote_id(request_id, remote_id)
        round_id = f"round:{round_number}"
        submission = {"id": "submission:" + request_id, "round": {"id": round_id, "number": round_number},
                      "triggerId": None, "selected": True, "tickersAcceptedCount": 3, "tickersSubmittedCount": 3}
        uploads = []
        if kind == "upload":
            trigger = {"id": "trigger:" + request_id, "roundId": round_id, "computePickleUploadId": remote_id,
                       "submissionId": submission["id"], "status": "COMPLETED"}
            submission["triggerId"] = trigger["id"]
            uploads.append({"id": remote_id, "modelId": MODEL, "assignedModelSlots": [MODEL], "triggers": [trigger],
                            "triggerStatus": "COMPLETED"})
        api = ReadOnlyAPI(uploads=uploads, submissions=[submission])
        observation = reconcile(api, self.ledger, request_id, "observation:" + request_id)
        self.assertEqual(observation["status"], "selected_with_matching_counts")
        return observation

    def arguments(self, request_id, *, expected_previous=None, event_id=None):
        return {"model_id": MODEL, "event_id": event_id or "appointment:" + request_id,
                "expected_previous": expected_previous, "request_id": request_id,
                "observation_id": "observation:" + request_id, "review_evidence_sha256": "f" * 64}

    def sign(self, args, key=None):
        message = appointment_payload(self.selections, **args)
        signed = subprocess.run([OPENSSH, "-Y", "sign", "-f", str(key or self.key), "-n", NAMESPACE],
                                input=message, capture_output=True, check=True, timeout=10)
        return signed.stdout.decode("ascii")

    def test_live_selection_keeps_research_unchanged_and_old_retry_does_not_move_pointer(self):
        self.selections.connection.execute("BEGIN IMMEDIATE")
        research = self.selections._append("research_winner", MODEL, "research-event", None, {"candidate_id": "c" * 64})
        self.selections.connection.execute("COMMIT")
        first_observation = self.start("first", 1412)
        first = self.arguments("first")
        signed_first = self.sign(first)
        self.ledger.record_observation("first", "later-monitoring", {"version": "live-monitor-v1", "model_id": MODEL})
        request = self.ledger.get_request("first")
        old = appoint(self.selections, **first, signature=signed_first)
        self.assertEqual(self.ledger.get_request("first"), request)
        self.assertEqual(old, appoint(self.selections, **first, signature=signed_first))
        self.assertEqual(old["evidence"]["package_sha256"], "b" * 64)
        self.assertEqual(old["evidence"]["review_evidence_sha256"], "f" * 64)

        self.start("second", 1413, kind="upload", candidate="c", package="d")
        with self.assertRaisesRegex(ValueError, "predecessor is stale"):
            appointment_payload(self.selections, **self.arguments("second"))
        second = self.arguments("second", expected_previous=old["event_id"])
        new = appoint(self.selections, **second, signature=self.sign(second))
        self.assertEqual((new["evidence"]["candidate_id"], new["evidence"]["package_sha256"]), ("c" * 64, "d" * 64))
        self.assertEqual(new["evidence"]["submission"]["id"], "submission:second")
        self.assertEqual(new["previous_event_id"], old["event_id"])
        self.assertEqual(self.selections.current("research_winner", MODEL), research)

        with self.assertRaisesRegex(ValueError, "round precedes"):
            appointment_payload(self.selections, **self.arguments("first", expected_previous=new["event_id"], event_id="older"))
        self.ledger.record_remote_observation("first", "first-no-longer-selected", dict(first_observation, status="unselected"))
        self.assertEqual(appoint(self.selections, **first, signature=signed_first), old)
        self.assertEqual(self.selections.current("live_champion", MODEL), new)
        self.assertEqual(self.selections.history("live_champion", MODEL), [old, new])

    def test_requires_registered_key_and_signature_matching_the_full_current_evidence(self):
        self.start("request", 1413)
        args = self.arguments("request")
        configure_authority(self.selections, MODEL, self.public_key(self.key))
        with self.assertRaisesRegex(ValueError, "authority is already fixed"):
            configure_authority(self.selections, MODEL, self.public_key(self.other_key))
        with self.assertRaisesRegex(ValueError, "signature could not be verified"):
            appoint(self.selections, **args, signature=self.sign(args, key=self.other_key))

        signed = self.sign(args)
        with self.assertRaisesRegex(ValueError, "signature could not be verified"):
            appoint(self.selections, **dict(args, review_evidence_sha256="e" * 64), signature=signed)
        message = json.loads(appointment_payload(self.selections, **args))
        self.assertEqual((message["scope"], message["event_id"]), (MODEL, args["event_id"]))
        self.assertEqual(message["evidence"]["request_id"], "request")
        self.selections.connection.execute("UPDATE deployment_requests SET package_sha256 = ?", ("e" * 64,))
        with self.assertRaisesRegex(ValueError, "signature could not be verified"):
            appoint(self.selections, **args, signature=signed)
        self.assertIsNone(self.selections.current("live_champion", MODEL))

    def test_latest_observation_must_match_round_counts_and_exact_direct_submission(self):
        observation = self.start("request", 1413)
        args = self.arguments("request")
        signed = self.sign(args)
        cases = (
            ("extra", dict(observation, unexpected=True), "matching selected reconciliation"),
            ("different-submission", dict(observation, submission=dict(observation["submission"], id="other")), "tracked remote ID"),
            ("different-round", dict(observation, submission=dict(observation["submission"], round_number=1414)), "matching round"),
            ("count", dict(observation, submission=dict(observation["submission"], tickers_accepted=2)), "ticker counts"),
        )
        for name, updated, error in cases:
            with self.subTest(case=name):
                self.ledger.record_remote_observation("request", name, updated)
                with self.assertRaisesRegex(ValueError, "latest observation"):
                    appoint(self.selections, **args, signature=signed)
                with self.assertRaisesRegex(ValueError, error):
                    appointment_payload(self.selections, **dict(args, observation_id=name))
        self.assertIsNone(self.selections.current("live_champion", MODEL))

    def test_upload_requires_consistent_trigger_and_round_link(self):
        observation = self.start("request", 1413, kind="upload")
        args = self.arguments("request")
        signed = self.sign(args)
        changed = dict(observation, trigger=dict(observation["trigger"], round_id="other-round"))
        self.selections.connection.execute("UPDATE deployment_observations SET observation = ?", (_json(changed),))
        with self.assertRaisesRegex(ValueError, "trigger does not match"):
            appoint(self.selections, **args, signature=signed)
        self.assertIsNone(self.selections.current("live_champion", MODEL))
