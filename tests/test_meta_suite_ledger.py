from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from meta_research import suite_ledger
from meta_research.shadow import CONDITION_KEYS
from meta_research.evaluator_attestation import NAMESPACE, PROOF_FIELDS
from meta_research.suite_ledger import SuiteLedger


class SuiteLedgerFixture(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.gettempdir()).resolve(strict=True)
        temporary = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve(strict=True)
        self.assertEqual(root.parent, base)
        self.root = root
        self.path = root / "suite.sqlite"
        self.ledger = SuiteLedger(self.path)
        self.addCleanup(self.ledger.close)
        self.plan = {
            "selection": [{"id": "selection-a", "input": {"count": 4, "limit": 3},
                           "source_sha256": "1" * 64, "rubric_sha256": "2" * 64}],
            "confirmation": [{"id": "confirmation-b", "input": {"job": "unknown"},
                              "source_sha256": "3" * 64, "rubric_sha256": "4" * 64}],
            "seeds": [1, 2], "model_holdout_sha256": "5" * 64,
            "methods": {"control": "6" * 64, "candidate": "7" * 64},
            "conditions": {key: "8" * 64 for key in CONDITION_KEYS - {"data", "suite"}},
            "budget": {"llm_tokens": 20, "wall_seconds": 10, "max_trials": 2},
        }

    def _arms(self, stage):
        return [
            {"method_sha256": digest, "conditions": stage["conditions"], "budget": stage["budget"],
             "observations": [{"task_id": task, "seed": seed, "success": True, "constraint_violation": False,
                               "usage_complete": True, "llm_tokens": 5, "wall_seconds": 1, "trials": 1}
                              for task in stage["suite"]["task_ids"] for seed in stage["suite"]["seeds"]]}
            for digest in (stage["methods"]["control"], stage["methods"]["candidate"])
        ]


class SuiteLedgerTests(SuiteLedgerFixture):
    def test_legacy_selection_is_preserved_without_confirmation_release(self):
        study = self.ledger.register(**self.plan)
        with self.assertRaisesRegex(ValueError, "completed selection"):
            self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        selection = self.ledger.reserve(study, "selection", self.plan["selection"])
        control, candidate = self._arms(selection)
        with self.assertRaisesRegex(ValueError, "registered study"):
            self.ledger.finish(study, "selection", control, dict(candidate, method_sha256="a" * 64))
        result = self.ledger.finish(study, "selection", control, candidate)
        self.assertFalse(result["candidate"]["eligible"])
        self.assertEqual(result, self.ledger.finish(study, "selection", control, candidate))
        candidate["observations"][0]["success"] = False
        with self.assertRaisesRegex(ValueError, "cannot be replaced"):
            self.ledger.finish(study, "selection", control, candidate)
        with self.assertRaisesRegex(ValueError, "no preregistered evaluator attestation"):
            self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        plan, _ = self.ledger._plan(study, "selection")
        self.assertEqual(plan["version"], 1)
        self.assertEqual(self.ledger.connection.execute("SELECT COUNT(*) FROM stage_attestations").fetchone(), (0,))

    def test_overlap_checks_content_despite_renaming_and_detects_shared_source(self):
        case = self.plan["selection"][0]
        with self.assertRaisesRegex(ValueError, "overlap"):
            renamed = dict(case, id="another", input={"limit": 3, "count": 4}, source_sha256="a" * 64)
            self.ledger.register(**dict(self.plan, confirmation=[renamed]))
        shared_source = dict(self.plan["confirmation"][0], source_sha256=case["source_sha256"])
        with self.assertRaisesRegex(ValueError, "overlap"):
            self.ledger.register(**dict(self.plan, confirmation=[shared_source]))
    def test_two_connections_cannot_consume_the_same_reservation(self):
        study = self.ledger.register(**self.plan)
        barrier = threading.Barrier(2, timeout=10)

        def start():
            ledger = SuiteLedger(self.path)
            try:
                barrier.wait()
                try:
                    ledger.reserve(study, "selection", self.plan["selection"])
                except ValueError as exc:
                    return str(exc)
                return "reserved"
            finally:
                ledger.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(start), pool.submit(start)
            self.assertCountEqual((first.result(timeout=15), second.result(timeout=15)),
                                  ("reserved", "stage already reserved; it cannot be released again"))
        with self.assertRaisesRegex(ValueError, "cannot be released again"):
            self.ledger.reserve(study, "selection", self.plan["selection"])


@unittest.skipUnless(shutil.which("ssh-keygen"), "local OpenSSH is needed for the signature lifecycle")
class EvaluatorAttestationTests(SuiteLedgerFixture):
    def setUp(self):
        super().setUp()
        self.key = self._key("test-evaluator")
        public_key = " ".join(self.key.with_suffix(".pub").read_text(encoding="ascii").split()[:2])
        self.plan["evaluation"] = {"public_key": public_key, "minimum_candidate_gain": 1}
        self.proof = {field: str(index) * 64 for index, field in enumerate(sorted(PROOF_FIELDS), start=1)}

    def _key(self, name):
        key = self.root / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=10)
        return key

    def _signed(self, study, stage, *, key=None):
        return self._sign(self.ledger.attestation_payload(study, stage, self.proof), key=key)

    def _sign(self, message, *, key=None):
        result = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key or self.key), "-n", NAMESPACE],
                                input=message, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10)
        return result.stdout.decode("ascii")

    def _finish_selection(self, study, *, gain=True):
        lease = self.ledger.reserve(study, "selection", self.plan["selection"])
        control, candidate = self._arms(lease)
        if gain:
            control["observations"][0]["success"] = False
        return self.ledger.finish(study, "selection", control, candidate)

    def _assert_pack_unread(self, study, message):
        load_pack = Mock()
        with self.assertRaisesRegex(ValueError, message):
            self.ledger.reserve_confirmation(study, load_pack)
        load_pack.assert_not_called()

    def test_authenticated_selection_opens_confirmation_once(self):
        study = self.ledger.register(**self.plan)
        self._finish_selection(study)
        with self.assertRaisesRegex(ValueError, "requires a verified evaluator attestation"):
            self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        self._assert_pack_unread(study, "requires a verified evaluator attestation")
        signature = self._signed(study, "selection")
        saved = self.ledger.attest(study, "selection", self.proof, signature)
        self.assertEqual(saved, self.ledger.attest(study, "selection", self.proof, signature))

        barrier = threading.Barrier(2, timeout=10)

        def start():
            ledger = SuiteLedger(self.path)
            try:
                barrier.wait()
                try:
                    return ledger.reserve(study, "confirmation", self.plan["confirmation"])
                except ValueError as exc:
                    return str(exc)
            finally:
                ledger.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(start), pool.submit(start)
            outcomes = (first.result(timeout=15), second.result(timeout=15))
        confirmation, = [item for item in outcomes if isinstance(item, dict)]
        self.assertIn("stage already reserved; it cannot be released again", outcomes)
        result = self.ledger.finish(study, "confirmation", *self._arms(confirmation))
        self.assertFalse(result["candidate"]["eligible"])
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            self.ledger.attest(study, "confirmation", self.proof, signature)
        self.ledger.attest(study, "confirmation", self.proof, self._signed(study, "confirmation"))

    def test_confirmation_cli_checks_approval_before_opening_cases(self):
        study = self.ledger.register(**self.plan)
        self._finish_selection(study)
        argv = ["suite_ledger", str(self.path), "reserve", study, "confirmation", "sealed.json"]
        with patch("sys.argv", argv), patch.object(suite_ledger, "_read") as read:
            with self.assertRaisesRegex(ValueError, "requires a verified evaluator attestation"):
                suite_ledger.main()
        read.assert_not_called()

    def test_concurrent_confirmation_reservations_load_pack_only_once(self):
        study = self.ledger.register(**self.plan)
        self._finish_selection(study)
        self.ledger.attest(study, "selection", self.proof, self._signed(study, "selection"))
        barrier = threading.Barrier(2, timeout=10)
        cases = self.plan["confirmation"]
        answers = {cases[0]["id"]: {"choice": "A"}}
        loads = []

        def start():
            ledger = SuiteLedger(self.path)
            try:
                def load_pack():
                    self.assertTrue(ledger.connection.in_transaction)
                    loads.append(True)
                    return cases, answers

                barrier.wait()
                try:
                    return ledger.reserve_confirmation(study, load_pack)
                except ValueError as exc:
                    return str(exc)
            finally:
                ledger.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(start), pool.submit(start)
            outcomes = (first.result(timeout=15), second.result(timeout=15))
        (reservation, released, key), = [item for item in outcomes if isinstance(item, tuple)]
        self.assertIn("stage already reserved; it cannot be released again", outcomes)
        self.assertEqual(loads, [True])
        self.assertEqual(reservation["suite"]["task_ids"], [cases[0]["id"]])
        self.assertEqual((released, key), (cases, answers))
        self._assert_pack_unread(study, "cannot be released again")
        self.ledger._verify_selection_for_confirmation(study)

    def test_confirmation_loader_failure_and_case_mismatch_do_not_reserve(self):
        study = self.ledger.register(**self.plan)
        self._finish_selection(study)
        self.ledger.attest(study, "selection", self.proof, self._signed(study, "selection"))
        before = self.ledger._seen()
        load_pack = Mock(side_effect=OSError("pack read failed"))
        with self.assertRaisesRegex(OSError, "pack read failed"):
            self.ledger.reserve_confirmation(study, load_pack)
        load_pack.assert_called_once_with()
        cases = self.plan["confirmation"]
        wrong_cases = [dict(cases[0], input={"job": "changed"})]
        with self.assertRaisesRegex(ValueError, "case content differs from registration"):
            self.ledger.reserve_confirmation(study, lambda: (wrong_cases, {}))
        self.assertEqual(self.ledger._seen(), before)
        self.assertEqual(self.ledger.connection.execute("SELECT stage FROM stages").fetchall(), [("selection",)])
        self.assertEqual(self.ledger.connection.execute("SELECT stage FROM stage_attestations").fetchall(), [("selection",)])
        _, released, _ = self.ledger.reserve_confirmation(study, lambda: (cases, {}))
        self.assertEqual(released, cases)

    def test_wrong_key_evidence_or_study_is_refused_without_consuming_confirmation(self):
        study = self.ledger.register(**self.plan)
        self._finish_selection(study)
        changed = [dict(self.plan["selection"][0], input={"count": 7, "limit": 3}, source_sha256="b" * 64)]
        different_study = self.ledger.register(**dict(self.plan, selection=changed))
        lease = self.ledger.reserve(different_study, "selection", changed)
        self.ledger.finish(different_study, "selection", *self._arms(lease))
        signature = self._signed(study, "selection")
        wrong_key = self._signed(study, "selection", key=self._key("other-evaluator"))
        for cert, proof in ((wrong_key, self.proof), (signature, dict(self.proof, scoring_sha256="a" * 64))):
            with self.assertRaisesRegex(ValueError, "could not be verified"):
                self.ledger.attest(study, "selection", proof, cert)
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            self.ledger.attest(different_study, "selection", self.proof, signature)
        self.assertEqual(self.ledger.connection.execute("SELECT COUNT(*) FROM stages WHERE stage='confirmation'").fetchone(), (0,))
        self.assertEqual(self.ledger.connection.execute("SELECT COUNT(attestation) FROM stage_attestations").fetchone(), (0,))

    def _stored_evaluation(self, study):
        return self.ledger.connection.execute(
            "SELECT s.result, s.completed_at, a.attestation FROM stages s JOIN stage_attestations a USING (study_id, stage) "
            "WHERE study_id=? AND stage='selection'", (study,)).fetchone()

    def test_record_evaluation_commits_comparison_and_attestation_and_allows_retry(self):
        study = self.ledger.register(**self.plan)
        control, candidate = self._arms(self.ledger.reserve(study, "selection", self.plan["selection"]))
        control["observations"][0]["success"] = False
        with self.assertRaisesRegex(ValueError, "requires a completed stage result"):
            self.ledger.attestation_payload(study, "selection", self.proof)
        message = self.ledger.evaluation_payload(study, "selection", control, candidate, self.proof)
        self.assertEqual(self._stored_evaluation(study), (None, None, None))
        signature = self._sign(message)
        result = self.ledger.record_evaluation(study, "selection", control, candidate, self.proof, signature)
        stored = self._stored_evaluation(study)
        self.assertTrue(all(value is not None for value in stored))
        self.assertEqual((result["control"]["success_count"], result["candidate"]["success_count"]), (1, 2))
        self.assertEqual(message, self.ledger.attestation_payload(study, "selection", self.proof))
        self.assertEqual(result, self.ledger.record_evaluation(study, "selection", control, candidate, self.proof, signature))
        self.assertEqual(self._stored_evaluation(study), stored)

        with self.assertRaisesRegex(ValueError, "requires a reserved stage"):
            self.ledger.evaluation_payload(study, "confirmation", control, candidate, self.proof)
        with self.assertRaisesRegex(ValueError, "requires a reserved stage"):
            self.ledger.record_evaluation(study, "confirmation", control, candidate, self.proof, signature)
        reservation = self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        confirmation_arms = self._arms(reservation)
        message = self.ledger.evaluation_payload(study, "confirmation", *confirmation_arms, self.proof)
        confirmation = self.ledger.record_evaluation(study, "confirmation", *confirmation_arms, self.proof, self._sign(message))
        self.assertEqual(confirmation["suite_sha256"], reservation["conditions"]["suite"])

    def test_record_evaluation_refuses_invalid_signature_and_replacement(self):
        study = self.ledger.register(**self.plan)
        control, candidate = self._arms(self.ledger.reserve(study, "selection", self.plan["selection"]))
        message = self.ledger.evaluation_payload(study, "selection", control, candidate, self.proof)
        wrong_signature = self._sign(message, key=self._key("other-evaluator"))
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            self.ledger.record_evaluation(study, "selection", control, candidate, self.proof, wrong_signature)
        self.assertEqual(self._stored_evaluation(study), (None, None, None))
        signature = self._sign(message)
        self.ledger.record_evaluation(study, "selection", control, candidate, self.proof, signature)
        stored = self._stored_evaluation(study)

        alternate_proof = dict(self.proof, scoring_sha256="a" * 64)
        alternate_message = self.ledger.evaluation_payload(study, "selection", control, candidate, alternate_proof)
        with self.assertRaisesRegex(ValueError, "stored evaluator attestation cannot be replaced"):
            self.ledger.record_evaluation(study, "selection", control, candidate, alternate_proof, self._sign(alternate_message))
        candidate["observations"][0]["success"] = False
        with self.assertRaisesRegex(ValueError, "finished stage result cannot be replaced"):
            self.ledger.record_evaluation(study, "selection", control, candidate, self.proof, signature)
        self.assertEqual(self._stored_evaluation(study), stored)

    def test_record_evaluation_rolls_back_attestation_if_result_write_fails(self):
        study = self.ledger.register(**self.plan)
        control, candidate = self._arms(self.ledger.reserve(study, "selection", self.plan["selection"]))
        signature = self._sign(self.ledger.evaluation_payload(study, "selection", control, candidate, self.proof))
        self.ledger.connection.execute("""
            CREATE TEMP TRIGGER reject_result BEFORE UPDATE OF result ON stages BEGIN
                SELECT RAISE(ABORT, 'test result write failure');
            END
        """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "test result write failure"):
            self.ledger.record_evaluation(study, "selection", control, candidate, self.proof, signature)
        self.assertEqual(self._stored_evaluation(study), (None, None, None))

    def test_signed_selection_still_requires_minimum_gain(self):
        study = self.ledger.register(**self.plan)
        self._finish_selection(study, gain=False)
        self.ledger.attest(study, "selection", self.proof, self._signed(study, "selection"))
        with self.assertRaisesRegex(ValueError, "minimum candidate gain"):
            self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        self._assert_pack_unread(study, "minimum candidate gain")

    def test_signed_selection_still_checks_late_exposure(self):
        study = self.ledger.register(**self.plan)
        self._finish_selection(study)
        self.ledger.attest(study, "selection", self.proof, self._signed(study, "selection"))
        self.ledger.mark_exposed([dict(self.plan["confirmation"][0], id="renamed")])
        with self.assertRaisesRegex(ValueError, "became exposed"):
            self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        self._assert_pack_unread(study, "became exposed")

    def test_same_study_in_a_separate_ledger_has_a_distinct_reservation(self):
        study = self.ledger.register(**self.plan)
        first = self._finish_selection(study)
        signature = self._signed(study, "selection")
        other = SuiteLedger(self.root / "other.sqlite")
        self.addCleanup(other.close)
        self.assertEqual(study, other.register(**self.plan))
        lease = other.reserve(study, "selection", self.plan["selection"])
        control, candidate = self._arms(lease)
        control["observations"][0]["success"] = False
        self.assertEqual(first, other.finish(study, "selection", control, candidate))
        self.assertNotEqual(self.ledger.attestation_payload(study, "selection", self.proof),
                            other.attestation_payload(study, "selection", self.proof))
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            other.attest(study, "selection", self.proof, signature)

    def test_policy_requires_a_canonical_key_and_a_feasible_gain(self):
        policy = self.plan["evaluation"]
        with self.assertRaisesRegex(ValueError, "canonical ssh-ed25519"):
            self.ledger.register(**dict(self.plan, evaluation=dict(policy, public_key=policy["public_key"] + " comment")))
        for minimum in (0, True, 3):
            with self.subTest(minimum=minimum), self.assertRaisesRegex(ValueError, "feasible and positive"):
                self.ledger.register(**dict(self.plan, evaluation=dict(policy, minimum_candidate_gain=minimum)))
        self.assertEqual(self.ledger.connection.execute("SELECT COUNT(*) FROM studies").fetchone(), (0,))
