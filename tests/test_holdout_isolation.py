from contextlib import closing
from datetime import datetime, timezone
import os
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import lightgbm as lgb
import numpy as np
import pandas as pd

from evaluation.scorer import score
from evaluation.candidate import CandidateFiles
from evaluation.deployment_claim import claim_upload
from evaluation.deployment_handoff import build_handoff
from evaluation.holdout import HoldoutLedger, policy_hash
from evaluation.holdout_feedback import authorize_feedback
from evaluation.holdout_replay import verify_metrics
from evaluation.holdout_review import NAMESPACE, review_payload, verify_review
from evaluation import isolated_holdout
from evaluation.isolated_holdout import IsolatedHoldoutScoring
from deployment import package, predict
from deployment.handoff import NAMESPACE as HANDOFF_NAMESPACE, verify_handoff
from deployment.probe_binding import MODULES, bind
from deployment.provenance import VerifiedDeploymentLedger
from orchestrator.container_runner import execute
from orchestrator.holdout_inference import run
from orchestrator.real_candidate_package_probe import ROOT, TRAINING_IMAGE, WORKER, _write_inputs
from registry.store import Registry


RESEARCH_FEEDBACK_WORKER = """
import json
import os
from pathlib import Path
import socket

source = Path('/input')
assert {entry.name for entry in source.iterdir()} == {'feedback.json', 'research-public.txt'}
assert (source / 'research-public.txt').read_bytes() == b'synthetic public research input'
assert not os.access(source, os.W_OK)
assert (os.geteuid(), os.getegid()) == (65534, 65534)
assert {name for _, name in socket.if_nameindex()} == {'lo'}
assert not Path('/var/run/docker.sock').exists()
assert {'OPENAI_API_KEY', 'NUMERAI_META_OPENAI_API_KEY', 'NUMERAI_MCP_AUTH',
        'NUMERAI_FEEDBACK_TEST_HOST_SECRET'}.isdisjoint(os.environ)
for name in ('labels-canary.txt', 'cache-canary.txt'):
    try:
        with Path('/evaluator', name).open('rb'):
            raise AssertionError('private evaluator canary is readable')
    except (FileNotFoundError, PermissionError):
        pass
notice = (source / 'feedback.json').read_bytes()
assert set(json.loads(notice)) == {'version', 'candidate_id', 'decision'}
Path('/output/feedback.json').write_bytes(notice)
"""


def sign_statement(key, message, *, namespace=NAMESPACE):
    result = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", namespace],
                            input=message, capture_output=True, check=True, timeout=10)
    return result.stdout.decode("ascii")


def make_signing_key(path):
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True,
                   capture_output=True, timeout=10)
    return " ".join(path.with_suffix(".pub").read_text(encoding="ascii").split()[:2])


def export_feedback(database, query, candidate_id, destination):
    command = [sys.executable, "-X", "utf8", "-B", "-m", "evaluation.holdout_feedback",
               str(database), query, candidate_id, str(destination)]
    return subprocess.run(command, capture_output=True, text=True, timeout=30)


@unittest.skipUnless(os.environ.get("NUMERAI_TEST_HOSTED") == "1", "Docker integration is opt-in")
class HoldoutIsolationTests(unittest.TestCase):
    def test_feature_only_container_and_separate_scoring(self):
        image = os.environ.get("NUMERAI_TOY_IMAGE", "numerai-toy-runner:local")
        image_id = subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True).strip()
        features = ["feature_a", "feature_b"]
        x = pd.DataFrame({"feature_a": np.arange(80), "feature_b": np.arange(80)[::-1]})
        parameters = {"objective": "regression", "verbosity": -1, "num_threads": 1, "min_data_in_leaf": 10}
        candidate = lgb.train(parameters, lgb.Dataset(x, label=np.arange(80) / 79), num_boost_round=5)
        baseline = lgb.train(parameters, lgb.Dataset(x, label=np.arange(80)[::-1] / 79), num_boost_round=5)
        data = x.copy()
        data.insert(0, "numerai_ticker", [f"s{i}" for i in range(80)])
        data.insert(0, "date", ["2026-01-01"] * 80)
        data["target_jupiter_60"] = np.arange(80) / 79
        data["private_note"] = "SECRET-HOLDOUT-LABEL"
        feature_data = data[["date", "numerai_ticker", *features]].copy()
        feature_data.attrs["sentinel"] = "synthetic metadata stays with the caller"
        runtime = {"python": "3.13", "lightgbm": "4.5.0", "cloudpickle": "3.1.2"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = Registry(root / "registry.sqlite")
            registry.register_trial("synthetic", {"synthetic": True})
            try:
                with patch("orchestrator.holdout_inference.execute", side_effect=AssertionError("unexpected Docker execution")):
                    with self.assertRaisesRegex(ValueError, "feature-only|feature columns"):
                        run(registry, "synthetic", "invalid", image_id, root / "invalid", data.drop(columns="private_note"),
                            candidate.model_to_string().encode(), baseline.model_to_string().encode(), features, [], runtime)
                self.assertFalse((root / "invalid").exists())
                with self.assertRaisesRegex(ValueError, "unknown attempt"):
                    registry.get_attempt("holdout-inference:invalid")
                unsafe = root / "unsafe"
                (unsafe / "input").mkdir(parents=True)
                (unsafe / "output").mkdir()
                existing = unsafe / "output/predictions.parquet"
                existing.write_bytes(b"preserve")
                with self.assertRaisesRegex(ValueError, "output exists before"):
                    run(registry, "synthetic", "unsafe", image_id, unsafe, feature_data,
                        candidate.model_to_string().encode(), baseline.model_to_string().encode(), features, [], runtime)
                self.assertEqual(existing.read_bytes(), b"preserve")
                with self.assertRaisesRegex(ValueError, "unknown attempt"):
                    registry.get_attempt("holdout-inference:unsafe")
                predictions, evidence = run(registry, "synthetic", "query", image_id, root / "job", feature_data,
                                            candidate.model_to_string().encode(), baseline.model_to_string().encode(),
                                            features, [], runtime)
                staged = pd.read_parquet(root / "job/input/features.parquet")
                self.assertEqual(staged.columns.tolist(), ["date", "numerai_ticker"] + features)
                self.assertNotIn("sentinel", staged.attrs)
                self.assertEqual(feature_data.attrs["sentinel"], "synthetic metadata stays with the caller")
                self.assertTrue(all(b"SECRET-HOLDOUT-LABEL" not in path.read_bytes()
                                    for path in (root / "job/input").iterdir()))
                targets = data[["date", "numerai_ticker", "target_jupiter_60"]].rename(columns={"target_jupiter_60": "target"})
                candidate_predictions = predictions[["date", "numerai_ticker", "candidate"]].rename(columns={"candidate": "prediction"})
                baseline_predictions = predictions[["date", "numerai_ticker", "baseline"]].rename(columns={"baseline": "prediction"})
                metrics = score(targets, candidate_predictions, baseline_predictions, "synthetic-v1")
                self.assertGreater(metrics["mean_difference"], 0.1)
                with self.assertRaisesRegex(ValueError, "key sets"):
                    score(targets, candidate_predictions.iloc[:-1], baseline_predictions, "synthetic-v1")
                self.assertEqual(evidence["runner"]["exit_code"], 0)
            finally:
                try:
                    name = registry.get_attempt("holdout-inference:query")["external_job_id"]
                    subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
                except ValueError:
                    pass
                registry.close()

    @unittest.skipUnless(shutil.which("ssh-keygen"), "local OpenSSH is needed to verify the holdout review")
    def test_isolated_scoring_is_bound_to_ledger_and_frozen_inputs(self):
        self.exercise_isolated_scoring(min_dates=1, expected_decision="pass")

    @unittest.skipUnless(shutil.which("ssh-keygen"), "local OpenSSH is needed to verify the holdout review")
    def test_signed_failure_feedback_cannot_be_reissued_after_exposure(self):
        self.exercise_isolated_scoring(min_dates=3, expected_decision="fail")

    def exercise_isolated_scoring(self, *, min_dates, expected_decision):
        image = os.environ.get("NUMERAI_TOY_IMAGE", "numerai-toy-runner:local")
        image_id = subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True).strip()
        x = pd.DataFrame({"feature_a": np.arange(80), "feature_b": np.arange(80)[::-1]})
        parameters = {"objective": "regression", "verbosity": -1, "num_threads": 1, "min_data_in_leaf": 10}
        candidate = lgb.train(parameters, lgb.Dataset(x, label=np.arange(80) / 79), num_boost_round=5)
        baseline = lgb.train(parameters, lgb.Dataset(x, label=np.arange(80)[::-1] / 79), num_boost_round=5)
        data = x.copy()
        data.insert(0, "numerai_ticker", [f"s{i}" for i in range(80)])
        data.insert(0, "date", ["2026-01-01"] * 80)
        data["target_jupiter_60"] = np.arange(80) / 79
        dependencies = {"python": "3.13", "lightgbm": "4.5.0", "cloudpickle": "3.1.2",
                        "package_sha256": hashlib.sha256(Path(package.__file__).read_bytes()).hexdigest()}
        components = {"model": candidate.model_to_string().encode(), "inference_code": Path(predict.__file__).read_bytes(),
                      "features": json.dumps({"features": ["feature_a", "feature_b"], "missing_features": []}).encode(),
                      "dependencies": json.dumps(dependencies).encode(),
                      **{name: b'{"mode":"none"}' for name in ("preprocessing", "neutralization", "ensemble")}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = Registry(root / "registry.sqlite")
            registry.register_trial("synthetic", {"synthetic": True})
            query = None
            try:
                holdout = HoldoutLedger(registry)
                artifacts = {}
                for name, content in components.items():
                    path = root / ("component-" + name)
                    path.write_bytes(content)
                    registry.register_artifact(name, "synthetic", name, path, "research")
                    artifacts[name] = name
                candidate_id = CandidateFiles(registry).register(artifacts)
                dataset = root / "dataset.parquet"
                data.to_parquet(dataset, index=False)
                model = root / "baseline.txt"
                model.write_text(baseline.model_to_string(), encoding="utf-8")
                registry.register_artifact("dataset", "synthetic", "holdout_dataset", dataset, "protected")
                registry.register_artifact("baseline", "synthetic", "baseline_model", model, "research")
                keys = [["2026-01-01", value] for value in sorted(data["numerai_ticker"])]
                coverage = hashlib.sha256(json.dumps(keys, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
                policy = {"min_dates": min_dates, "min_mean_difference": 0.01, "min_yearly_difference": -0.1,
                          "scorer_version": "synthetic-v1", "numerai_tools_version": version("numerai-tools")}
                cohort = {"start": "2026-01-01", "end": "2026-01-01", "label_start": "2026-01-02",
                          "label_end": "2026-04-01", "target": "target_jupiter_60", "dataset_sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
                          "coverage_sha256": coverage, "policy_sha256": policy_hash(policy),
                          "exposure_history_sha256": holdout.exposure_history_hash(), "max_queries": 1}
                holdout.register_cohort("cohort", cohort)
                scoring = IsolatedHoldoutScoring(registry)
                scoring.configure("cohort", "dataset", "baseline",
                                  label_release={"available_at": "2026-04-02T00:00:00+00:00", "evidence_sha256": "f" * 64})
                key, other_key = root / "test-holdout-reviewer", root / "other-reviewer"
                public_key, other_public_key = make_signing_key(key), make_signing_key(other_key)
                scoring.configure_isolation("cohort", image_id, review_public_key=public_key)
                with patch.object(scoring, "_inputs", side_effect=AssertionError("unexpected protected input read")):
                    scoring.configure_isolation("cohort", image_id, review_public_key=public_key)
                    with self.assertRaisesRegex(ValueError, "key|isolation|fixed"):
                        scoring.configure_isolation("cohort", image_id, review_public_key=other_public_key)
                query = holdout.reserve("cohort", candidate_id)
                holdout.claim(query, "job")
                evidence = {"point_in_time_sha256": "1" * 64, "holdout_independence_sha256": "2" * 64,
                            "candidate_reproducibility_sha256": "3" * 64}
                message = review_payload(registry.connection, query, evidence)
                signature = sign_statement(key, message)
                wrong_signature = sign_statement(other_key, message)
                review = verify_review(registry.connection, query, evidence, public_key, signature)
                self.assertEqual(review, {"candidate_id": candidate_id, "approved": True,
                                          "receipt_sha256": hashlib.sha256(message).hexdigest()})
                review_options = {"review_public_key": public_key, "review_evidence": evidence,
                                  "review_signature": signature}
                inference = root / "inference"
                with self.assertRaisesRegex(ValueError, "use score_and_finish_isolated"):
                    scoring.score_and_finish(query, policy, review)
                with patch.object(scoring, "_inputs", side_effect=AssertionError("unexpected protected input read")):
                    with self.assertRaisesRegex(ValueError, "signature"):
                        scoring.score_and_finish_isolated(query, policy, evidence, inference)
                    with self.assertRaisesRegex(ValueError, "evidence|review"):
                        scoring.score_and_finish_isolated(query, policy, review, inference, signature=signature)
                    with self.assertRaisesRegex(ValueError, "signature|key"):
                        scoring.score_and_finish_isolated(query, policy, evidence, inference, signature=wrong_signature)
                    with self.assertRaisesRegex(ValueError, "key|review"):
                        verify_review(registry.connection, query, evidence, other_public_key, wrong_signature)
                    with self.assertRaisesRegex(ValueError, "policy does not match"):
                        scoring.score_and_finish_isolated(query, dict(policy, min_dates=2), evidence, inference, signature=signature)
                approval_sql = "SELECT * FROM holdout_score_approvals WHERE query_id = ?"
                start_sql = "SELECT 1 FROM holdout_inference_starts WHERE query_id = ?"
                self.assertIsNone(registry.connection.execute(approval_sql, (query,)).fetchone())
                self.assertIsNone(registry.connection.execute(start_sql, (query,)).fetchone())
                self.assertFalse(inference.exists())

                before_release = datetime(2026, 4, 1, tzinfo=timezone.utc)
                with (patch("evaluation.holdout_release._utc_now", return_value=before_release),
                      patch.object(scoring, "_artifact", side_effect=AssertionError("artifact read before label release"))):
                    with self.assertRaisesRegex(ValueError, "labels are not available"):
                        scoring.score_and_finish_isolated(query, policy, evidence, inference, signature=signature)
                early_approval = registry.connection.execute(approval_sql, (query,)).fetchone()
                self.assertIsNone(registry.connection.execute(start_sql, (query,)).fetchone())
                self.assertFalse(inference.exists())

                self.assert_wrong_prediction_keys_stop_scoring(registry, query, policy, evidence, signature, root)
                self.assert_targets_read_after_checkpoint(scoring, query, policy, evidence, signature, inference, expected_decision)
                approved = registry.connection.execute(approval_sql, (query,)).fetchone()
                self.assertIsNotNone(approved)
                if early_approval is not None:
                    self.assertEqual(approved, early_approval)
                self.assertEqual(holdout.get_protected_receipt(query)["review"], review)
                scoring.verify(query, candidate_id)
                if expected_decision == "fail":
                    self.assert_failure_feedback_after_exposure(holdout, root, query, candidate_id, cohort)
                    return
                with patch.object(scoring, "_inputs", side_effect=AssertionError("unexpected protected input read")):
                    registry.connection.execute("SAVEPOINT missing_approval")
                    try:
                        registry.connection.execute("DELETE FROM holdout_score_approvals WHERE query_id = ?", (query,))
                        with self.assertRaisesRegex(ValueError, "approval.*missing"):
                            scoring.verify(query, candidate_id)
                        with self.assertRaisesRegex(ValueError, "approval.*missing"):
                            verify_metrics(scoring, query)
                    finally:
                        registry.connection.execute("ROLLBACK TO missing_approval")
                        registry.connection.execute("RELEASE missing_approval")
                database = root / "registry.sqlite"
                before_replay = database.read_bytes()
                with (patch("evaluation.holdout_release._utc_now", return_value=before_release),
                      patch.object(scoring, "_artifact", side_effect=AssertionError("artifact replay before label release"))):
                    with self.assertRaisesRegex(ValueError, "labels are not available"):
                        verify_metrics(scoring, query)
                self.assertEqual(database.read_bytes(), before_replay)
                verify_metrics(scoring, query)
                self.assertEqual(database.read_bytes(), before_replay)
                self.assertEqual(scoring.score_and_finish_isolated(query, policy, evidence, inference, signature=signature), "pass")
                attempt = registry.get_attempt("holdout-inference:" + query)
                registry.connection.execute("DELETE FROM holdout_scoring_proofs WHERE query_id = ?", (query,))
                alternate = dict(evidence, point_in_time_sha256="4" * 64)
                alternate_signature = sign_statement(key, review_payload(registry.connection, query, alternate))
                with patch.object(scoring, "_inputs", side_effect=AssertionError("unexpected protected input read")):
                    with self.assertRaisesRegex(ValueError, "different review"):
                        scoring.score_and_finish_isolated(query, policy, alternate, inference, signature=alternate_signature)
                self.assertEqual(registry.connection.execute(approval_sql, (query,)).fetchone(), approved)
                self.assertEqual(scoring.score_and_finish_isolated(query, policy, evidence, inference, signature=signature), "pass")
                self.assertEqual(registry.get_attempt("holdout-inference:" + query), attempt)
                registry.connection.execute("DELETE FROM holdout_scoring_proofs WHERE query_id = ?", (query,))
                predictions = root / "inference/output/predictions.parquet"
                original_predictions = predictions.read_bytes()
                changed = pd.read_parquet(predictions)
                changed.loc[0, "candidate"] = 0.123456789
                changed.to_parquet(predictions, index=False)
                with self.assertRaisesRegex(ValueError, "checkpoint differs"):
                    scoring.score_and_finish_isolated(query, policy, evidence, inference, signature=signature)
                predictions.write_bytes(original_predictions)
                self.assertEqual(scoring.score_and_finish_isolated(query, policy, evidence, inference, signature=signature), "pass")
                payload = self.assert_authorized_feedback(scoring, query, candidate_id, predictions)
                self.assert_research_feedback_boundary(registry, root / "publication", image_id, query, candidate_id, payload)
                package_sha256 = self.bind_fixture_package(registry, candidate_id, root / "package-probe")
                deployment = self.assert_review_gates_deployment(registry, candidate_id, query, package_sha256,
                                                                  review_options, key)
                self.assert_verified_handoff(deployment, root / "receiver", key, review_options)
                predictions.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "predictions are missing or inconsistent"):
                    scoring.verify(query, candidate_id)
                predictions.write_bytes(original_predictions)
                registry.connection.execute("DELETE FROM holdout_scoring_proofs WHERE query_id = ?", (query,))
                registry.connection.execute("DELETE FROM holdout_inference_checkpoints WHERE query_id = ?", (query,))
                with self.assertRaisesRegex(ValueError, "manual reconciliation"):
                    scoring.score_and_finish_isolated(query, policy, evidence, inference, signature=signature)
                self.assertEqual(registry.get_attempt("holdout-inference:" + query), attempt)
            finally:
                if query is not None:
                    try:
                        name = registry.get_attempt("holdout-inference:" + query)["external_job_id"]
                        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
                    except ValueError:
                        pass
                registry.close()

    def assert_failure_feedback_after_exposure(self, holdout, root, query, candidate_id, cohort):
        database, exported = root / "registry.sqlite", root / "feedback.json"
        expected = (json.dumps({"version": 1, "candidate_id": candidate_id, "decision": "fail"},
                               sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        result = export_feedback(database, query, candidate_id, exported)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual(exported.read_bytes(), expected)
        records = "SELECT query_id, receipt_sha256, feedback_sha256, authorized_at FROM holdout_feedback_releases"
        release, = holdout.connection.execute(records).fetchall()
        self.assertEqual((release[0], release[2]), (query, hashlib.sha256(expected).hexdigest()))

        interval = {field: cohort[field] for field in ("start", "end", "label_start", "label_end", "target")}
        holdout.record_exposure("feedback-late-exposure", {**interval, "source": "fixture", "evidence_sha256": "e" * 64})
        retry = root / "retry-feedback.json"
        result = export_feedback(database, query, candidate_id, retry)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, "", "holdout feedback unavailable\n"))
        self.assertFalse(retry.exists())
        self.assertEqual(exported.read_bytes(), expected)
        self.assertEqual(holdout.connection.execute(records).fetchall(), [release])

    def assert_authorized_feedback(self, scoring, query, candidate_id, predictions):
        connection = scoring.connection
        receipt = HoldoutLedger(scoring.registry).get_protected_receipt(query)
        with patch("evaluation.holdout_replay._replay_metrics", return_value=dict(receipt["metrics"], mean_difference=0.0)) as replay:
            with self.assertRaisesRegex(ValueError, "metrics differ"):
                authorize_feedback(scoring, query, candidate_id)
        replay.assert_called_once()
        if connection.execute("SELECT 1 FROM sqlite_master WHERE name='holdout_feedback_releases'").fetchone():
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM holdout_feedback_releases").fetchone(), (0,))

        expected = {"version": 1, "candidate_id": candidate_id, "decision": "pass"}
        payload = authorize_feedback(scoring, query, candidate_id)
        self.assertEqual(payload, (json.dumps(expected, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))
        self.assertEqual(json.loads(payload), expected)
        sql = "SELECT query_id, receipt_sha256, feedback_sha256, authorized_at FROM holdout_feedback_releases"
        release, = connection.execute(sql).fetchall()
        receipt_sha256, = connection.execute("SELECT sha256 FROM holdout_receipts WHERE query_id=?", (query,)).fetchone()
        self.assertEqual(release[:3], (query, receipt_sha256, hashlib.sha256(payload).hexdigest()))
        self.assertTrue(release[3])
        self.assertEqual(authorize_feedback(scoring, query, candidate_id), payload)

        wrong_candidate = hashlib.sha256(b"unrelated candidate").hexdigest()
        with self.assertRaisesRegex(ValueError, "candidate|query|proof"):
            authorize_feedback(scoring, query, wrong_candidate)
        connection.execute("UPDATE holdout_queries SET decision='fail' WHERE query_id=?", (query,))
        try:
            with self.assertRaisesRegex(ValueError, "decision|proof|receipt"):
                authorize_feedback(scoring, query, candidate_id)
        finally:
            connection.execute("UPDATE holdout_queries SET decision='pass' WHERE query_id=?", (query,))
        original = predictions.read_bytes()
        try:
            predictions.write_bytes(b"changed synthetic predictions")
            with self.assertRaisesRegex(ValueError, "predictions|artifact"):
                authorize_feedback(scoring, query, candidate_id)
        finally:
            predictions.write_bytes(original)
        self.assertEqual(connection.execute(sql).fetchall(), [release])
        return payload

    def assert_research_feedback_boundary(self, registry, root, image_id, query, candidate_id, payload):
        inputs, outputs, evaluator = (root / name for name in ("input", "output", "evaluator"))
        for directory in (inputs, outputs, evaluator):
            directory.mkdir(parents=True)
        (evaluator / "labels-canary.txt").write_bytes(b"synthetic private labels")
        (evaluator / "cache-canary.txt").write_bytes(b"synthetic private cache")
        exported = inputs / "feedback.json"
        result = export_feedback(root.parent / "registry.sqlite", query, candidate_id, exported)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(exported.read_bytes(), payload)
        (inputs / "research-public.txt").write_bytes(b"synthetic public research input")
        if os.name != "nt":
            outputs.chmod(0o777)
        attempt = "research-feedback-worker"
        job = "numerai-research-feedback-" + hashlib.sha256(str(root).encode()).hexdigest()[:20]
        registry.reserve_attempt(attempt, attempt, "synthetic", "research-feedback", job)
        try:
            with patch.dict(os.environ, NUMERAI_FEEDBACK_TEST_HOST_SECRET="synthetic host marker"):
                result = execute(registry, attempt, image_id, inputs, outputs,
                                 ["python", "-I", "-B", "-c", RESEARCH_FEEDBACK_WORKER],
                                 1, 1024, 120, trusted_image_ids=[image_id])
            if result["exit_code"] != 0:
                logs = subprocess.run(["docker", "logs", job], capture_output=True, text=True, check=False, timeout=15)
                self.fail(f"research feedback worker failed: {logs.stderr}")
            self.assertFalse(result["timed_out"])
            info, = json.loads(subprocess.check_output(["docker", "container", "inspect", job], text=True, timeout=15))
            self.assertEqual(info["Image"], image_id)
            self.assertEqual(info["HostConfig"]["NetworkMode"], "none")
            self.assertTrue(info["HostConfig"]["ReadonlyRootfs"])
            self.assertEqual(sorted((mount["Type"], mount["Destination"], mount["RW"]) for mount in info["Mounts"]),
                             [("bind", "/input", False), ("bind", "/output", True)])
            self.assertEqual({item.name for item in outputs.iterdir()}, {"feedback.json"})
            self.assertEqual((outputs / "feedback.json").read_bytes(), payload)
        finally:
            subprocess.run(["docker", "rm", "-f", job], capture_output=True, check=False, timeout=15)

    def assert_wrong_prediction_keys_stop_scoring(self, registry, query, policy, evidence, signature, root):
        def wrong_inference(source, attempt_id, image_id, inputs, outputs, *_args, **_kwargs):
            attempt = source.get_attempt(attempt_id)
            self.assertTrue(source.start_attempt(attempt_id, attempt["external_job_id"]))
            staged = pd.read_parquet(inputs / "features.parquet")
            predictions = staged[["date", "numerai_ticker"]].assign(candidate=np.linspace(0.1, 0.9, len(staged)),
                                                                      baseline=np.linspace(0.9, 0.1, len(staged)))
            predictions.iloc[0, predictions.columns.get_loc("numerai_ticker")] = "unmatched-fixture-ticker"
            predictions.to_parquet(outputs / "predictions.parquet", index=False)
            result = {"spec_sha256": "a" * 64, "exit_code": 0, "timed_out": False}
            source.finish_attempt(attempt_id, "succeeded", result)
            return result

        with closing(Registry(root / "wrong-predictions.sqlite")) as branch:
            registry.connection.backup(branch.connection)
            scoring = IsolatedHoldoutScoring(branch)
            with (patch("orchestrator.holdout_inference.execute", side_effect=wrong_inference) as execution,
                  patch.object(isolated_holdout, "load_targets", side_effect=AssertionError("labels decoded for wrong keys"))):
                with self.assertRaisesRegex(ValueError, "coverage|key"):
                    scoring.score_and_finish_isolated(query, policy, evidence, root / "wrong-predictions", signature=signature)
            execution.assert_called_once()
            self.assertIsNone(branch.connection.execute(
                "SELECT 1 FROM holdout_inference_checkpoints WHERE query_id=?", (query,)).fetchone())
            self.assertIsNone(branch.connection.execute(
                "SELECT 1 FROM holdout_receipts WHERE query_id=?", (query,)).fetchone())

    def assert_targets_read_after_checkpoint(self, scoring, query, policy, evidence, signature, inference, expected_decision):
        read_inputs = scoring._inputs
        load_features = isolated_holdout.load_features
        load_targets = isolated_holdout.load_targets
        verify_predictions = isolated_holdout.verify_predictions
        expected = ["date", "numerai_ticker", "feature_a", "feature_b"]
        validated = False

        def read_after_approval(*args, **kwargs):
            self.assertIsNotNone(scoring.connection.execute(
                "SELECT 1 FROM holdout_score_approvals WHERE query_id=?", (query,)).fetchone())
            return read_inputs(*args, **kwargs)

        def read_features_only(*args, **kwargs):
            parquet, features, keys = load_features(*args, **kwargs)
            self.assertEqual(features.columns.tolist(), expected)
            return parquet, features, keys

        def verify_before_targets(*args, **kwargs):
            nonlocal validated
            result = verify_predictions(*args, **kwargs)
            validated = True
            return result

        def read_targets_after_commit(*args, **kwargs):
            self.assertTrue(validated)
            database = (inference.parent / "registry.sqlite").resolve(strict=True).as_uri() + "?mode=ro"
            with closing(sqlite3.connect(database, uri=True)) as connection:
                checkpoint = connection.execute(
                    "SELECT 1 FROM holdout_inference_checkpoints WHERE query_id=?", (query,)).fetchone()
            self.assertIsNotNone(checkpoint)
            return load_targets(*args, **kwargs)

        with (patch.object(scoring, "_inputs", side_effect=read_after_approval),
              patch.object(isolated_holdout, "load_features", side_effect=read_features_only) as feature_reader,
              patch.object(isolated_holdout.holdout_inference, "run", wraps=run) as runner,
              patch.object(isolated_holdout, "verify_predictions", side_effect=verify_before_targets),
              patch.object(isolated_holdout, "load_targets", side_effect=read_targets_after_commit) as target_reader):
            self.assertEqual(scoring.score_and_finish_isolated(query, policy, evidence, inference, signature=signature),
                             expected_decision)
        feature_reader.assert_called_once()
        runner.assert_called_once()
        self.assertEqual(runner.call_args.args[5].columns.tolist(), expected)
        target_reader.assert_called_once()

    def bind_fixture_package(self, registry, candidate_id, probe):
        probe.mkdir()
        inputs, outputs = probe / "package-input", probe / "package-output"
        contents = CandidateFiles(registry).read(candidate_id)
        _write_inputs(inputs, {"worker.py": WORKER.encode(),
                               "settings.json": json.dumps({"candidate_id": candidate_id}, sort_keys=True).encode(),
                               **{"components/" + name: content for name, content in contents.items()},
                               **{name: (ROOT / name).read_bytes() for name in MODULES}})
        outputs.mkdir()
        job = "numerai-holdout-package-" + hashlib.sha256(str(probe).encode()).hexdigest()[:20]
        try:
            with closing(Registry(probe / "registry.sqlite")) as source:
                source.register_trial("package-probe", {"candidate_id": candidate_id, "training_image": TRAINING_IMAGE})
                source.transition("package-probe", "start", "running", {})
                source.reserve_attempt("package", "package", "package-probe", "package", job)
                result = execute(source, "package", TRAINING_IMAGE, inputs, outputs, ["python", "/input/worker.py"],
                                 1, 4096, 120, trusted_image_ids=[TRAINING_IMAGE])
                self.assertEqual((result["exit_code"], result["timed_out"]), (0, False))
                source.register_artifact("package", "package-probe", "package", outputs / "candidate.pkl", "research")
                source.register_artifact("package-report", "package-probe", "report", outputs / "package.json", "research")
                source.transition("package-probe", "complete", "succeeded", {})
            return bind(registry, candidate_id, probe, "submission-package", "synthetic")
        finally:
            subprocess.run(["docker", "rm", "-f", job], capture_output=True, check=False, timeout=15)

    def assert_review_gates_deployment(self, registry, candidate_id, query, package_sha256, review_options, key):
        request = {"request_id": "request", "model_id": "model", "round_number": 1413, "candidate_id": candidate_id,
                   "holdout_query_id": query, "package_sha256": package_sha256,
                   "spec": {"synthetic": True, "remote_kind": "upload"}}
        with self.assertRaisesRegex(ValueError, "independent review evidence is not verified"):
            VerifiedDeploymentLedger(registry).prepare(**request)

        changed = dict(review_options["review_evidence"], point_in_time_sha256="4" * 64)
        mismatched = dict(review_options, review_evidence=changed)
        with self.assertRaisesRegex(ValueError, "review|signature"):
            VerifiedDeploymentLedger(registry, **mismatched).prepare(**request)
        mismatched["review_signature"] = sign_statement(key, review_payload(registry.connection, query, changed))
        with self.assertRaisesRegex(ValueError, "review|receipt"):
            VerifiedDeploymentLedger(registry, **mismatched).prepare(**request)

        deployment = VerifiedDeploymentLedger(registry, **review_options)
        with self.assertRaisesRegex(ValueError, "package is not bound to candidate"):
            deployment.prepare(**dict(request, package_sha256="d" * 64))
        receipt = HoldoutLedger(registry).get_protected_receipt(query)
        mismatched_metrics = dict(receipt["metrics"], mean_difference=0.0)
        with patch("evaluation.holdout_replay._replay_metrics", return_value=mismatched_metrics) as replay:
            with self.assertRaisesRegex(ValueError, "metrics|difference"):
                deployment.prepare(**request)
        replay.assert_called()
        self.assertIsNone(registry.connection.execute("SELECT 1 FROM deployment_requests").fetchone())
        deployment.prepare(**request)
        prepared = deployment.get_request("request")
        self.assertEqual((prepared["state"], prepared["candidate_id"], prepared["package_sha256"]),
                         ("prepared", candidate_id, package_sha256))
        self.assertIsNone(prepared["remote_id"])
        with self.assertRaisesRegex(ValueError, "signed independent review differs"):
            VerifiedDeploymentLedger(registry, **mismatched).claim_send("request")
        with patch("evaluation.holdout_replay._replay_metrics", return_value=mismatched_metrics):
            with self.assertRaisesRegex(ValueError, "isolated holdout metrics differ from replayed predictions"):
                deployment.claim_send("request")
        self.assertEqual(deployment.get_request("request"), prepared)
        return deployment

    def assert_verified_handoff(self, deployment, receiver, key, review_options):
        request_id = "request"
        request = deployment.get_request(request_id)
        database = receiver.parent / "registry.sqlite"
        before = database.read_bytes()
        payload = build_handoff(deployment, request_id)
        evidence = receiver.parent / "review-evidence.json"
        evidence.write_text(json.dumps(review_options["review_evidence"]), encoding="utf-8")
        review_signature = receiver.parent / "review.sig"
        review_signature.write_text(review_options["review_signature"], encoding="ascii")
        evaluator_key = receiver.parent / "evaluator"
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(evaluator_key)],
                       check=True, capture_output=True, timeout=10)
        signature = sign_statement(evaluator_key, payload, namespace=HANDOFF_NAMESPACE)
        artifact_id, = deployment.registry.connection.execute(
            "SELECT artifact_id FROM candidate_packages WHERE candidate_id = ? AND sha256 = ?",
            (request["candidate_id"], request["package_sha256"])).fetchone()
        artifact = deployment.registry.get_artifact(artifact_id)

        receiver.mkdir()
        transferred_package = receiver / "candidate.pkl"
        manifest = receiver / "handoff.json"
        signature_file = receiver / "handoff.sig"
        trusted_key = receiver / "evaluator.pub"
        shutil.copyfile(artifact["path"], transferred_package)
        shutil.copyfile(evaluator_key.with_suffix(".pub"), trusted_key)
        result = subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "evaluation.deployment_handoff",
                                 str(database), request_id, str(key.with_suffix(".pub")), str(evidence),
                                 str(review_signature), str(manifest)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(manifest.read_bytes(), payload)
        signature_file.write_bytes(signature.encode("ascii"))
        self.assertEqual({path.name for path in receiver.iterdir()},
                         {transferred_package.name, manifest.name, signature_file.name, trusted_key.name})

        public_key = " ".join(trusted_key.read_text(encoding="ascii").split()[:2])
        arguments = (manifest.read_bytes(), public_key, signature_file.read_text(encoding="ascii"), transferred_package)
        identity = {"request_id": request_id, "model_id": request["model_id"], "round_number": request["round_number"]}
        observed = verify_handoff(*arguments, **identity)
        self.assertEqual(observed["scope"], "deployment_preparation")
        self.assertEqual(observed["package_sha256"], request["package_sha256"])
        self.assertNotIn(b'"metrics"', payload)
        with self.assertRaises(ValueError):
            verify_handoff(*arguments, **dict(identity, request_id="another-request"))
        changed_package = receiver.parent / "changed-candidate.pkl"
        changed_package.write_bytes(b"changed transfer fixture")
        with self.assertRaises(ValueError):
            verify_handoff(*arguments[:3], changed_package, **identity)

        # Branch the synthetic ledger so the unexposed checkpoint recovery tests can still run.
        with closing(Registry(receiver.parent / "exposure-registry.sqlite")) as exposed_registry:
            deployment.registry.connection.backup(exposed_registry.connection)
            exposed_deployment = VerifiedDeploymentLedger(exposed_registry, **review_options)
            holdout = HoldoutLedger(exposed_registry)
            query = request["holdout_query_id"]
            exposed_deployment.prepare("other-request", "other-model", request["round_number"], request["candidate_id"],
                                       query, request["package_sha256"], request["spec"])
            other_statement = json.loads(build_handoff(exposed_deployment, "other-request"))
            self.assertTrue(claim_upload(exposed_deployment, other_statement, request["spec"]))
            self.assertFalse(claim_upload(exposed_deployment, other_statement, request["spec"]))
            with self.assertRaisesRegex(ValueError, "not prepared for handoff"):
                build_handoff(exposed_deployment, "other-request")
            self.assertEqual(exposed_deployment.get_request("other-request")["state"], "sending")

            cohort = holdout.get_protected_receipt(query)["cohort"]
            exposure = {field: cohort[field] for field in ("start", "end", "label_start", "label_end", "target")}
            holdout.record_exposure("late-exposure", {**exposure, "source": "fixture", "evidence_sha256": "e" * 64})
            with self.assertRaisesRegex(ValueError, "no matching passed holdout"):
                build_handoff(exposed_deployment, request_id)
            with self.assertRaisesRegex(ValueError, "no matching passed holdout"):
                claim_upload(exposed_deployment, observed, request["spec"])
            self.assertEqual(exposed_deployment.get_request(request_id), request)
            self.assertEqual(verify_handoff(*arguments, **identity), observed)

        self.assertEqual(deployment.get_request(request_id), request)
        self.assertEqual(database.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
