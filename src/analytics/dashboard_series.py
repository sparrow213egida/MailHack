import numpy as np
import pandas as pd


def calendar_lags(monthly_data, columns_and_lags):
    month_numbers = monthly_data["Месяц"].dt.year * 12 + monthly_data["Месяц"].dt.month
    office_ids = monthly_data["id"]
    index = pd.MultiIndex.from_arrays([office_ids, month_numbers])
    values = monthly_data[list(columns_and_lags)].set_axis(index)
    features = pd.DataFrame(index=monthly_data.index)
    for column, lags in columns_and_lags.items():
        for label, lag in lags.items():
            prior = pd.MultiIndex.from_arrays([office_ids, month_numbers - lag])
            features[label] = values[column].reindex(prior).to_numpy()
    return features


def monthly_value_series(monthly, column):
    points = monthly.loc[monthly[column].notna(), ["Месяц", column]].sort_values("Месяц")
    if points.empty:
        return points
    # Add one break per internal gap. Plotly doesn't need every missing month.
    next_month = points["Месяц"] + pd.offsets.MonthBegin(1)
    gap = next_month < points["Месяц"].shift(-1)
    if not gap.any():
        return points
    breaks = pd.DataFrame({"Месяц": next_month[gap], column: float("nan")})
    return pd.concat([points, breaks], ignore_index=True).sort_values("Месяц")


def add_anomaly_flags(dataframe, resources, threshold):
    result = dataframe.copy()

    for name, config in resources.items():
        usage_column = config["usage"]
        cost_column = f"Суммарная стоимость {name}"
        prediction_column = f"{name} - прогноз"

        actual = pd.to_numeric(result[usage_column], errors="coerce")
        predicted = pd.to_numeric(result[prediction_column], errors="coerce")

        ratio = actual / predicted.replace(0, np.nan)

        valid = (
            actual.notna()
            & predicted.notna()
            & actual.ge(0)
            & predicted.ge(0)
        )

        anomaly = valid & predicted.gt(0) & actual.gt(predicted) & ratio.gt(threshold)

        tariff = (
            pd.to_numeric(result[cost_column], errors="coerce")
            / actual.replace(0, np.nan)
        )
        tariff = tariff.replace([np.inf, -np.inf], np.nan).clip(lower=0)

        excess_usage = (actual - predicted).clip(lower=0)
        potential_saving = (excess_usage * tariff).where(anomaly, 0).where(valid)

        result[f"{name} - коэффициент отклонения"] = ratio.where(valid)
        result[f"{name} - аномалия"] = anomaly.fillna(False)
        result[f"{name} - потенциальная экономия, ₽"] = potential_saving

    return result
