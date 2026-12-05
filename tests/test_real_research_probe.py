import unittest

import pandas as pd

from orchestrator.real_research_probe import TARGET, split_exposed


class RealResearchSplitTests(unittest.TestCase):
    def test_fixed_periods_exclude_gap_and_require_labels(self):
        frame = pd.DataFrame({"date": pd.to_datetime(["2003-06-30", "2003-07-01", "2003-12-31", "2004-01-01", "2004-03-31", "2004-04-01"]),
                              TARGET: [0.2, 0.3, 0.4, 0.5, 0.6, 0.7]})
        training, validation = split_exposed(frame)
        self.assertEqual(training["date"].dt.strftime("%Y-%m-%d").tolist(), ["2003-06-30"])
        self.assertEqual(validation["date"].dt.strftime("%Y-%m-%d").tolist(), ["2004-01-01", "2004-03-31"])
        frame.loc[3, TARGET] = None
        with self.assertRaisesRegex(ValueError, "labels are incomplete"):
            split_exposed(frame)


if __name__ == "__main__":
    unittest.main()
