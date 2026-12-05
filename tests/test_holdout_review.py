import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from evaluation.holdout import COMPONENTS, HoldoutLedger
from evaluation.holdout_review import EVIDENCE_FIELDS, NAMESPACE, review_payload, verify_review
from registry.store import Registry, _json


OPENSSH = shutil.which("ssh-keygen")


@unittest.skipUnless(OPENSSH, "local OpenSSH is required for reviewer signature tests")
class HoldoutReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        root = Path(temporary.name)
        cls.key = root / "reviewer"
        cls.other_private_key = root / "another-reviewer"
        for key in (cls.key, cls.other_private_key):
            subprocess.run([OPENSSH, "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=10)
        cls.public_key = " ".join(cls.key.with_suffix(".pub").read_text(encoding="ascii").split()[:2])
        cls.other_key = " ".join(cls.other_private_key.with_suffix(".pub").read_text(encoding="ascii").split()[:2])

    def setUp(self):
        registry = Registry(":memory:")
        self.addCleanup(registry.close)
        self.connection = registry.connection
        self.ledger = HoldoutLedger(registry)
        self.connection.executescript("""
            CREATE TABLE holdout_scoring_inputs (cohort_id TEXT PRIMARY KEY, definition TEXT NOT NULL);
            CREATE TABLE holdout_isolation_config (cohort_id TEXT PRIMARY KEY, definition TEXT NOT NULL);
        """)
        self.candidate_id = self.ledger.register_candidate(dict.fromkeys(COMPONENTS, "a" * 64))
        self.cohort = {"start": "2020-01-01", "end": "2020-12-31", "label_start": "2020-01-02",
                       "label_end": "2021-03-31", "target": "target_jupiter_60", "dataset_sha256": "b" * 64,
                       "coverage_sha256": "c" * 64, "policy_sha256": "d" * 64,
                       "exposure_history_sha256": self.ledger.exposure_history_hash(), "max_queries": 1}
        self.label_release = {"available_at": "2100-04-01T00:00:00+00:00", "evidence_sha256": "a" * 64}
        self.scoring = {"dataset_sha256": self.cohort["dataset_sha256"], "baseline_sha256": "f" * 64,
                        "scorer_sha256": "1" * 64, "label_release": self.label_release}
        self.isolation = {"image_id": "sha256:" + "2" * 64, "code": {"worker.py": "3" * 64},
                          "review_public_key": self.public_key}
        self.evidence = {name: str(index) * 64 for index, name in enumerate(sorted(EVIDENCE_FIELDS), start=1)}
        self.ledger.register_cohort("cohort", self.cohort)
        self.connection.execute("INSERT INTO holdout_scoring_inputs VALUES ('cohort', ?)", (_json(self.scoring),))
        self.connection.execute("INSERT INTO holdout_isolation_config VALUES ('cohort', ?)", (_json(self.isolation),))
        self.query_id = self.ledger.reserve("cohort", self.candidate_id)

    def _sign(self, *, namespace=NAMESPACE, key=None):
        message = review_payload(self.connection, self.query_id, self.evidence)
        result = subprocess.run([OPENSSH, "-Y", "sign", "-f", str(key or self.key), "-n", namespace], input=message,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10)
        return result.stdout.decode("ascii")

    def test_verifies_review_for_frozen_query(self):
        message = json.loads(review_payload(self.connection, self.query_id, self.evidence))
        self.assertEqual(message["query_id"], self.query_id)
        self.assertEqual(message["candidate_id"], self.candidate_id)
        self.assertEqual(message["evidence"], self.evidence)
        self.assertEqual(message["scoring_sha256"], hashlib.sha256(_json(self.scoring).encode("utf-8")).hexdigest())
        self.assertEqual(message["isolation_sha256"], hashlib.sha256(_json(self.isolation).encode("utf-8")).hexdigest())
        signature = self._sign()
        review = verify_review(self.connection, self.query_id, self.evidence, None, signature)
        self.assertEqual(review, verify_review(self.connection, self.query_id, self.evidence, self.public_key, signature))
        self.assertEqual(review["candidate_id"], self.candidate_id)
        self.assertIs(review["approved"], True)
        self.assertRegex(review["receipt_sha256"], r"^[a-f0-9]{64}$")
        self.assertFalse(self.connection.in_transaction)

    def test_rejects_wrong_key_namespace_query_and_evidence(self):
        signature = self._sign()
        with self.assertRaisesRegex(ValueError, "differs from the registered reviewer public key"):
            verify_review(self.connection, self.query_id, self.evidence, self.other_key, self._sign(key=self.other_private_key))
        for name, query_id, evidence, key, signed in (
                ("namespace", self.query_id, self.evidence, self.public_key, self._sign(namespace="different-purpose")),
                ("evidence", self.query_id, dict(self.evidence, point_in_time_sha256="f" * 64), self.public_key, signature)):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "signature could not be verified"):
                verify_review(self.connection, query_id, evidence, key, signed)
        other_query_id = "2" * 32
        self.connection.execute("UPDATE holdout_queries SET query_id = ? WHERE query_id = ?",
                                (other_query_id, self.query_id))
        with self.assertRaisesRegex(ValueError, "signature could not be verified"):
            verify_review(self.connection, other_query_id, self.evidence, self.public_key, signature)

    def test_requires_a_registered_review_authority_even_with_an_explicit_key(self):
        signature = self._sign()
        legacy = {key: value for key, value in self.isolation.items() if key != "review_public_key"}
        self.connection.execute("UPDATE holdout_isolation_config SET definition = ? WHERE cohort_id = 'cohort'", (_json(legacy),))
        with self.assertRaisesRegex(ValueError, "requires a registered reviewer public key"):
            review_payload(self.connection, self.query_id, self.evidence)
        with self.assertRaisesRegex(ValueError, "requires a registered reviewer public key"):
            verify_review(self.connection, self.query_id, self.evidence, self.public_key, signature)

    def test_signature_is_bound_to_the_registered_review_authority(self):
        signature = self._sign(key=self.other_private_key)
        updated = dict(self.isolation, review_public_key=self.other_key)
        self.connection.execute("UPDATE holdout_isolation_config SET definition = ? WHERE cohort_id = 'cohort'", (_json(updated),))
        with self.assertRaisesRegex(ValueError, "signature could not be verified"):
            verify_review(self.connection, self.query_id, self.evidence, None, signature)

    def test_rejects_signature_after_frozen_definitions_change(self):
        signature = self._sign()
        for table, definition in (
                ("holdout_cohorts", dict(self.cohort, policy_sha256="0" * 64)),
                ("holdout_cohorts", dict(self.cohort, coverage_sha256="0" * 64)),
                ("holdout_scoring_inputs", dict(self.scoring, baseline_sha256="0" * 64)),
                ("holdout_scoring_inputs", dict(self.scoring, scorer_sha256="0" * 64)),
                ("holdout_scoring_inputs",
                 dict(self.scoring, label_release=dict(self.label_release, evidence_sha256="0" * 64))),
                ("holdout_scoring_inputs",
                 dict(self.scoring, label_release=dict(self.label_release, available_at="2100-04-02T00:00:00+00:00"))),
                ("holdout_isolation_config", dict(self.isolation, image_id="sha256:" + "0" * 64))):
            self.connection.execute("BEGIN")
            try:
                self.connection.execute(f"UPDATE {table} SET definition = ? WHERE cohort_id = 'cohort'", (_json(definition),))
                with self.subTest(table=table, definition=definition), self.assertRaisesRegex(
                        ValueError, "signature could not be verified"):
                    verify_review(self.connection, self.query_id, self.evidence, self.public_key, signature)
                self.assertTrue(self.connection.in_transaction)
            finally:
                self.connection.rollback()

    def test_review_requires_canonical_label_release_evidence(self):
        for release in (None, dict(self.label_release, available_at="2100-04-01T00:00:00Z")):
            scoring = dict(self.scoring, label_release=release)
            self.connection.execute("UPDATE holdout_scoring_inputs SET definition = ? WHERE cohort_id = 'cohort'",
                                    (_json(scoring),))
            with self.subTest(release=release), self.assertRaisesRegex(ValueError, "holdout label release evidence"):
                review_payload(self.connection, self.query_id, self.evidence)

    def test_late_exposure_invalidates_existing_review(self):
        signature = self._sign()
        self.ledger.record_exposure("late-exposure", {
            "start": "2020-12-31", "end": "2021-01-01", "label_start": "2021-02-01", "label_end": "2021-04-01",
            "target": self.cohort["target"], "source": "fixture", "evidence_sha256": "e" * 64,
        })
        with self.assertRaisesRegex(ValueError, "registered and unexposed"):
            verify_review(self.connection, self.query_id, self.evidence, self.public_key, signature)

    def test_missing_exposure_history_blocks_payload_and_existing_signature(self):
        signature = self._sign()
        self.connection.execute("DELETE FROM holdout_cohort_histories WHERE cohort_id = 'cohort'")
        with self.assertRaisesRegex(ValueError, "exposure history is unverified"):
            review_payload(self.connection, self.query_id, self.evidence)
        with self.assertRaisesRegex(ValueError, "exposure history is unverified"):
            verify_review(self.connection, self.query_id, self.evidence, self.public_key, signature)
