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
