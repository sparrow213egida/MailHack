import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from analytics import usage_regression as module
from analytics.usage_regression import LAG_FEATURE, build_features, expected_usage

POWER, HEAT = "Кол-во электроэнергии", "Кол-во тепла"


def make_network(offices=40, months=24, column=POWER, heating=False):
    rng = np.random.default_rng(1)
    rows = []
    for number in range(offices):
        region = "Москва" if number % 2 else "Казань"
        area = 60.0 + 5 * (number % 20)
        level = area * 10 * np.exp(rng.normal(0, 0.1))
        for month in pd.date_range("2024-01-01", periods=months, freq="MS"):
            usage = level * (1 + 0.4 * np.cos(2 * np.pi * month.month / 12)) * np.exp(rng.normal(0, 0.05))
            if heating and 5 <= month.month <= (9 if region == "Москва" else 10):
                usage = 0.0
            rows.append({
                "id": f"OFF-{number:04d}", "Месяц": month, "Регион": region, "Площадь участка": area,
                "Кол-во посетителей": area * 20 * np.exp(rng.normal(0, 0.1)),
                "Городское или сельское": "город" if number % 3 else "село",
                "Открытые и закрытые": "открытое" if number % 4 else "закрытое", column: usage,
            })
    return pd.DataFrame(rows)


def recorded_fits(network, column=POWER):
    """Вызовы fit_predict: признаки и строки обучения."""
    calls = []

    def record(features, log_usage, offices, train):
        calls.append((features.columns, train))
        return original(features, log_usage, offices, train)

    original = module.fit_predict
    with patch.object(module, "fit_predict", side_effect=record):
        norm = expected_usage(network, column)
    return norm, calls


class UsageRegressionTests(unittest.TestCase):
    def test_features_use_one_hot_months_and_no_past_usage(self):
        features = build_features(make_network())
        months = [f"Месяц_{month}" for month in range(1, 13)]
        self.assertTrue(set(months).issubset(features.columns))
        self.assertTrue(features[months].sum(axis=1).eq(1).all())
        self.assertFalse([name for name in features if "sin" in name or "cos" in name or "лаг" in name.lower()])
        self.assertEqual(set(features) - set(months), {
            "ln площадь", "ln посетители", "Отклонение посещаемости", "Регион_Казань", "Регион_Москва",
            "Городское или сельское_город", "Городское или сельское_село",
            "Открытые и закрытые_закрытое", "Открытые и закрытые_открытое",
        })
        self.assertTrue(np.isfinite(features.to_numpy()).all())

    def test_first_model_learns_on_all_months_and_second_on_rows_with_lag(self):
        network = make_network()
        _, calls = recorded_fits(network)
        first = [train for columns, train in calls if LAG_FEATURE not in columns]
        second = [train for columns, train in calls if LAG_FEATURE in columns]
        self.assertEqual((len(first), len(second)), (10, 10))
        for train in first:
            self.assertEqual(network.loc[train, "Месяц"].nunique(), 24)
        for train in second:
            self.assertEqual(network.loc[train, "Месяц"].min(), pd.Timestamp("2025-01-01"))

    def test_model_choice_depends_on_each_office_history(self):
        network = make_network()
        young = network["id"].eq("OFF-0007")
        network = network[~young | (network["Месяц"] >= "2025-03-01")].reset_index(drop=True)
        norm = expected_usage(network, POWER)
        with patch.object(module, "LAG_MONTHS", 1000):
            without_lag = expected_usage(network, POWER)
        short = network["Месяц"].lt("2025-01-01") | network["id"].eq("OFF-0007")
        np.testing.assert_allclose(norm[short], without_lag[short])
        self.assertTrue((norm[~short] != without_lag[~short]).all())

    def test_missing_or_zero_lag_falls_back_to_the_first_model(self):
        network = make_network()
        rows = network["id"].eq("OFF-0007") & network["Месяц"].isin(pd.to_datetime(["2024-03-01", "2024-04-01"]))
        network.loc[rows, POWER] = [np.nan, 0.0]
        norm = expected_usage(network, POWER)
        target = network["id"].eq("OFF-0007") & network["Месяц"].isin(pd.to_datetime(["2025-03-01", "2025-04-01"]))
        self.assertTrue(norm[target].gt(0).all())

    def test_norm_is_close_to_usage_and_lag_improves_it(self):
        network = make_network()
        error = (np.log(network[POWER]) - np.log(expected_usage(network, POWER))).abs()
        first, second = error[network["Месяц"] < "2025-01-01"], error[network["Месяц"] >= "2025-01-01"]
        self.assertLess(first.mean(), 0.15)
        self.assertLess(second.mean(), first.mean())

    def test_office_is_not_used_to_train_its_own_norm(self):
        network = make_network()
        norm = expected_usage(network, POWER)
        mine = network["id"].eq("OFF-0005")
        changed = network.copy()
        changed.loc[mine, POWER] *= 5
        first_year = mine & network["Месяц"].lt("2025-01-01")
        np.testing.assert_allclose(expected_usage(changed, POWER)[first_year], norm[first_year])
        current = mine & network["Месяц"].eq("2025-12-01")
        changed = network.copy()
        changed.loc[current, POWER] *= 5
        np.testing.assert_allclose(expected_usage(changed, POWER)[current], norm[current])

    def test_constant_overuse_is_visible_from_the_first_month(self):
        network = make_network()
        mine = network["id"].eq("OFF-0005")
        network.loc[mine, POWER] *= 3
        ratio = network[POWER] / expected_usage(network, POWER)
        self.assertTrue(ratio[mine & network["Месяц"].lt("2025-01-01")].gt(2).all())

    def test_lag_cap_limits_a_past_spike(self):
        network = make_network()
        past = network["id"].eq("OFF-0005") & network["Месяц"].eq("2024-03-01")
        now = network["id"].eq("OFF-0005") & network["Месяц"].eq("2025-03-01")
        network.loc[past, POWER] *= 6
        capped = expected_usage(network, POWER)[now].item()
        with patch.object(module, "LAG_CAP", 1e9):
            unlimited = expected_usage(network, POWER)[now].item()
        self.assertLess(capped, unlimited)
        self.assertLess(capped, 2 * network.loc[now, POWER].item())

    def test_regional_heating_season_and_offices_without_the_resource(self):
        network = make_network(column=HEAT, heating=True)
        network.loc[network["id"].eq("OFF-0001"), HEAT] = 0.0
        norm = expected_usage(network, HEAT)
        october = network["Месяц"].dt.month.eq(10)
        unused = network["id"].eq("OFF-0001")
        moscow = network["Регион"].eq("Москва") & ~unused
        self.assertTrue((network[HEAT] / norm)[october & moscow].between(0.5, 2).all())
        self.assertTrue(norm[october & network["Регион"].eq("Казань")].eq(0).all())
        self.assertTrue(norm[unused].eq(0).all())

    def test_missing_attributes_and_row_order(self):
        network = make_network()
        network.loc[network["id"].eq("OFF-0003"), ["Площадь участка", "Кол-во посетителей"]] = np.nan
        norm = expected_usage(network, POWER)
        self.assertTrue(norm.gt(0).all())
        shuffled = network.sample(frac=1, random_state=0)
        np.testing.assert_allclose(expected_usage(shuffled, POWER).reindex(network.index), norm)
        network[["Площадь участка", "Кол-во посетителей"]] = np.nan
        self.assertTrue(np.isfinite(expected_usage(network, POWER)).all())

    def test_result_is_reproducible_and_split_depends_only_on_the_seed(self):
        network = make_network()
        np.random.seed(1)
        norm = expected_usage(network, POWER)
        np.random.seed(2)
        np.testing.assert_array_equal(expected_usage(network, POWER), norm)

        def held_out(data):
            _, calls = recorded_fits(data)
            everyone = set(data["id"])
            return [everyone - set(data.loc[train, "id"])
                    for columns, train in calls if LAG_FEATURE not in columns]

        groups = held_out(network)
        gaps = network.drop(network.index[network["id"].isin(["OFF-0002", "OFF-0009"])][::2])
        self.assertEqual(held_out(gaps), groups)
        with patch.object(module, "RANDOM_STATE", 7):
            self.assertNotEqual(held_out(network), groups)

    def test_little_data_gives_no_norm(self):
        for network in (make_network(offices=1), make_network(offices=8), make_network(offices=40, months=0),
                        make_network(offices=12, months=1)):
            norm = expected_usage(network.reindex(columns=make_network(1, 1).columns), POWER)
            self.assertEqual(len(norm), len(network))
            self.assertTrue(norm.isna().all())

    def test_unseen_region_gets_a_reasonable_norm(self):
        network = make_network()
        network.loc[network["id"].eq("OFF-0004"), "Регион"] = "Новый"
        mine = network["id"].eq("OFF-0004")
        ratio = (network[POWER] / expected_usage(network, POWER))[mine]
        self.assertTrue(ratio.between(0.3, 3).all())


if __name__ == "__main__":
    unittest.main()
