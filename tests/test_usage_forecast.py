import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from analytics.usage_forecast import complete_months, forecast_resource, monthly_totals

POWER, HEAT, COST = "Кол-во электроэнергии", "Кол-во тепла", "cost"


def predict(panel, column, horizon, offices=None):
    return forecast_resource(panel, column, COST, horizon, sorted(set(panel["id"] if offices is None else offices)))


def make_panel(offices=12, months=24, column=POWER, heating=False):
    rng = np.random.default_rng(1)
    rows = []
    for number in range(offices):
        for month in pd.date_range("2024-01-01", periods=months, freq="MS"):
            season = 1 + 0.3 * np.cos(2 * np.pi * month.month / 12)
            usage = (number + 1) * 100 * season * np.exp(rng.normal(0, 0.05))
            if heating and 5 <= month.month <= 9:
                usage = 0.0
            rows.append({
                "id": f"OFF-{number:04d}", "Месяц": month, "Регион": "Москва" if number % 2 else "Казань",
                "Площадь участка": 100.0 + number, "Городское или сельское": "город",
                "Открытые и закрытые": "открытое", column: usage, COST: usage * 8.0,
            })
    return pd.DataFrame(rows)


class UsageForecastTests(unittest.TestCase):
    def test_horizon_accuracy_and_cost(self):
        panel = make_panel(months=36)
        train, test = panel[panel["Месяц"] < "2026-01-01"], panel[panel["Месяц"] >= "2026-01-01"]
        for horizon in (1, 6, 12):
            result = predict(train, POWER, horizon)
            self.assertEqual(len(result), 12 * horizon)
            self.assertEqual(result["Месяц"].min(), pd.Timestamp("2026-01-01"))
        merged = result.merge(test, on=["id", "Месяц"])
        wape = (merged["forecast"] - merged[POWER]).abs().sum() / merged[POWER].sum()
        self.assertLess(wape, 0.08)
        self.assertTrue(np.allclose(result["cost_rub"], result["forecast"] * 8))
        totals = monthly_totals(result)
        self.assertAlmostEqual(totals["forecast"].sum(), result["forecast"].sum())
        self.assertTrue((totals["lo80"] < totals["forecast"]).all())

    def test_only_requested_offices_are_returned(self):
        panel = make_panel()
        everyone = predict(panel, POWER, 6)
        one = predict(panel, POWER, 6, ["OFF-0004"])
        self.assertEqual(set(one["id"]), {"OFF-0004"})
        expected = everyone.loc[everyone["id"].eq("OFF-0004"), "forecast"]
        self.assertTrue(np.allclose(one["forecast"], expected))
        self.assertTrue(predict(panel, POWER, 6, ["UNKNOWN"]).empty)

    def test_other_office_tariffs_do_not_affect_cost(self):
        panel = make_panel()
        mine = panel["id"].eq("OFF-0001")
        panel.loc[~mine, COST] *= 5
        self.assertTrue(np.allclose(predict(panel, POWER, 3, ["OFF-0001"])["tariff"], 8))
        panel.loc[mine, COST] = np.nan
        result = predict(panel, POWER, 3, ["OFF-0001"])
        self.assertTrue(result["tariff"].isna().all())
        self.assertTrue(monthly_totals(result)["cost_rub"].isna().all())

    def test_level_comes_from_the_office_itself(self):
        panel = make_panel()
        before = predict(panel, POWER, 3, ["OFF-0001"])
        panel.loc[panel["id"].ne("OFF-0001"), [POWER, COST]] *= 10
        after = predict(panel, POWER, 3, ["OFF-0001"])
        self.assertTrue(np.allclose(before["forecast"], after["forecast"]))

    def test_network_removes_a_spike_from_one_office(self):
        panel = make_panel()
        clean = predict(panel, POWER, 12, ["OFF-0005"])
        spike = panel["id"].eq("OFF-0005") & panel["Месяц"].eq("2025-02-01")
        panel.loc[spike, [POWER, COST]] *= 4
        spiked = predict(panel, POWER, 12, ["OFF-0005"])
        self.assertTrue((spiked["forecast"] / clean["forecast"] - 1).abs().lt(0.05).all())

    def test_office_needs_three_clean_months(self):
        panel = make_panel()
        for months, expected in ((2, 0), (3, 12)):
            start = pd.Timestamp("2026-01-01") - pd.DateOffset(months=months)
            short = panel[panel["id"].ne("OFF-0005") | (panel["Месяц"] >= start)].copy()
            self.assertEqual(len(predict(short, POWER, 12, ["OFF-0005"])), expected)
        spike = short["id"].eq("OFF-0005") & short["Месяц"].eq("2025-11-01")
        short.loc[spike, [POWER, COST]] *= 4
        self.assertTrue(predict(short, POWER, 12, ["OFF-0005"]).empty)

    def test_heating_is_zero_only_off_season_and_for_non_users(self):
        panel = make_panel(column=HEAT, heating=True)
        panel.loc[panel["id"].eq("OFF-0000"), [HEAT, COST]] = 0.0
        result = predict(panel, HEAT, 12)
        off_season = result["Месяц"].dt.month.between(5, 9)
        non_user = result["id"].eq("OFF-0000")
        self.assertEqual(result["id"].nunique(), 12)
        self.assertTrue((result.loc[off_season | non_user, "forecast"] == 0).all())
        self.assertTrue((result.loc[~off_season & ~non_user, "forecast"] > 0).all())

    def test_office_that_stopped_using_resource_gets_zero(self):
        panel = make_panel()
        stopped = panel["id"].eq("OFF-0002") & (panel["Месяц"] >= "2025-01-01")
        panel.loc[stopped, [POWER, COST]] = 0.0
        result = predict(panel, POWER, 3, ["OFF-0002"])
        self.assertEqual(result["forecast"].tolist(), [0, 0, 0])

    def test_nobody_uses_resource(self):
        panel = make_panel(offices=2)
        panel[[POWER, COST]] = 0.0
        result = predict(panel, POWER, 3)
        self.assertEqual(len(result), 6)
        self.assertEqual(result["forecast"].sum(), 0)
        self.assertEqual(result["cost_rub"].sum(), 0)

    def test_network_of_one_office_keeps_a_meaningful_interval(self):
        for months in (12, 24):
            result = predict(make_panel(offices=1, months=months), POWER, 12)
            self.assertEqual(len(result), 12)
            self.assertTrue((result["hi80"] / result["lo80"] > 1.2).all())

    def test_incomplete_cards(self):
        panel = make_panel()
        panel.loc[panel["id"].eq("OFF-0003"), "Площадь участка"] = np.nan
        result = predict(panel, POWER, 2)
        self.assertEqual(result["id"].nunique(), 12)
        self.assertTrue(result["forecast"].gt(0).all())
        panel["Площадь участка"] = np.nan
        self.assertEqual(len(predict(panel, POWER, 2)), 24)

    def test_missing_history_is_not_reported_as_zero(self):
        self.assertTrue(predict(make_panel(months=11), POWER, 3).empty)
        panel = make_panel()
        panel.loc[panel["Месяц"].dt.month.eq(3), [POWER, COST]] = np.nan
        self.assertEqual(len(predict(panel, POWER, 2)), 24)
        self.assertTrue(predict(panel, POWER, 3).empty)

    def test_stale_office_is_skipped(self):
        panel = make_panel()
        stale = panel["id"].eq("OFF-0002") & (panel["Месяц"] >= "2025-01-01")
        result = predict(panel[~stale], POWER, 1)
        self.assertEqual(set(panel["id"]) - set(result["id"]), {"OFF-0002"})

    def test_users_and_non_users_share_the_same_period(self):
        panel = make_panel(offices=3)
        panel.loc[panel["id"].eq("OFF-0000"), [POWER, COST]] = 0.0
        late = panel["id"].ne("OFF-0000") & (panel["Месяц"] >= "2025-11-01")
        result = predict(panel[~late], POWER, 4)
        self.assertEqual(result.groupby("id")["Месяц"].min().unique().tolist(), [pd.Timestamp("2026-01-01")])
        self.assertEqual(len(result), 12)

    def test_current_and_future_months_are_excluded(self):
        panel = make_panel(offices=1)
        history = complete_months(panel, "2025-11-30 15:00")
        self.assertEqual(history["Месяц"].max(), pd.Timestamp("2025-10-01"))


if __name__ == "__main__":
    unittest.main()
