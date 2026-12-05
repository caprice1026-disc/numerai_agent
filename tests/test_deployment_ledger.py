from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import unittest

from deployment.ledger import DeploymentLedger
from evaluation.holdout import COMPONENTS, HoldoutLedger, policy_hash
from registry.store import Registry, _json


class SyntheticDeploymentLedger(DeploymentLedger):
    """状態遷移だけを架空ハッシュで試す。実際の提出に使用しない。"""

    def _check_package(self, candidate_id, package_sha256):
        pass


class DeploymentLedgerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "registry.sqlite"
        self.registry = Registry(self.path)
        self.addCleanup(self.registry.close)
        holdout = HoldoutLedger(self.registry)
        self.candidate = holdout.register_candidate(dict.fromkeys(COMPONENTS, "a" * 64))
        policy = {"min_dates": 1, "min_mean_difference": 0.01, "min_yearly_difference": -0.1,
                  "scorer_version": "v1", "numerai_tools_version": "0.4.3"}
        cohort = {"start": "2020-01-01", "end": "2020-12-31", "label_start": "2020-01-02",
                  "label_end": "2021-03-31", "target": "target_jupiter_60", "dataset_sha256": "b" * 64,
                  "coverage_sha256": "c" * 64, "policy_sha256": policy_hash(policy),
                  "exposure_history_sha256": holdout.exposure_history_hash(), "max_queries": 1}
        holdout.register_cohort("cohort", cohort)
        self.query = holdout.reserve("cohort", self.candidate)
        holdout.claim(self.query, "scorer-job")
        review = {"candidate_id": self.candidate, "approved": True, "receipt_sha256": "f" * 64}
        metrics = {"key_sha256": "c" * 64, "spec_version": "v1", "numerai_tools_version": "0.4.3",
                   "daily": [{"date": "2020-04-01", "count": 3, "candidate": 0.2, "baseline": 0.1, "difference": 0.1}],
                   "mean_difference": 0.1, "yearly_mean_difference": {"2020": 0.1}}
        holdout.finish(self.query, policy, review, metrics)
        self.ledger = SyntheticDeploymentLedger(self.registry)

    def prepare(self, request_id="request", *, spec=None):
        self.ledger.prepare(request_id, "model", 1413, self.candidate, self.query, "d" * 64,
                            {"runtime": "v1"} if spec is None else spec)

    def remote_observation(self, kind, remote_id, expected_tickers):
        return {"version": "deployment-remote-v1", "model_id": "model", "round_number": 1413,
                "remote_id": remote_id, "kind": kind, "expected_tickers": expected_tickers, "remote_status": "observed"}

    def test_unknown_send_cannot_be_reclaimed_and_remote_can_be_reconciled(self):
        self.prepare()
        self.prepare()
        self.assertTrue(self.ledger.claim_send("request"))
        self.ledger.mark_unknown("request")
        self.assertFalse(self.ledger.claim_send("request"))
        self.ledger.record_observation("request", "obs", {"remote_status": "unknown"})
        self.ledger.record_remote_id("request", "remote-1")
        self.ledger.record_remote_id("request", "remote-1")
        self.assertEqual(self.ledger.get_request("request")["state"], "tracking")
        self.assertEqual(len(self.ledger.observations("request")), 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.prepare("other")

    def test_same_request_has_only_one_send_claim(self):
        self.prepare()

        def claim(_):
            registry = Registry(self.path)
            try:
                return SyntheticDeploymentLedger(registry).claim_send("request")
            finally:
                registry.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(claim, range(2))), [False, True])

    def test_remote_observation_matches_request_and_keeps_exact_retries_idempotent(self):
        self.prepare(spec={"remote_kind": "upload", "expected_tickers": 20})
        observed = self.remote_observation("upload", "remote-1", 20)
        with self.assertRaisesRegex(ValueError, "not ready"):
            self.ledger.record_remote_observation("request", "obs", observed)
        self.ledger.claim_send("request")
        self.ledger.record_remote_id("request", "remote-1")
        request = self.ledger.get_request("request")
        mismatches = (("version", "deployment-remote-v2"), ("model_id", "different-model"),
                      ("round_number", 1414), ("round_number", 1413.0), ("remote_id", "different-upload"),
                      ("kind", "submission"), ("expected_tickers", 21))
        for field, value in mismatches:
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, field):
                self.ledger.record_remote_observation("request", "obs", dict(observed, **{field: value}))
        self.assertEqual(self.ledger.observations("request"), [])

        self.ledger.record_remote_observation("request", "obs", observed)
        first = self.ledger.observations("request")
        self.ledger.record_remote_observation("request", "obs", observed)
        self.assertEqual(self.ledger.observations("request"), first)
        self.assertEqual(first[0]["observation"], observed)
        with self.assertRaisesRegex(ValueError, "observation ID already has different content"):
            self.ledger.record_remote_observation("request", "obs", dict(observed, remote_status="changed"))
        self.assertEqual(self.ledger.get_request("request"), request)
        self.assertEqual(self.ledger.observations("request"), first)

    def test_remote_observation_cannot_bind_id_and_rejects_stale_null_id(self):
        self.prepare(spec={"remote_kind": "submission"})
        self.ledger.claim_send("request")
        unbound = self.remote_observation("submission", None, None)
        self.ledger.record_remote_observation("request", "sending-obs", unbound)
        self.ledger.mark_unknown("request")
        self.ledger.record_remote_observation("request", "unknown-obs", unbound)
        with self.assertRaisesRegex(ValueError, "remote_id"):
            self.ledger.record_remote_observation("request", "cannot-bind", dict(unbound, remote_id="remote-1"))
        request = self.ledger.get_request("request")
        self.assertEqual(request["state"], "unknown")
        self.assertIsNone(request["remote_id"])

        self.ledger.record_remote_id("request", "remote-1")
        for observation_id in ("unknown-obs", "stale-obs"):
            with self.subTest(observation_id=observation_id), self.assertRaisesRegex(ValueError, "remote_id"):
                self.ledger.record_remote_observation("request", observation_id, unbound)
        self.ledger.record_remote_observation("request", "tracking-obs", dict(unbound, remote_id="remote-1"))
        self.assertEqual([row["observation_id"] for row in self.ledger.observations("request")],
                         ["sending-obs", "unknown-obs", "tracking-obs"])

    def test_unpassed_candidate_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "passed holdout"):
            self.ledger.prepare("bad", "model", 1413, "0" * 64, self.query, "d" * 64, {"runtime": "v1"})

    def test_receipt_damage_blocks_prepare_and_send(self):
        self.prepare()
        self.registry.connection.execute("UPDATE holdout_receipts SET receipt_json = '{}' WHERE query_id = ?", (self.query,))
        with self.assertRaisesRegex(ValueError, "receipt"):
            self.prepare()
        with self.assertRaisesRegex(ValueError, "receipt"):
            self.ledger.claim_send("request")

    def test_missing_receipt_blocks_prepare(self):
        self.registry.connection.execute("DELETE FROM holdout_receipts WHERE query_id = ?", (self.query,))
        with self.assertRaisesRegex(ValueError, "receipt"):
            self.prepare()

    def _assert_unverified_history_blocks_deployment(self):
        request = self.ledger.get_request("request")
        self.assertEqual(request["state"], "prepared")
        with self.assertRaisesRegex(ValueError, "holdout exposure history is unverified"):
            self.prepare("denied-request")
        with self.assertRaisesRegex(ValueError, "unknown deployment request"):
            self.ledger.get_request("denied-request")
        with self.assertRaisesRegex(ValueError, "holdout exposure history is unverified"):
            self.ledger.claim_send("request")
        self.assertEqual(self.ledger.get_request("request"), request)

    def test_corrupted_exposure_history_blocks_preparation_and_claim(self):
        self.prepare()
        holdout = HoldoutLedger(self.registry)
        exposure = {"start": "2030-01-01", "end": "2030-01-31", "label_start": "2030-01-02", "label_end": "2030-04-30",
                    "target": "target_jupiter_60", "source": "diagnostics", "evidence_sha256": "f" * 64}
        holdout.record_exposure("disjoint", exposure)
        self.prepare()
        changed = _json([{"exposure_id": "disjoint", "definition": exposure}])
        self.registry.connection.execute(
            "UPDATE holdout_history_snapshots SET snapshot=? WHERE sha256="
            "(SELECT history_sha256 FROM holdout_cohort_histories WHERE cohort_id=?)", (changed, "cohort")
        )
        self._assert_unverified_history_blocks_deployment()

    def test_overlapping_live_exposure_blocks_deployment_even_without_invalidation_record(self):
        self.prepare()
        holdout = HoldoutLedger(self.registry)
        holdout.record_exposure("overlap", {"start": "2021-01-04", "end": "2021-01-08",
                                           "label_start": "2021-02-01", "label_end": "2021-05-03",
                                           "target": "target_jupiter_60", "source": "diagnostics",
                                           "evidence_sha256": "f" * 64})
        removed = self.registry.connection.execute("DELETE FROM holdout_invalidated WHERE cohort_id=?", ("cohort",))
        self.assertEqual(removed.rowcount, 1)
        self._assert_unverified_history_blocks_deployment()

    def test_late_exposure_blocks_prepared_send(self):
        self.prepare()
        holdout = HoldoutLedger(self.registry)
        holdout.record_exposure("leak", {"start": "2020-06-01", "end": "2020-06-30",
                                        "label_start": "2020-06-01", "label_end": "2020-09-01",
                                        "target": "target_jupiter_60", "source": "diagnostics",
                                        "evidence_sha256": "f" * 64})
        with self.assertRaisesRegex(ValueError, "passed holdout"):
            self.ledger.claim_send("request")


if __name__ == "__main__":
    unittest.main()
