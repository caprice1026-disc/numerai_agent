from datetime import datetime, timezone
from decimal import Decimal
import os
from pathlib import Path
import tempfile
import unittest

from deployment.ledger import DeploymentLedger
from monitoring.live import read_round, record_round, summarize
from registry.store import Registry


class API:
    def __init__(self, state, rounds, scores):
        self.state, self.rounds, self.scores = state, rounds, scores
        self.calls = []

    def raw_query(self, query, variables, authorization):
        self.calls.append(("raw_query", variables, authorization))
        return {"data": {"computePickles": self.state["uploads"], "submissions": self.state["submissions"]}}

    def get_current_round(self):
        self.calls.append(("get_current_round",))
        return self.state["current_round"]

    def list_rounds(self, number, limit):
        self.calls.append(("list_rounds", number, limit))
        return self.rounds

    def submission_scores(self, model_id, last_n_rounds, distinct_on_round):
        self.calls.append(("submission_scores", model_id, last_n_rounds, distinct_on_round))
        return self.scores


class LiveMonitorTests(unittest.TestCase):
    def setUp(self):
        self.when = datetime(2027, 3, 4, tzinfo=timezone.utc)
        self.state = {"model_id": "model-1", "current_round": 1413, "uploads": [{"id": "upload-1", "validationStatus": "UNKNOWN"}],
                      "submissions": [{"id": "submission-1", "selected": True, "round": {"number": 1413},
                                       "tickersAcceptedCount": 3, "tickersSubmittedCount": 3}]}
        self.round = {"id": "round-1", "number": 1413, "target": "target_jupiter_60", "resolvedGeneral": True,
                      "resolveTime": "2027-03-03T00:00:00Z",
                      "roundScoreConfigs": [{"id": "config-1", "scoreConfigId": "score-1", "name": "CORR",
                                             "displayName": "CORR", "version": "v1", "totalScoreDays": 60}]}
        self.score = {"roundId": "round-1", "roundNumber": 1413, "submissionId": "submission-1", "value": 0.1,
                      "displayName": "CORR", "version": "v1", "day": 60, "resolved": True}

    def summary(self, *, state=None, round_info=None, scores=None, expected=3, when=None):
        return summarize(self.state if state is None else state, [self.round if round_info is None else round_info],
                         [self.score] if scores is None else scores, "model-1", 1413, expected, when or self.when)

    def test_selected_counts_and_resolved_score_preserve_identity(self):
        result = self.summary()
        self.assertEqual(result["selection"], "selected")
        self.assertEqual(result["coverage"], "counts_match")
        self.assertEqual(result["scores"][0]["status"], "resolved_record")
        self.assertEqual(result["scores"][0]["final_score"], "unverified")
        self.assertEqual(result["scores"][0]["score_config_match"], "unverified")
        self.assertEqual(result["scores"][0]["record"]["version"], "v1")
        self.assertEqual(result["round"]["roundScoreConfigs"][0]["scoreConfigId"], "score-1")
        self.assertEqual(result["candidate_package_match"], "unverified")
        self.assertFalse(result["score_history_complete"])
        decimal_round = self.summary(round_info=dict(self.round, payoutFactor=Decimal("0.125")))
        self.assertEqual(decimal_round["round"]["payoutFactor"], "0.125")
        decimal_score = self.summary(scores=[dict(self.score, value=Decimal("0.123456789123456789"))])
        self.assertEqual(decimal_score["scores"][0]["record"]["value"], "0.123456789123456789")
        config = dict(self.round["roundScoreConfigs"][0], scoringStart=datetime(2026, 12, 8))
        date_round = self.summary(round_info=dict(self.round, roundScoreConfigs=[config]))
        self.assertEqual(date_round["round"]["roundScoreConfigs"][0]["scoringStart"], "2026-12-08T00:00:00")

    def test_maturity_requires_consistent_flags_time_and_metric_identity(self):
        provisional = self.summary(round_info=dict(self.round, resolvedGeneral=False), scores=[dict(self.score, resolved=False)])
        self.assertEqual(provisional["scores"][0]["status"], "provisional")
        early = self.summary(when=datetime(2027, 3, 1, tzinfo=timezone.utc))
        self.assertEqual(early["scores"][0]["status"], "unknown")
        contradiction = self.summary(scores=[dict(self.score, resolved=False)])
        self.assertEqual(contradiction["scores"][0]["status"], "unknown")
        nameless = self.summary(scores=[dict(self.score, version=None)])
        self.assertEqual(nameless["scores"][0]["status"], "unknown")
        self.assertEqual(nameless["scores"][0]["metric_identity"], "unknown")
        early_day = self.summary(scores=[dict(self.score, day=2)])
        self.assertEqual(early_day["scores"][0]["status"], "resolved_record")
        self.assertEqual(early_day["scores"][0]["final_score"], "unverified")

    def test_missing_or_ambiguous_selection_never_claims_a_score(self):
        missing = self.summary(state=dict(self.state, submissions=[]))
        self.assertEqual(missing["selection"], "not_observed")
        self.assertEqual(missing["scores"], [])
        duplicate = dict(self.state, submissions=self.state["submissions"] + [dict(self.state["submissions"][0], id="submission-2")])
        self.assertEqual(self.summary(state=duplicate)["selection"], "ambiguous")
        uncertain = dict(self.state, submissions=self.state["submissions"] + [{"id": "unknown", "selected": None, "round": {"number": 1413}}])
        self.assertEqual(self.summary(state=uncertain)["selection"], "unknown")
        foreign = self.summary(scores=[dict(self.score, submissionId="other"), dict(self.score, submissionId=None)])
        self.assertEqual(foreign["scores"], [])
        self.assertEqual(foreign["unattributed_score_count"], 1)

    def test_bad_counts_wrong_round_and_invalid_time_are_rejected_or_flagged(self):
        record = dict(self.state["submissions"][0], tickersAcceptedCount=2)
        self.assertEqual(self.summary(state=dict(self.state, submissions=[record]))["coverage"], "counts_mismatch")
        record["tickersAcceptedCount"] = 4
        self.assertEqual(self.summary(state=dict(self.state, submissions=[record]))["coverage"], "inconsistent")
        with self.assertRaisesRegex(ValueError, "round ID"):
            self.summary(scores=[dict(self.score, roundId="other")])
        with self.assertRaisesRegex(ValueError, "timezone"):
            self.summary(round_info=dict(self.round, resolveTime="2027-03-03T00:00:00"))
        with self.assertRaisesRegex(ValueError, "score value"):
            self.summary(scores=[dict(self.score, value=float("nan"))])
        with self.assertRaisesRegex(ValueError, "invalid score record"):
            self.summary(scores=[dict(self.score, roundNumber=-1)])
        with self.assertRaisesRegex(ValueError, "invalid score day"):
            self.summary(scores=[dict(self.score, day=-1)])
        with self.assertRaisesRegex(ValueError, "round response"):
            summarize(self.state, [dict(self.round, number=1412)], [], "model-1", 1413, 3, self.when)

    def test_read_only_poll_and_idempotent_record(self):
        api = API(self.state, [self.round], [self.score])
        report = read_round(api, "model-1", 1413, 3)
        self.assertEqual([call[0] for call in api.calls], ["raw_query", "get_current_round", "list_rounds", "submission_scores"])
        self.assertFalse(report["score_history_complete"])
        with self.assertRaises(ValueError):
            read_round(api, "model-1", 1413, -1)
        self.assertEqual(len(api.calls), 4)
        temp_root = Path(tempfile.gettempdir()).resolve()
        with tempfile.TemporaryDirectory(dir=temp_root) as temporary:
            self.assertEqual(Path(temporary).resolve().parent, temp_root)
            registry = Registry(Path(temporary) / "registry.sqlite")
            try:
                ledger = DeploymentLedger(registry)
                registry.connection.execute("INSERT INTO deployment_requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                            ("request", "model-1", 1413, "candidate", "query", "package", "{}", "tracking", "remote", "time"))
                record_round(ledger, "request", "obs-1", report)
                record_round(ledger, "request", "obs-1", report)
                self.assertEqual(len(ledger.observations("request")), 1)
                with self.assertRaisesRegex(ValueError, "different content"):
                    record_round(ledger, "request", "obs-1", dict(report, coverage="unknown"))
                with self.assertRaisesRegex(ValueError, "does not match"):
                    record_round(ledger, "request", "obs-2", dict(report, model_id="different"))

                registry.connection.execute("INSERT INTO deployment_requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                            ("pinned", "model-2", 1413, "candidate", "query", "package",
                                             '{"expected_tickers":3}', "tracking", "remote-2", "time"))
                pinned = dict(report, model_id="model-2")
                for count in (4, None, "3", 3.0, True):
                    with self.subTest(count=count), self.assertRaisesRegex(ValueError, "expected_tickers"):
                        record_round(ledger, "pinned", "obs-3", dict(pinned, expected_tickers=count))
                missing = {key: value for key, value in pinned.items() if key != "expected_tickers"}
                with self.assertRaisesRegex(ValueError, "expected_tickers"):
                    record_round(ledger, "pinned", "obs-3", missing)
                self.assertEqual(ledger.observations("pinned"), [])
                record_round(ledger, "pinned", "obs-3", pinned)
                self.assertEqual([item["observation"] for item in ledger.observations("pinned")], [pinned])
            finally:
                registry.close()


@unittest.skipUnless(os.environ.get("NUMERAI_TEST_PUBLIC") == "1", "public Numerai API test is opt-in")
class LiveMonitorPublicTests(unittest.TestCase):
    def test_public_round_shape_with_empty_synthetic_model_state(self):
        import numerapi

        api = numerapi.NumerAPI()
        rounds = api.list_rounds(number=1413, limit=2)
        state = {"model_id": "synthetic", "current_round": api.get_current_round(), "uploads": [], "submissions": []}
        report = summarize(state, rounds, [], "synthetic", 1413, None, datetime.now(timezone.utc))
        self.assertEqual(report["selection"], "not_observed")
        self.assertEqual(report["round"]["number"], 1413)
        self.assertIsInstance(report["round"]["roundScoreConfigs"], list)


if __name__ == "__main__":
    unittest.main()
