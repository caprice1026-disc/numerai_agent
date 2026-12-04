import unittest

import numpy as np
import pandas as pd
from numerai_tools.scoring import numerai_corr

from evaluation.scorer import score


class ScorerTests(unittest.TestCase):
    def setUp(self):
        self.targets = pd.DataFrame({"date": ["2020-01-01"] * 4 + ["2021-01-01"] * 4,
                                     "numerai_ticker": list("ABCD") * 2,
                                     "target": [0., .25, .75, 1., .25, 0., 1., .75]})
        self.candidate = self.targets.drop(columns="target").assign(prediction=[.1, .3, .8, .9, .3, .2, .7, .9])
        self.baseline = self.targets.drop(columns="target").assign(prediction=[.3, .1, .9, .8, .2, .4, .9, .6])

    def test_matches_official_function_and_aligns_by_key(self):
        result = score(self.targets, self.candidate.sample(frac=1, random_state=1), self.baseline, "v1")
        expected = numerai_corr(self.candidate.loc[:3, ["prediction"]], self.targets.loc[:3, "target"])
        self.assertAlmostEqual(result["daily"][0]["candidate"], expected["prediction"])
        self.assertEqual(len(result["daily"]), 2)
        self.assertEqual(result["daily"][0]["count"], 4)
        self.assertEqual(set(result["yearly_mean_difference"]), {"2020", "2021"})

    def test_rejects_bad_coverage_and_duplicate_keys(self):
        for candidate in (self.candidate.iloc[:-1], pd.concat([self.candidate, self.candidate.iloc[:1]]),
                          self.candidate.assign(numerai_ticker=["Z"] + list("BCDABCD"))):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                score(self.targets, candidate, self.baseline, "v1")

    def test_rejects_invalid_values_and_dates(self):
        for value in (np.nan, np.inf):
            candidate = self.candidate.copy()
            candidate.loc[0, "prediction"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                score(self.targets, candidate, self.baseline, "v1")
        targets = self.targets.copy()
        targets.loc[0, "date"] = "not-a-date"
        with self.assertRaises(ValueError):
            score(targets, self.candidate, self.baseline, "v1")
        with self.assertRaises(ValueError):
            score(self.targets.assign(date=123), self.candidate, self.baseline, "v1")
        with self.assertRaises(ValueError):
            score(self.targets, self.candidate.assign(prediction=1.), self.baseline, "v1")


if __name__ == "__main__":
    unittest.main()
