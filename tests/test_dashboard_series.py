import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from analytics.dashboard_series import calendar_lags, monthly_value_series


class DashboardSeriesTests(unittest.TestCase):
    def test_calendar_lags_do_not_jump_over_missing_months(self):
        data = pd.DataFrame({
            "id": ["A", "A", "B", "B"],
            "Месяц": pd.to_datetime(["2024-01-01", "2024-03-01", "2024-02-01", "2024-03-01"]),
            "gas": [15, 30, 20, 25],
        })
        lags = calendar_lags(data, {"gas": {"lag1": 1, "lag2": 2}})
        self.assertTrue(pd.isna(lags.loc[1, "lag1"]))
        self.assertEqual(lags.loc[1, "lag2"], 15)
        self.assertEqual(lags.loc[3, "lag1"], 20)

    def test_chart_excludes_months_with_no_value_and_keeps_internal_gaps(self):
        data = pd.DataFrame({
            "Месяц": pd.to_datetime(["2003-12-01", "2024-01-01", "2024-03-01", "2026-11-01"]),
            "cost": [None, 100, 300, None],
        })
        points = monthly_value_series(data, "cost")
        self.assertEqual(points["Месяц"].dt.strftime("%Y-%m-%d").tolist(),
                         ["2024-01-01", "2024-02-01", "2024-03-01"])
        self.assertEqual(points["cost"].dropna().sum(), 400)
