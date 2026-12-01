"""Норма расхода для поиска аномалий: две линейные регрессии логарифма расхода.

Модель 1 не использует прошлый расход. Модель 2 добавляет расход 12 месяцев назад.
Обе обучаются на всей выборке, кроме отделений, для которых считается норма.
"""
import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression
from sklearn.model_selection import KFold

from analytics.dashboard_series import calendar_lags

LAG_MONTHS = 12
LAG_CAP = 1.5  # лаг не больше 1,5 нормы модели 1: похожие отделения обычно отличаются на 35–50%
FOLDS = 10
RANDOM_STATE = 42  # фиксирует разбиение отделений на группы
MIN_TRAIN_OFFICES = 10
MIN_ROWS_PER_FEATURE = 2

AREA, VISITORS, REGION = "Площадь участка", "Кол-во посетителей", "Регион"
OFFICE_TYPES = ["Городское или сельское", "Открытые и закрытые"]
LAG_FEATURE = "ln лаг 12"


def expected_usage(network, usage_column):
    """Норма для каждой строки network. NaN, если данных для обучения мало.

    Модель 2 применяется, если известен положительный расход отделения 12 месяцев назад.
    Иначе, в том числе при истории меньше 12 месяцев, применяется модель 1.
    """
    expected = pd.Series(np.nan, index=network.index)
    data = network.loc[network[usage_column].ge(0)].sort_values(["id", "Месяц"])
    if data.empty:
        return expected

    active = uses_resource(data, usage_column) & in_season(data, usage_column)
    expected[data.index[~active]] = 0.0
    rows = data.loc[active]
    offices = np.array(sorted(rows["id"].unique()))
    if len(offices) < 2:
        return expected

    log_usage = np.log(rows[usage_column].where(rows[usage_column] > 0))
    lag = calendar_lags(data, {usage_column: {"lag": LAG_MONTHS}}).loc[rows.index, "lag"]
    features = build_features(rows)
    folds = KFold(n_splits=min(FOLDS, len(offices)), shuffle=True, random_state=RANDOM_STATE)
    for _, held_out in folds.split(offices):
        is_test = rows["id"].isin(offices[held_out])
        train, test = rows.index[~is_test], rows.index[is_test]
        first = fit_predict(features, log_usage, rows["id"], train)
        if first is None:
            continue
        expected[test] = np.exp(first[test])

        # Ограничение не даёт прошлогоднему всплеску или перерасходу целиком стать нормой.
        log_lag = np.minimum(np.log(lag.where(lag > 0)), first + np.log(LAG_CAP))
        known = log_lag.dropna().index
        second = fit_predict(
            features.loc[known].assign(**{LAG_FEATURE: log_lag[known]}),
            log_usage, rows["id"], train.intersection(known),
        )
        if second is not None:
            test = test.intersection(known)
            expected[test] = np.exp(second[test])
    return expected


def fit_predict(features, log_usage, offices, train):
    """Обучает регрессию на train и возвращает прогноз для всех строк features."""
    train = train[log_usage[train].notna()]
    varying = features.loc[train].nunique() > 1
    columns = varying.index[varying]
    if (offices[train].nunique() < MIN_TRAIN_OFFICES
            or len(train) < MIN_ROWS_PER_FEATURE * (len(columns) + 1)):
        return None
    model = LinearRegression().fit(features.loc[train, columns], log_usage[train])
    return pd.Series(model.predict(features[columns]), index=features.index)


def build_features(rows):
    """Признаки модели 1. Прошлого расхода среди них нет."""
    area = np.log(rows[AREA].where(rows[AREA] > 0).astype(float))
    visitors = np.log1p(rows[VISITORS].where(rows[VISITORS] >= 0).astype(float))
    usual_visitors = visitors.groupby(rows["id"]).transform("mean")

    numeric = pd.DataFrame({
        "ln площадь": area.fillna(area.median()),
        "ln посетители": visitors.fillna(usual_visitors).fillna(visitors.median()),
        "Отклонение посещаемости": visitors - usual_visitors,
    }).fillna(0.0)
    categorical = pd.get_dummies(
        pd.DataFrame({
            "Месяц": rows["Месяц"].dt.month.astype(str),
            REGION: rows[REGION].astype(str),
            **{column: rows[column].astype(str) for column in OFFICE_TYPES},
        }),
        dtype=float,
    )
    return pd.concat([numeric, categorical], axis=1)


def uses_resource(data, usage_column):
    return data[usage_column].groupby(data["id"]).transform("max") > 0


def in_season(data, usage_column):
    """Месяц входит в сезон региона, если ресурс есть больше чем в половине замеров его потребителей."""
    users = data.loc[uses_resource(data, usage_column)]
    share = (users[usage_column] > 0).groupby([users[REGION], users["Месяц"].dt.month]).mean()
    keys = pd.MultiIndex.from_arrays([data[REGION], data["Месяц"].dt.month])
    return pd.Series(share.reindex(keys).to_numpy() > 0.5, index=data.index)
