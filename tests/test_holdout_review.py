import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

from evaluation.holdout_review import EVIDENCE_FIELDS, NAMESPACE, review_payload, verify_review
from registry.store import _json


OPENSSH = shutil.which("ssh-keygen")


@unittest.skipUnless(OPENSSH, "local OpenSSH is required for reviewer signature tests")
class HoldoutReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        root = Path(temporary.name)
        cls.key = root / "reviewer"
        other = root / "another-reviewer"
        for key in (cls.key, other):
            subprocess.run([OPENSSH, "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=10)
        cls.public_key = " ".join(cls.key.with_suffix(".pub").read_text(encoding="ascii").split()[:2])
        cls.other_key = " ".join(other.with_suffix(".pub").read_text(encoding="ascii").split()[:2])

    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.executescript("""
            CREATE TABLE holdout_cohorts (cohort_id TEXT PRIMARY KEY, definition TEXT NOT NULL);
            CREATE TABLE holdout_queries (query_id TEXT PRIMARY KEY, cohort_id TEXT NOT NULL,
                                          candidate_id TEXT NOT NULL, state TEXT NOT NULL);
            CREATE TABLE holdout_invalidated (cohort_id TEXT PRIMARY KEY, exposure_id TEXT NOT NULL);
            CREATE TABLE holdout_scoring_inputs (cohort_id TEXT PRIMARY KEY, definition TEXT NOT NULL);
            CREATE TABLE holdout_isolation_config (cohort_id TEXT PRIMARY KEY, definition TEXT NOT NULL);
        """)
        self.query_id = "1" * 32
        self.other_query_id = "2" * 32
        self.candidate_id = "a" * 64
        self.cohort = {"start": "2020-01-01", "end": "2020-12-31", "label_start": "2020-01-02",
                       "label_end": "2021-03-31", "target": "target_jupiter_60", "dataset_sha256": "b" * 64,
                       "coverage_sha256": "c" * 64, "policy_sha256": "d" * 64,
                       "exposure_history_sha256": "e" * 64, "max_queries": 1}
        self.scoring = {"dataset_sha256": self.cohort["dataset_sha256"], "baseline_sha256": "f" * 64,
                        "scorer_sha256": "1" * 64}
        self.isolation = {"image_id": "sha256:" + "2" * 64, "code": {"worker.py": "3" * 64}}
        self.evidence = {name: str(index) * 64 for index, name in enumerate(sorted(EVIDENCE_FIELDS), start=1)}
        self.connection.execute("INSERT INTO holdout_cohorts VALUES ('cohort', ?)", (_json(self.cohort),))
        # Holding candidate and cohort fixed isolates the query binding in the verifier.
        for query_id in (self.query_id, self.other_query_id):
            self.connection.execute("INSERT INTO holdout_queries VALUES (?, 'cohort', ?, 'reserved')",
                                    (query_id, self.candidate_id))
        self.connection.execute("INSERT INTO holdout_scoring_inputs VALUES ('cohort', ?)", (_json(self.scoring),))
        self.connection.execute("INSERT INTO holdout_isolation_config VALUES ('cohort', ?)", (_json(self.isolation),))
        self.connection.commit()

    def _sign(self, *, namespace=NAMESPACE):
        message = review_payload(self.connection, self.query_id, self.evidence)
        result = subprocess.run([OPENSSH, "-Y", "sign", "-f", str(self.key), "-n", namespace], input=message,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10)
        return result.stdout.decode("ascii")

    def test_verifies_review_for_frozen_query(self):
        message = json.loads(review_payload(self.connection, self.query_id, self.evidence))
        self.assertEqual(message["query_id"], self.query_id)
        self.assertEqual(message["candidate_id"], self.candidate_id)
        self.assertEqual(message["evidence"], self.evidence)
        review = verify_review(self.connection, self.query_id, self.evidence, self.public_key, self._sign())
        self.assertEqual(review["candidate_id"], self.candidate_id)
        self.assertIs(review["approved"], True)
        self.assertRegex(review["receipt_sha256"], r"^[a-f0-9]{64}$")

    def test_rejects_wrong_key_namespace_query_and_evidence(self):
        signature = self._sign()
        for name, query_id, evidence, key, signed in (
                ("reviewer", self.query_id, self.evidence, self.other_key, signature),
                ("namespace", self.query_id, self.evidence, self.public_key, self._sign(namespace="different-purpose")),
                ("query", self.other_query_id, self.evidence, self.public_key, signature),
                ("evidence", self.query_id, dict(self.evidence, point_in_time_sha256="f" * 64), self.public_key, signature)):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "signature could not be verified"):
                verify_review(self.connection, query_id, evidence, key, signed)

    def test_rejects_signature_after_frozen_definitions_change(self):
        signature = self._sign()
        for table, definition in (
                ("holdout_cohorts", dict(self.cohort, policy_sha256="0" * 64)),
                ("holdout_cohorts", dict(self.cohort, coverage_sha256="0" * 64)),
                ("holdout_scoring_inputs", dict(self.scoring, baseline_sha256="0" * 64)),
                ("holdout_scoring_inputs", dict(self.scoring, scorer_sha256="0" * 64)),
                ("holdout_isolation_config", dict(self.isolation, image_id="sha256:" + "0" * 64))):
            self.connection.execute(f"UPDATE {table} SET definition = ? WHERE cohort_id = 'cohort'", (_json(definition),))
            try:
                with self.subTest(table=table, definition=definition), self.assertRaisesRegex(
                        ValueError, "signature could not be verified"):
                    verify_review(self.connection, self.query_id, self.evidence, self.public_key, signature)
            finally:
                self.connection.rollback()

    def test_late_exposure_invalidates_existing_review(self):
        signature = self._sign()
        self.connection.execute("INSERT INTO holdout_invalidated VALUES ('cohort', 'late-exposure')")
        with self.assertRaisesRegex(ValueError, "registered and unexposed"):
            verify_review(self.connection, self.query_id, self.evidence, self.public_key, signature)
