from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from evaluation.holdout_release import normalize_label_release, require_label_release


COHORT = {"label_end": "2027-03-03"}
RELEASE = {"available_at": "2027-03-03T16:00:00+00:00", "evidence_sha256": "a" * 64}


class HoldoutReleaseTests(unittest.TestCase):
    def test_normalizes_offsets_but_requires_canonical_stored_evidence(self):
        utc_z = dict(RELEASE, available_at="2027-03-03T16:00:00Z")
        jst = dict(RELEASE, available_at="2027-03-04T01:00:00+09:00")
        self.assertEqual(normalize_label_release(COHORT, RELEASE), RELEASE)
        for release in (utc_z, jst):
            with self.subTest(release=release):
                self.assertEqual(normalize_label_release(COHORT, release), RELEASE)
                with self.assertRaisesRegex(ValueError, "holdout label release evidence is required"):
                    require_label_release(COHORT, release)

    def test_rejects_invalid_evidence_and_release_before_label_end(self):
        invalid = (None, {"available_at": RELEASE["available_at"]}, dict(RELEASE, extra=True),
                   dict(RELEASE, evidence_sha256="A" * 64), dict(RELEASE, evidence_sha256="a" * 63),
                   dict(RELEASE, available_at="2027-03-03T16:00:00"),
                   dict(RELEASE, available_at="2027-03-03T16:00:00+25:00"),
                   dict(RELEASE, available_at="2027-03-03T16:00:00 Asia/Tokyo"),
                   dict(RELEASE, available_at="2027-03-02T23:59:59+00:00"),
                   dict(RELEASE, available_at="2027-03-03T00:59:59+09:00"))
        for release in invalid:
            with self.subTest(release=release), self.assertRaisesRegex(ValueError, "holdout label release evidence is required"):
                normalize_label_release(COHORT, release)

    def test_requires_actual_utc_time_to_reach_release(self):
        release_at = datetime(2027, 3, 3, 16, tzinfo=timezone.utc)
        with patch("evaluation.holdout_release._utc_now", return_value=release_at - timedelta(microseconds=1)):
            with self.assertRaisesRegex(ValueError, "holdout labels are not available"):
                require_label_release(COHORT, RELEASE)
        with patch("evaluation.holdout_release._utc_now", return_value=release_at):
            self.assertIsNone(require_label_release(COHORT, RELEASE))
