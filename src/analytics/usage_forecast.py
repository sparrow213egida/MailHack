"""Связывает помесячную таблицу дашборда с моделью прогноза."""
import pandas as pd

from analytics.ts_model import (
    AREA, DATE, ID, KIND, REGION, RESOURCES, SETTLEMENT, ResourceModel, aggregate, forecast_tariffs,
)

YEAR = 12
MIN_LEVEL_MONTHS = 3  # месяцы с расходом без аномалий, по ним считается уровень отделения
MODEL_RESOURCES = {usage: key for key, (usage, tariff, _) in RESOURCES.items() if tariff}


def complete_months(panel, today):
    """Убирает текущий неполный месяц и будущие даты."""
    return panel.loc[panel["Месяц"] < pd.Timestamp(today).replace(day=1).normalize()]


def forecast_resource(network, usage_column, cost_column, horizon, office_ids):
    """Прогноз только для office_ids. Пустая таблица, если данных недостаточно.

    По всем строкам network считаются сезонность, тренд, шум и порог аномалий.
    Уровень расхода и тариф берутся из истории самого отделения.
    """
    resource = MODEL_RESOURCES[usage_column]
    tariff_column = RESOURCES[resource][1]
    history = network.loc[network[usage_column].ge(0)].sort_values([ID, "Месяц"])
    if history["Месяц"].nunique() < YEAR:
        return pd.DataFrame()
    history[DATE] = history["Месяц"].dt.to_period("M")
    last = history[DATE].max()

    latest = history.groupby(ID).tail(YEAR).groupby(ID).agg(
        months=(DATE, "nunique"), last=(DATE, "max"), peak=(usage_column, "max"),
    )
    fresh = latest["last"] > last - YEAR
    requested = latest.index.isin(office_ids)
    users = latest.index[latest["peak"] > 0]
    # Нули за последние 12 месяцев означают, что ресурс не используется.
    non_users = latest.index[requested & fresh & latest["peak"].eq(0) & latest["months"].eq(YEAR)]

    parts = []
    if (requested & fresh & latest["peak"].gt(0)).any():
        columns = [ID, DATE, REGION, AREA, SETTLEMENT, KIND, usage_column]
        training = history.loc[history[ID].isin(users), columns]
        model = ResourceModel(resource).fit(training)
        enough = model.level_n.index[model.level_n >= MIN_LEVEL_MONTHS]
        # predict считает от последнего месяца training, а период у всех отделений должен совпадать.
        shift = (last - training[DATE].max()).n
        predicted = model.predict(horizon + shift)
        predicted = predicted.loc[
            predicted["horizon"].gt(shift)
            & predicted[ID].isin(latest.index[requested & fresh])
            & predicted[ID].isin(enough)
        ].copy()
        predicted["horizon"] -= shift
        known = predicted.groupby(ID)["forecast"].transform(lambda values: values.notna().all())
        parts.append(predicted.loc[known.astype(bool)])
    if len(non_users):
        zeros = pd.MultiIndex.from_product(
            [non_users, range(1, horizon + 1)], names=[ID, "horizon"],
        ).to_frame(index=False)
        zeros[DATE] = [last + step for step in zeros["horizon"]]
        zeros["resource"] = resource
        zeros[["forecast", "lo80", "hi80", "sigma_log", "sigma_common"]] = 0.0
        parts.append(zeros)
    parts = [part for part in parts if not part.empty]
    if not parts:
        return pd.DataFrame()

    result = pd.concat(parts, ignore_index=True)
    own = history.loc[history[ID].isin(result[ID])].copy()
    own[tariff_column] = own[cost_column] / own[usage_column].where(own[usage_column] > 0)
    # Тариф может отличаться внутри региона, поэтому чужие тарифы не используем.
    tariffs = forecast_tariffs(own, horizon, [resource], by=ID)
    result = result.merge(tariffs, on=[ID, DATE, "resource"], how="left")
    result["cost_rub"] = (result["forecast"] * result["tariff"]).where(result["forecast"] > 0, 0.0)
    result["Месяц"] = result[DATE].dt.to_timestamp()
    return result.sort_values([ID, "Месяц"]).reset_index(drop=True)


def monthly_totals(forecast):
    """Сумма по отделениям за каждый месяц с 80%-интервалом."""
    totals = aggregate(forecast, [])
    totals["Месяц"] = totals[DATE].dt.to_timestamp()
    cost = forecast.groupby("Месяц")["cost_rub"].sum(min_count=1)
    totals["cost_rub"] = totals["Месяц"].map(cost)
    return totals[["Месяц", "forecast", "lo80", "hi80", "cost_rub"]]
