import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from analytics.dashboard_series import add_anomaly_flags, calendar_lags, monthly_value_series


class DashboardSeriesTests(unittest.TestCase):
    def test_savings_zero_without_anomaly_and_unknown_when_not_calculable(self):
        data = pd.DataFrame({
            "usage": [0, 8, 30, 20, None, 5],
            "gas - прогноз": [0, 10, 10, 5, 5, None],
            "Суммарная стоимость gas": [0, None, 60, None, None, 10],
        })
        result = add_anomaly_flags(data, {"gas": {"usage": "usage"}}, threshold=2)
        savings = result["gas - потенциальная экономия, ₽"]
        self.assertEqual(savings.iloc[:3].tolist(), [0, 0, 40])
        self.assertTrue(savings.iloc[3:].isna().all())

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
