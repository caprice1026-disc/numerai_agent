import hashlib
import json
import shutil
import subprocess
import unittest

from meta_research.evaluation_summary import summarize_evaluation
from meta_research.evaluator_attestation import NAMESPACE, PROOF_FIELDS, payload as attestation_payload
from meta_research.shadow import compare
import test_meta_suite_ledger


def _canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _canonical_hash(value):
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


@unittest.skipUnless(shutil.which("ssh-keygen"), "local OpenSSH is needed for signed evaluation summaries")
class EvaluationSummaryTests(test_meta_suite_ledger.SuiteLedgerFixture):
    def setUp(self):
        super().setUp()
        self.key = self.root / "summary-evaluator"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=10)
        public_key = " ".join(self.key.with_suffix(".pub").read_text(encoding="ascii").split()[:2])
        self.plan["evaluation"] = {"public_key": public_key, "minimum_candidate_gain": 1}

    def _proof(self, stage):
        return {field: _canonical_hash([stage, field]) for field in PROOF_FIELDS}

    def _record(self, study, stage, arms):
        proof = self._proof(stage)
        payload = self.ledger.evaluation_payload(study, stage, *arms, proof)
        return self.ledger.record_evaluation(study, stage, *arms, proof, self._sign(payload))

    def _sign(self, payload):
        signed = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(self.key), "-n", NAMESPACE],
                                input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10)
        return signed.stdout.decode("ascii").replace("\r\n", "\n").strip()

    def _record_selection(self):
        study = self.ledger.register(**self.plan)
        arms = self._arms(self.ledger.reserve(study, "selection", self.plan["selection"]))
        arms[0]["observations"][0]["success"] = False
        return study, self._record(study, "selection", arms)

    def _assert_verified_study(self, confirmation_successes):
        study, selection = self._record_selection()
        reservation = self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        arms = self._arms(reservation)
        for trial in arms[1]["observations"][confirmation_successes:]:
            trial["success"] = False
        confirmation = self._record(study, "confirmation", arms)
        before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                  for path in self.root.glob(self.path.name + "*")}
        summary = summarize_evaluation(self.path, study)
        after = {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                 for path in self.root.glob(self.path.name + "*")}
        self.assertEqual(after, before)
        self.assertEqual(summary["study_id"], study)
        self.assertEqual(summary["status"], "verified")
        self.assertEqual(summary["minimum_candidate_gain"], 1)
        self.assertIs(summary["eligible"], False)
        self.assertEqual(summary["selection"]["candidate_gain"], 1)
        self.assertEqual(summary["confirmation"]["candidate_gain"], confirmation_successes - 2)
        for stage, result in (("selection", selection), ("confirmation", confirmation)):
            with self.subTest(stage=stage):
                observed = summary[stage]
                self.assertEqual(observed["result_sha256"], _canonical_hash(result))
                self.assertEqual(observed["proof_sha256"], _canonical_hash(self._proof(stage)))
                for arm in ("control", "candidate"):
                    self.assertEqual(observed[arm]["success_count"], result[arm]["success_count"])
                    self.assertEqual(observed[arm]["usage"], {"llm_tokens": 10, "wall_seconds": 2, "max_trials": 2})

    def test_signed_confirmation_tie_is_reported_without_database_writes(self):
        self._assert_verified_study(confirmation_successes=2)

    def test_signed_confirmation_candidate_loss_is_reported(self):
        self._assert_verified_study(confirmation_successes=1)

    def test_summary_requires_confirmation_record_and_signature(self):
        study, _ = self._record_selection()
        with self.assertRaises(ValueError):
            summarize_evaluation(self.path, study)
        reservation = self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        with self.assertRaises(ValueError):
            summarize_evaluation(self.path, study)
        self.ledger.finish(study, "confirmation", *self._arms(reservation))
        with self.assertRaises(ValueError):
            summarize_evaluation(self.path, study)

    def test_summary_rejects_changed_comparison_even_when_its_shape_is_valid(self):
        study, _ = self._record_selection()
        reservation = self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        arms = self._arms(reservation)
        self._record(study, "confirmation", arms)
        arms[1]["observations"][0]["success"] = False
        changed = compare(reservation["suite"], *arms)
        self.ledger.connection.execute("UPDATE stages SET result=? WHERE study_id=? AND stage='confirmation'",
                                       (_canonical_json(changed), study))
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            summarize_evaluation(self.path, study)
        self.assertEqual(self.path.read_bytes(), before)

    def test_summary_rejects_reused_selection_signature(self):
        study, _ = self._record_selection()
        reservation = self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        self._record(study, "confirmation", self._arms(reservation))
        attestations = {stage: json.loads(value) for stage, value in self.ledger.connection.execute(
            "SELECT stage, attestation FROM stage_attestations WHERE study_id=?", (study,))}
        changed = {**attestations["confirmation"], "signature": attestations["selection"]["signature"]}
        self.ledger.connection.execute("UPDATE stage_attestations SET attestation=? WHERE study_id=? AND stage='confirmation'",
                                       (_canonical_json(changed), study))
        with self.assertRaises(ValueError):
            summarize_evaluation(self.path, study)

    def test_summary_recalculates_observations_even_with_a_valid_signature(self):
        study, _ = self._record_selection()
        reservation = self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        result = self._record(study, "confirmation", self._arms(reservation))
        result["candidate"]["success_count"] = 1
        challenge, = self.ledger.connection.execute(
            "SELECT challenge FROM stage_attestations WHERE study_id=? AND stage='confirmation'", (study,)).fetchone()
        proof = self._proof("confirmation")
        message = attestation_payload(study, "confirmation", challenge, _canonical_hash(result), proof)
        self.ledger.connection.execute("UPDATE stages SET result=? WHERE study_id=? AND stage='confirmation'",
                                       (_canonical_json(result), study))
        self.ledger.connection.execute("UPDATE stage_attestations SET attestation=? WHERE study_id=? AND stage='confirmation'",
                                       (_canonical_json({"proof": proof, "signature": self._sign(message)}), study))
        with self.assertRaisesRegex(ValueError, "finished stage result cannot be replaced"):
            summarize_evaluation(self.path, study)
