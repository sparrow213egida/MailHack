import logging
import os
import sqlite3
from contextlib import closing

import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st
from sklearn.linear_model import LinearRegression
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from models import AccessLevel

from accounts.access import COOKIE, dashboard_scope, session_identity
from analytics.analytics_data import (
    MAX_ANALYTICS_YEAR, MIN_ANALYTICS_YEAR, active_meter_rows, meter_date_supported,
    office_catalog, real_data_rows, scoped_office_ids,
)
from analytics.dashboard_series import add_anomaly_flags, calendar_lags
from analytics.dashboard_views import (
    format_numeric_axis, render_navigation, show_dashboard_table, show_monthly_trend, show_office_values,
)
from analytics.forecast_section import show_forecast
from metering.meter_data import OFFICE_TOTAL_METER, RESOURCES
from catalog.office_filters import LABELS, OFFICE_FILTERS
from database import DEFAULT_DATABASE_PATH, DEFAULT_METRICS_CSV

st.set_page_config(
    page_title="Энергоэффективность ОПС",
    layout="wide",
)

def current_identity():
    token = st.context.cookies.get(COOKIE)
    if not token:
        return None
    try:
        uri = DEFAULT_DATABASE_PATH.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            return session_identity(connection, token)
    except sqlite3.Error:
        return None


identity = current_identity()
scope = dashboard_scope(identity)
if scope is None:
    st.warning("Для просмотра статистики требуется вход и назначенная роль.")
    st.stop()


@st.fragment(run_every="15s")
def check_access():
    if dashboard_scope(current_identity()) != scope:
        st.rerun()


check_access()
render_navigation(identity["csrf"], can_import=scope[0] in ("all", "region"))
st.title("Энергоэффективность отделений почтовой связи")
st.caption("Мониторинг ресурсов, временная проверка прогнозов и выявление перерасхода")

DATA_FILE = DEFAULT_METRICS_CSV
DATABASE_URL = os.getenv("DATABASE_URL")
MIN_TRAIN_MONTHS = 6
MODEL_TTL_SECONDS = 24 * 60 * 60
EPSILON = 1e-6
MAX_RANK_OFFICES = 50

RESOURCE_LABELS = {
    "электроэнергии": "Электроэнергия",
    "тепла": "Тепло",
    "холодной воды": "Холодная вода",
    "горячей воды": "Горячая вода",
    "газа": "Газ",
}

RESOURCE_UNITS = {name: unit for name, unit in RESOURCES.values()}

BASE_COLUMNS = ["id", "Дата замера"]
OPTIONAL_DEFAULTS = {
    "Регион": "Не указан",
    "Кол-во посетителей": np.nan,
    "Площадь участка": np.nan,
    "Городское или сельское": "Не указано",
    "Открытые и закрытые": "Не указано",
    "Адрес": "Не указан",
    "Тип отделения": "Не указано",
    "Этажей": np.nan,
}


def discover_resources(dataframe):
    found = {}
    for usage_column in dataframe.columns:
        prefix = "Кол-во "
        if not usage_column.startswith(prefix):
            continue
        raw_name = usage_column[len(prefix):].strip()
        if raw_name.casefold() == "посетителей":
            continue
        tariff_column = f"Стоимость {raw_name} в регионе"
        if tariff_column not in dataframe.columns:
            continue
        label = RESOURCE_LABELS.get(raw_name.casefold(), raw_name[:1].upper() + raw_name[1:])
        found[label] = {
            "usage": usage_column,
            "tariff": tariff_column,
            "unit": RESOURCE_UNITS.get(label, "ед."),
        }
    return found


def to_numeric(series):
    values = series.astype(str).str.replace("\u00a0", "", regex=False).str.replace(" ", "", regex=False).str.replace(",", ".", regex=False)
    values = values.mask(values.isin(("nan", "None", "")))
    return pd.to_numeric(values, errors="coerce")


def prepare_dataframe(raw_dataframe):
    missing = [column for column in BASE_COLUMNS if column not in raw_dataframe.columns]
    if missing:
        raise ValueError("Отсутствуют обязательные колонки: " + ", ".join(missing))

    dataframe = raw_dataframe.copy()
    resources = discover_resources(dataframe)
    if not resources:
        raise ValueError(
            "Не найдено ни одного ресурса. Для каждого ресурса нужны колонки "
            "«Кол-во ...» и «Стоимость ... в регионе»."
        )

    for column, default_value in OPTIONAL_DEFAULTS.items():
        if column not in dataframe.columns:
            dataframe[column] = default_value

    date_values = dataframe["Дата замера"].astype("string").str.strip()
    iso = date_values.str.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(?:$|[T ])", na=False)
    parsed_dates = pd.to_datetime(
        date_values.where(iso).str.slice(0, 10), format="%Y-%m-%d", errors="coerce",
    ).combine_first(pd.to_datetime(date_values.where(~iso), format="mixed", dayfirst=True, errors="coerce", utc=True)
                    .dt.tz_localize(None))
    valid_dates = parsed_dates.dt.year.between(MIN_ANALYTICS_YEAR, MAX_ANALYTICS_YEAR)
    skipped_dates = int((~valid_dates).sum())
    dataframe["Дата замера"] = parsed_dates
    dataframe = dataframe.loc[valid_dates].copy()

    dataframe["id"] = dataframe["id"].astype(str).str.strip()
    dataframe = dataframe[dataframe["id"].ne("") & dataframe["id"].ne("nan")].copy()
    if dataframe.empty:
        return dataframe, {}, skipped_dates

    categorical_columns = [
        "Регион",
        "Городское или сельское",
        "Открытые и закрытые",
        "Адрес",
        "Тип отделения",
    ]
    numeric_columns = ["Площадь участка", "Кол-во посетителей", "Этажей"]
    for config in resources.values():
        numeric_columns.extend([config["usage"], config["tariff"]])

    for column in numeric_columns:
        dataframe[column] = to_numeric(dataframe[column])

    for column in categorical_columns:
        dataframe[column] = dataframe[column].astype("string").fillna("Не указано").str.strip()
        dataframe.loc[dataframe[column].eq(""), column] = "Не указано"

    dataframe["Месяц"] = dataframe["Дата замера"].dt.to_period("M").dt.to_timestamp()

    for name, config in resources.items():
        cost_column = f"Суммарная стоимость {name}"
        dataframe[cost_column] = dataframe[config["usage"]] * dataframe[config["tariff"]]

    grouped = dataframe.groupby(["id", "Месяц"], sort=True)
    summed_columns = ["Кол-во посетителей"]
    for name, config in resources.items():
        summed_columns.extend((config["usage"], f"Суммарная стоимость {name}"))
    metadata = grouped[categorical_columns + ["Этажей"]].first()
    metadata["Площадь участка"] = grouped["Площадь участка"].mean()
    panel = metadata.join(grouped[summed_columns].sum(min_count=1)).reset_index()

    for column in categorical_columns + ["Площадь участка", "Этажей"]:
        panel[column] = panel.groupby("id", sort=False)[column].transform(
            lambda values: values.ffill().bfill()
        )

    panel["Дата замера"] = panel["Месяц"]
    return panel, resources, skipped_dates


def load_data(source, data_scope, requested_office=None):
    uri = DEFAULT_DATABASE_PATH.as_uri() + "?mode=ro"
    readings = []
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        catalog = office_catalog(conn)
        allowed = scoped_office_ids(catalog, data_scope, requested_office)
        if source == "real":
            readings = active_meter_rows(conn, allowed)
            raw_dataframe = pd.DataFrame(real_data_rows(conn, allowed, readings))

    if source != "real":
        if DATABASE_URL:
            engine = create_engine(DATABASE_URL, pool_pre_ping=True)
            try:
                with engine.connect() as source_conn:
                    raw_dataframe = pd.read_sql("SELECT * FROM post_offices_metrics", source_conn)
            finally:
                engine.dispose()
        else:
            raw_dataframe = pd.read_csv(DATA_FILE, dtype={"id": str})

    skipped_readings = sum(not meter_date_supported(row) for row in readings)
    if raw_dataframe.empty:
        return raw_dataframe, {}, readings, skipped_readings
    office_ids = raw_dataframe["id"].astype("string").str.strip()
    raw_dataframe = raw_dataframe.loc[office_ids.isin(allowed)].copy()
    if raw_dataframe.empty:
        return raw_dataframe, {}, readings, skipped_readings
    raw_dataframe["id"] = office_ids.loc[raw_dataframe.index]
    raw_dataframe["Тип отделения"] = raw_dataframe["id"].map(
        {office: card["office_type"] for office, card in catalog.items()}
    )
    if source == "real":
        for column, field in (("Регион", "region"), ("Площадь участка", "area_m2"),
                              ("Адрес", "address"), ("Этажей", "floors")):
            card_values = raw_dataframe["id"].map({office: card[field] for office, card in catalog.items()})
            if column in raw_dataframe:
                raw_dataframe[column] = card_values.combine_first(raw_dataframe[column])
            else:
                raw_dataframe[column] = card_values
        for column, field in (("Городское или сельское", "territory"),
                              ("Открытые и закрытые", "status")):
            from_card = raw_dataframe["id"].map({office: card[f"card_{field}"] for office, card in catalog.items()})
            fallback = raw_dataframe["id"].map({office: card[field] for office, card in catalog.items()})
            source_values = raw_dataframe.get(column, pd.Series(index=raw_dataframe.index, dtype="string"))
            source_values = source_values.astype("string").str.strip().str.casefold()
            source_values = source_values.mask(source_values.isin(["", "не указано"]))
            raw_dataframe[column] = from_card.combine_first(source_values).combine_first(fallback)
    panel, resources, skipped_dates = prepare_dataframe(raw_dataframe)
    return panel, resources, readings, skipped_readings + skipped_dates



def build_feature_matrix(dataframe, usage_column, use_heating_season=False):
    ordered = dataframe.sort_values(["id", "Месяц"]).copy()
    features = calendar_lags(ordered, {
        usage_column: {f"Лаг {lag}": lag for lag in range(1, 7)},
        "Кол-во посетителей": {f"Посетители лаг {lag}": lag for lag in range(1, 4)},
    })
    features["Площадь участка"] = ordered["Площадь участка"]

    month_number = ordered["Месяц"].dt.month.astype(float)
    features["Месяц sin"] = np.sin(2 * np.pi * month_number / 12)
    features["Месяц cos"] = np.cos(2 * np.pi * month_number / 12)

    # Этот признак добавляется только для газа и тепла.
    if use_heating_season:
        features["Отопительный сезон"] = (
            ordered["Месяц"].dt.month.isin([11, 12, 1, 2, 3])
        ).astype(float)

    categorical = ordered[
        ["Регион", "Городское или сельское", "Открытые и закрытые"]
    ].fillna("Не указано").astype(str)
    encoded = pd.get_dummies(
        categorical,
        columns=categorical.columns.tolist(),
        dtype=float,
        drop_first=True,
    )
    features = pd.concat([features, encoded], axis=1)
    features = features.replace([np.inf, -np.inf], np.nan)
    return features.astype(float)



def fit_and_predict_month(features, target, train_indices, test_indices):
    x_train = features.loc[train_indices].copy()
    x_test = features.loc[test_indices].copy()
    y_train = target.loc[train_indices].astype(float)

    medians = x_train.median(axis=0, numeric_only=True)
    useful = medians.notna() & x_train.notna().any(axis=0)
    constant = x_train.nunique(dropna=True) <= 1
    keep = useful & ~constant
    if keep.any():
        x_train = x_train.loc[:, keep]
        x_test = x_test.loc[:, keep]
        medians = medians[keep]
    else:
        medians = pd.Series(dtype=float)

    x_train = x_train.fillna(medians).fillna(0)
    x_test = x_test.fillna(medians).fillna(0)

    model = LinearRegression()
    model.fit(x_train, y_train)
    predictions = model.predict(x_test)
    return np.maximum(predictions, 0)


def fit_and_predict_heating_resource(
    features,
    target,
    result,
    train_indices,
    test_indices,
    min_train_months,
):
    heating_months = [11, 12, 1, 2, 3]

    test_month = pd.Timestamp(result.loc[test_indices[0], "Месяц"])
    test_is_heating = test_month.month in heating_months

    train_month_numbers = result.loc[train_indices, "Месяц"].dt.month
    same_season_mask = train_month_numbers.isin(heating_months)

    if not test_is_heating:
        same_season_mask = ~same_season_mask

    seasonal_train_indices = np.asarray(train_indices)[
        same_season_mask.to_numpy()
    ]

    # Для сезонной модели нужно несколько месяцев истории
    # и достаточное количество наблюдений.
    seasonal_month_count = (
        result.loc[seasonal_train_indices, "Месяц"].nunique()
        if len(seasonal_train_indices)
        else 0
    )

    if seasonal_month_count >= min(3, min_train_months) and len(seasonal_train_indices) >= 10:
        selected_train_indices = seasonal_train_indices
    else:
        # Если истории режима мало — используем прежнюю общую модель.
        selected_train_indices = train_indices

    return fit_and_predict_month(
        features,
        target,
        selected_train_indices,
        test_indices,
    )


@st.cache_data(ttl=MODEL_TTL_SECONDS, max_entries=16, show_spinner="Проводим помесячную временную проверку моделей...")
def calculate_walk_forward_predictions(panel, resources, min_train_months):
    result = panel.sort_values(["id", "Месяц"]).reset_index(drop=True).copy()
    validation_rows = []

    for name, config in resources.items():
        usage_column = config["usage"]
        target = pd.to_numeric(result[usage_column], errors="coerce")
        observed = target.notna() & target.ge(0)
        groups = list(result.loc[observed].groupby("Месяц", sort=True).groups.values())
        predictions = np.full(len(result), np.nan, dtype=float)
        if len(groups) > min_train_months:
            use_heating_season = name in ("Тепло", "Газ")
            features = build_feature_matrix(
                result,
                usage_column,
                use_heating_season=use_heating_season,
            )
            ordered_indices = np.concatenate(groups)
            month_boundaries = np.cumsum([len(group) for group in groups])
            for month_index in range(min_train_months, len(groups)):
                train_end = month_boundaries[month_index - 1]
                if train_end < max(10, month_index):
                    continue
                test_indices = groups[month_index]
                try:
                    train_indices = ordered_indices[:train_end]

                    if use_heating_season:
                        predictions[test_indices] = fit_and_predict_heating_resource(
                            features,
                            target,
                            result,
                            train_indices,
                            test_indices,
                            min_train_months,
                        )
                    else:
                        predictions[test_indices] = fit_and_predict_month(
                            features,
                            target,
                            train_indices,
                            test_indices,
                        )
                except (ValueError, np.linalg.LinAlgError):
                    continue

        prediction_column = f"{name} - прогноз"
        result[prediction_column] = predictions

        valid = target.notna() & np.isfinite(predictions) & target.ge(0)
        if valid.any():
            actual_values = target.loc[valid].to_numpy(dtype=float)
            predicted_values = predictions[valid.to_numpy()]
            errors = actual_values - predicted_values
            denominator = np.abs(actual_values).sum()
            wape = (
                np.abs(errors).sum() / denominator * 100
                if denominator > EPSILON
                else np.nan
            )
            validation_rows.append({
                "Ресурс": name,
                "Проверено наблюдений": int(valid.sum()),
                "Первый проверенный месяц": result.loc[valid, "Месяц"].min().strftime("%m.%Y"),
                "Последний проверенный месяц": result.loc[valid, "Месяц"].max().strftime("%m.%Y"),
                "MAE": float(np.mean(np.abs(errors))),
                "RMSE": float(np.sqrt(np.mean(errors ** 2))),
                "WAPE, %": float(wape) if np.isfinite(wape) else np.nan,
            })
        else:
            validation_rows.append({
                "Ресурс": name,
                "Проверено наблюдений": 0,
                "Первый проверенный месяц": "—",
                "Последний проверенный месяц": "—",
                "MAE": np.nan,
                "RMSE": np.nan,
                "WAPE, %": np.nan,
            })

    validation = pd.DataFrame(validation_rows)
    return result, validation



def format_rubles(value):
    if pd.isna(value):
        return "—"
    return f"{value:,.0f} ₽".replace(",", " ")


def format_number(value):
    if pd.isna(value):
        return "—"
    return f"{value:,.2f}".replace(",", " ")

# ===== РЕКОМЕНДАЦИИ ПО ЭНЕРГОЭФФЕКТИВНОСТИ =====


def build_office_recommendations(office, resources, office_history=None):
    recommendations = []

    # Набор ресурсов с обнаруженными аномалиями
    anomalous = set()

    for name, config in resources.items():
        anomaly_column = f"{name} - аномалия"
        if anomaly_column in office.index and pd.notna(office[anomaly_column]):
            if bool(office[anomaly_column]):
                anomalous.add(name)

    # Названия ресурсов в нашем наборе данных
    electricity = "Электроэнергия"
    heat = "Тепло"
    cold = "Холодная вода"
    hot = "Горячая вода"
    gas = "Газ"

    winter = int(office["Месяц"].month) in (11, 12, 1, 2, 3)

    def add(condition, affected, text):
        if condition:
            recommendations.append((text, anomalous.intersection(affected)))

    # ===== Историческая оценка посещаемости =====

    visitors = pd.to_numeric(
        pd.Series([office.get("Кол-во посетителей", np.nan)]),
        errors="coerce",
    ).iloc[0]

    visitor_baseline = np.nan
    visitor_change = np.nan
    visitor_trend = None

    if (
        office_history is not None
        and not office_history.empty
        and "Месяц" in office_history.columns
        and "Кол-во посетителей" in office_history.columns
        and pd.notna(visitors)
    ):
        history = office_history.copy()

        history["Месяц"] = pd.to_datetime(
            history["Месяц"], errors="coerce"
        )
        history["Кол-во посетителей"] = pd.to_numeric(
            history["Кол-во посетителей"], errors="coerce"
        )

        current_month = pd.Timestamp(office["Месяц"])

        history = history[
            history["Месяц"].lt(current_month)
            & history["Кол-во посетителей"].notna()
        ].sort_values("Месяц")

        # Используем последние 12 месяцев до текущего
        historical_visitors = history.tail(12)["Кол-во посетителей"]

        # Для оценки требуется минимум 3 месяца истории
        if len(historical_visitors) >= 3:
            visitor_baseline = historical_visitors.median()

            if visitor_baseline > 0:
                visitor_change = (
                    (visitors - visitor_baseline) / visitor_baseline
                ) * 100

                if visitor_change >= 20:
                    visitor_trend = "high"
                elif visitor_change <= -20:
                    visitor_trend = "low"
                else:
                    visitor_trend = "normal"

            elif visitor_baseline == 0:
                if visitors > 0:
                    visitor_trend = "high"
                    visitor_change = np.inf
                else:
                    visitor_trend = "normal"
                    visitor_change = 0

    # ===== Сочетания ресурсов =====

    add(
        {hot, cold}.issubset(anomalous),
        {hot, cold},
        "ГВС + ХВС: Совместный рост обеих систем чаще всего указывает на протечку "
        "или неисправность смесителей и сантехники. Проверьте санузлы, технические "
        "помещения и подвалы на подтёки. Если утечек нет — проверьте корректность "
        "учёта и отсутствие перетока между системами."
    )

    add(
        {electricity, heat}.issubset(anomalous) and winter,
        {electricity, heat},
        "Электро + тепло (зима): Сочетание роста электричества и тепла зимой "
        "часто указывает на то, что помещение отапливается электрообогревателями "
        "из-за недотопа. Проверьте, не используются ли масляные радиаторы и "
        "тепловые пушки как замена штатному отоплению."
    )

    add(
        {electricity, heat}.issubset(anomalous) and not winter,
        {electricity, heat},
        "Электро + тепло (не зима): Летом одновременный рост может быть связан "
        "с кондиционированием: проверьте настройки температурных режимов и чистоту "
        "фильтров. Также исключите работу холодильного оборудования в усиленном "
        "режиме из-за жары."
    )

    add(
        electricity in anomalous and (cold in anomalous or hot in anomalous) and not winter,
        {electricity, cold, hot},
        "Электро + ХВС/ГВС (не зима): Рост электричества вместе с водой часто "
        "даёт бойлер или насосное оборудование — проверьте бойлер, циркуляционные "
        "насосы и их автоматику. Исключите протечку, из-за которой насос работает непрерывно."
    )

    add(
        {electricity, gas}.issubset(anomalous) and winter,
        {electricity, gas},
        "Электро + газ (зима): Вероятно, помещение догревают электричеством "
        "при слабом газовом отоплении — проверьте настройки котла и наличие "
        "обогревателей. Оцените, не растёт ли нагрузка в часы открытия/закрытия."
    )

    add(
        {electricity, gas}.issubset(anomalous) and not winter,
        {electricity, gas},
        "Электро + газ (не зима): Чаще связано с плитой или газовым "
        "водонагревателем плюс кондиционированием — проверьте, не используются "
        "ли приборы одновременно на пределе. Сверьте с графиком работы отделения."
    )

    add(
        {heat, hot}.issubset(anomalous) and winter,
        {heat, hot},
        "Тепло + ГВС (зима): Указывает на возможную общую проблему с горячей "
        "водой и отоплением — проверьте теплообменник, бойлер и балансировку системы."
    )

    add(
        {heat, cold}.issubset(anomalous) and winter,
        {heat, cold},
        "Тепло + ХВС (зима): Возможна подпитка системы отопления холодной водой "
        "из-за утечки теплоносителя — проверьте герметичность контура и работу "
        "подпиточного узла."
    )

    add(
        {heat, gas}.issubset(anomalous) and winter,
        {heat, gas},
        "Тепло + газ (зима): Проверьте настройку котла и состояние теплообменника. "
        "Оцените теплопотери через окна, двери и кровлю."
    )

    add(
        {heat, gas}.issubset(anomalous) and not winter,
        {heat, gas},
        "Тепло + газ (не зима): Нетипично — проверьте, не включено ли отопление "
        "в фоновом режиме и не используется ли газ не по назначению. Уточните, "
        "не было ли промывки/опрессовки системы."
    )

    add(
        {hot, gas}.issubset(anomalous) and winter,
        {hot, gas},
        "ГВС + газ (зима): Рост газа вместе с ГВС может указывать на "
        "неэффективную работу газового водонагревателя — проверьте горелку, "
        "накипь и настройки. Исключите одновременную работу котла на отопление "
        "и ГВС на пределе."
    )

    add(
        {cold, gas}.issubset(anomalous) and not winter,
        {cold, gas},
        "ХВС + газ (не зима): Проверьте, не связан ли рост с газовой плитой "
        "и одновременным разбором воды; осмотрите соединения. Если связь "
        "неочевидна — проверьте учёт по обоим ресурсам."
    )

    add(
        {hot, cold, electricity}.issubset(anomalous) and not winter,
        {hot, cold, electricity},
        "ХВС + ГВС + электро (не зима): Типично для непрерывной работы насосов "
        "и бойлера из-за протечки — проверьте сантехнику и автоматику насосов. "
        "Устраните утечку, затем перепроверьте показания."
    )

    add(
        {hot, cold, heat}.issubset(anomalous) and winter,
        {hot, cold, heat},
        "ГВС + ХВС + тепло (зима): Такая комбинация характерна для аварийной "
        "ситуации в системе водоснабжения и отопления. Проверьте герметичность "
        "соединений и работу циркуляционных насосов. При сохранении аномалии "
        "вызовите аварийную службу."
    )

    # ===== Рекомендации по отдельным ресурсам =====

    add(
        electricity in anomalous,
        {electricity},
        "Только электроэнергия: Проверьте работу освещения, кондиционирования, "
        "холодильного и компьютерного оборудования. Обратите внимание на возможные "
        "скрытые потребители — обогреватели, кулеры, зарядные станции. Если "
        "аномалия совпадает с высокой посещаемостью, проверьте нагрузку на вводной щит."
    )

    add(
        heat in anomalous and winter,
        {heat},
        "Только тепло (зима): Проверьте отопительное оборудование: возможна утечка "
        "теплоносителя или неэффективная работа системы. Оцените, не отапливаются "
        "ли незадействованные зоны при низкой посещаемости."
    )

    add(
        heat in anomalous and not winter,
        {heat},
        "Только тепло (не зима): Вне отопительного сезона рост тепла нетипичен — "
        "проверьте, не работает ли система отопления в фоновом режиме или не "
        "подключены ли дополнительные обогреватели. Уточните, не было ли аварийных "
        "сбросов или промывки системы."
    )

    add(
        gas in anomalous and winter,
        {gas},
        "Только газ (зима): Проверьте котёл и горелку на предмет загрязнения "
        "и настройки, а также исключите утечку газа. Оцените, не растёт ли расход "
        "из-за низкой температуры на улице относительно прошлого замера."
    )

    add(
        gas in anomalous and not winter,
        {gas},
        "Только газ (не зима): Вне отопительного сезона рост газа чаще связан "
        "с работой газовой плиты или водонагревателя — проверьте, не используется "
        "ли газовое оборудование не по назначению. Осмотрите соединения на герметичность "
        "и сверьте показания счётчика с расчётными."
    )

    add(
        cold in anomalous,
        {cold},
        "Только ХВС: Проверьте холодную воду на протечку — в первую очередь "
        "сантехнику в санузлах и подвальных помещениях. Сверьте показания счётчика "
        "с расходом по нормативам на количество посетителей."
    )

    add(
        hot in anomalous,
        {hot},
        "Только ГВС: Проверьте бойлер и теплообменник — возможны накипь, "
        "неисправность термостата или протечка. Уточните, не было ли роста "
        "разбора горячей воды в санузлах."
    )

    # ===== Аномалии сразу по нескольким ресурсам =====

    add(
        len(anomalous) >= 3,
        anomalous,
        "Одновременная аномалия по 3+ ресурсам: Расценивайте как возможную "
        "аварию или сбой узла учёта — проверьте ввод и вызовите специалиста. "
        "Не ограничивайтесь мерами по экономии."
    )

    add(
        len(anomalous) >= 2,
        anomalous,
        "Аномалия по нескольким ресурсам сразу: Расценивайте как возможную "
        "аварию или сбой узла учёта — проверьте ввод и вызовите специалиста. "
        "Не ограничивайтесь мерами по экономии."
    )

    # ===== Контекстные рекомендации =====

    area = pd.to_numeric(
        pd.Series([office.get("Площадь участка", np.nan)]),
        errors="coerce",
    ).iloc[0]

    territory = str(
        office.get("Городское или сельское", "")
    ).casefold()

    access_status = str(
        office.get("Открытые и закрытые", "")
    ).casefold()

    add(
        visitor_trend == "high" and len(anomalous) > 0,
        anomalous,
        "Рост любого ресурса при высокой посещаемости: Сверьте перерасход "
        "с фактическим числом посетителей за месяц — возможно, рост объясняется "
        "нагрузкой, а не аварией. Если перерасход выше пропорционального роста "
        "посещаемости, ищите утечку или неисправность оборудования."
    )

    add(
        visitor_trend == "low" and len(anomalous) > 0,
        anomalous,
        "Рост любого ресурса при низкой посещаемости: Нетипично — проверьте "
        "фоновое оборудование (освещение, отопление, холодильники) и возможные "
        "протечки. Уточните, не изменился ли режим работы отделения."
    )

    add(
        (cold in anomalous or hot in anomalous) and visitor_trend == "high",
        {cold, hot},
        "Рост воды (ХВС/ГВС) при высокой посещаемости: Проверьте санузлы "
        "на повышенный разбор и протечки при пиковой нагрузке. Оцените "
        "достаточность санитарного оборудования для такого трафика."
    )

    add(
        electricity in anomalous and visitor_trend == "high",
        {electricity},
        "Рост электро при высокой посещаемости: Проверьте нагрузку от освещения, "
        "кондиционирования и офисной техники в часы пик. Оцените, хватает ли "
        "мощности вводного щита под фактический трафик."
    )

    add(
        (heat in anomalous or gas in anomalous)
        and visitor_trend == "low"
        and pd.notna(area)
        and area > 0,
        {heat, gas},
        "Рост тепла/газа при низкой посещаемости и большой площади: Вероятны "
        "теплопотери или неотрегулированное отопление на пустующем помещении — "
        "проверьте, не отапливаются ли незадействованные зоны. Оцените "
        "целесообразность зонирования отопления по площади."
    )

    add(
        electricity in anomalous and pd.notna(area) and area > 0,
        {electricity},
        "Рост электро при большой площади: Проверьте равномерность освещения "
        "и отсутствие лишних светильников — возможен перерасход из-за "
        "неотрегулированных зон. Оцените целесообразность зонирования света и климатики."
    )

    add(
        (cold in anomalous or hot in anomalous)
        and pd.notna(area)
        and area > 0,
        {cold, hot},
        "Рост воды при большой площади: Проверьте протяжённые участки водопровода "
        "и подвальные помещения на скрытые протечки. Оцените, не теряется ли "
        "вода на длинных подводках."
    )

    add(
        (heat in anomalous or gas in anomalous)
        and pd.notna(area)
        and area > 0
        and visitor_trend == "low",
        {heat, gas},
        "Рост тепла/газа при большой площади и низкой посещаемости: Часто "
        "указывает на отопление неиспользуемых помещений — проверьте, не "
        "отапливаются ли залы и кабинеты без необходимости. Рассмотрите "
        "зонирование или снижение подачи в пустующие зоны."
    )

    add(
        "сель" in territory and (heat in anomalous or gas in anomalous),
        {heat, gas},
        "Сельское отделение, рост тепла/газа: Вероятны теплопотери и автономное "
        "отопление — проверьте состояние окон, дверей и изоляции. Оцените, "
        "не работает ли котёл на износ из-за низких температур."
    )

    add(
        "сель" in territory and (cold in anomalous or hot in anomalous),
        {cold, hot},
        "Сельское отделение, рост воды: Проверьте скважину/ввод и сантехнику "
        "на протечки — в сельских участках потери на подводке встречаются чаще. "
        "Сверьте расход с нормативами на посещаемость."
    )

    add(
        "город" in territory and electricity in anomalous,
        {electricity},
        "Городское отделение, рост только электро: Чаще связано с офисной "
        "техникой и кондиционированием — проверьте режим работы компьютеров, "
        "освещения и климатики."
    )

    add(
        "город" in territory and (cold in anomalous or hot in anomalous),
        {cold, hot},
        "Городское отделение, рост воды: Проверьте санузлы и подвальные "
        "коммуникации на протечки при высоком трафике. Оцените состояние "
        "смесителей и бачков."
    )

    # Сценарии для открытых отделений сохранены

    add(
        "откры" in access_status and len(anomalous) > 0,
        anomalous,
        "Открытое отделение (общий доступ), рост любого ресурса: При общем "
        "доступе выше риск несанкционированного разбора воды и скрытых подключений — "
        "проверьте санузлы и коммуникации в зонах общего доступа. Сверьте "
        "перерасход с числом посетителей."
    )

    add(
        "откры" in access_status
        and (cold in anomalous or hot in anomalous)
        and visitor_trend == "high",
        {cold, hot},
        "Открытое отделение, рост воды при высокой посещаемости: Проверьте санузлы "
        "на повышенный разбор и протечки при пиковой нагрузке. Оцените "
        "достаточность санитарного оборудования."
    )

    add(
        "откры" in access_status
        and {electricity, heat}.issubset(anomalous)
        and winter,
        {electricity, heat},
        "Открытое отделение, рост электро и тепла (зима): При общем доступе "
        "двери часто открыты, тепло теряется, а помещение догревают приборами — "
        "проверьте тамбур и доводчики. Оцените, не компенсируется ли недотоп "
        "электрообогревателями."
    )

    return recommendations



source_choices = {"synthetic": "Синтетические данные", "real": "Данные приложения"}
source = st.sidebar.radio(
    "Источник данных", list(source_choices),
    index=1 if st.query_params.get("source") == "real" else 0,
    format_func=source_choices.__getitem__,
)
st.sidebar.button("Обновить данные")
if source == "synthetic" and not DATABASE_URL and not DATA_FILE.exists():
    st.warning("Файл синтетических данных не найден. Выберите «Данные приложения» или добавьте исходный CSV.")
    st.stop()

requested_office = st.query_params.get("office")
try:
    dataframe, resources, readings, skipped_dates = load_data(source, scope, requested_office)
except (OSError, ValueError, sqlite3.Error, SQLAlchemyError):
    logging.exception("Dashboard could not load source %s", source)
    st.error("Не удалось загрузить показатели. Проверьте источник данных и обязательные колонки.")
    st.stop()

if skipped_dates:
    st.warning(
        f"Пропущено записей с неподдерживаемой или некорректной датой: {skipped_dates}. "
        f"Графики поддерживают годы с {MIN_ANALYTICS_YEAR} по {MAX_ANALYTICS_YEAR}."
    )

if readings:
    cumulative = [row for row in readings if row["kind"] == "reading"][:100]
    if cumulative:
        with st.expander("Накопительные показания (до 100 последних)", expanded=dataframe.empty):
            show_dashboard_table([
                {"Отделение": row["office"],
                 "Учёт": "Сумма по отделению" if row["meter_id"] == OFFICE_TOTAL_METER else row["meter_id"],
                 "Ресурс": RESOURCES[row["resource"]][0], "Дата замера (UTC)": row["measured_at"],
                 "Показание": f"{row['value']} {RESOURCES[row['resource']][1]}"}
                for row in cumulative
            ])

if dataframe.empty:
    if skipped_dates:
        st.info("После проверки дат не осталось данных для графиков.")
    elif readings:
        st.info("Первое накопительное показание задаёт точку отсчёта. Для расхода нужен следующий замер или запись расхода за период.")
    elif requested_office is None:
        st.warning("Нет данных для анализа.")
    else:
        st.warning("Отделение недоступно или по нему нет данных.")
        st.html('<a class="mailhack-dashboard-link" href="/analytics/" target="_self">Вся доступная статистика</a>')
    st.stop()

single_office = requested_office or (scope[1] if scope[0] == "office" else None)
if single_office is not None:
    office = dataframe.iloc[0]
    st.caption(f"Отделение № {single_office} · {office['Регион']} · {office['Адрес']}")
    territory = office["Городское или сельское"]
    status = office["Открытые и закрытые"]
    st.caption(f"Территория: {LABELS.get(territory, territory)} · Статус: {LABELS.get(status, status)}")
    if pd.notna(office["Площадь участка"]):
        st.caption(f"Площадь {office['Площадь участка']:g} м²")
    if pd.notna(office["Этажей"]):
        st.caption(f"Этажей: {int(office['Этажей'])}")
    if scope[0] != "office":
        st.html('<a class="mailhack-dashboard-link" href="/analytics/" target="_self">Вся доступная статистика</a>')

with st.sidebar:
    st.header("Параметры анализа")
    threshold = st.slider(
        "Порог аномалии X",
        min_value=1.1,
        max_value=5.0,
        value=2.0,
        step=0.1,
        help="Есть модель, которая предсказывает значение A без аномалии. Если измеренное значение превышает XA, то считаем это аномалией.",
    )
    st.caption("Чем выше X, тем меньше ложных срабатываний, но тем выше шанс пропустить реальные аномалии.")
    st.caption(f"Минимальная история для обучения: {MIN_TRAIN_MONTHS} месяцев")
    st.divider()
    scope_mask = pd.Series(True, index=dataframe.index)
    selected_ids = []
    if single_office is None:
        st.header("Фильтры сети и объектов")
        for key, label, _, column in OFFICE_FILTERS:
            options = sorted(dataframe[column].dropna().unique().tolist())
            requested = st.query_params.get(key)
            defaults = options if requested is None else [requested] if requested in options else []
            selected_options = st.multiselect(
                label, options, default=defaults,
                format_func=(lambda option: LABELS.get(option, option)) if key in ("territory", "status") else str,
            )
            scope_mask &= dataframe[column].isin(selected_options)
        available_ids = sorted(dataframe.loc[scope_mask, "id"].dropna().unique().tolist())
        selected_ids = st.multiselect(
            "Конкретные отделения",
            options=available_ids,
            placeholder="Все отделения по выбранным фильтрам",
        )

    months = pd.DatetimeIndex(sorted(dataframe["Месяц"].dropna().unique()))
    date_range = st.date_input(
        "Период",
        value=(months.min().date(), months.max().date()),
        min_value=months.min().date(),
        max_value=months.max().date(),
    )

with st.spinner("Рассчитываем прогнозы и выявляем аномалии..."):
    try:
        predicted_dataframe, validation_summary = calculate_walk_forward_predictions(
            dataframe,
            resources,
            MIN_TRAIN_MONTHS,
        )
        analyzed_dataframe = add_anomaly_flags(
            predicted_dataframe,
            resources,
            threshold,
        )
    except Exception as error:
        st.error(f"Ошибка расчёта моделей: {error}")
        st.stop()

filtered = analyzed_dataframe.loc[scope_mask].copy()

if selected_ids:
    filtered = filtered[filtered["id"].isin(selected_ids)].copy()

if isinstance(date_range, (tuple, list)) and len(date_range) == 2:
    start_month = pd.Timestamp(date_range[0]).to_period("M")
    end_month = pd.Timestamp(date_range[1]).to_period("M")
    filtered = filtered[
        filtered["Месяц"].dt.to_period("M").between(start_month, end_month)
    ].copy()
elif date_range:
    selected_date = date_range[0] if isinstance(date_range, (tuple, list)) else date_range
    selected_month = pd.Timestamp(selected_date).to_period("M")
    filtered = filtered[filtered["Месяц"].dt.to_period("M").eq(selected_month)].copy()

if filtered.empty:
    st.warning("Нет данных по выбранным фильтрам.")
    st.stop()

source_label = source_choices[source]
scope_label = f" · Отделений в выборке: {filtered['id'].nunique():,}" if single_office is None else ""
st.caption(f"Источник: {source_label}{scope_label} · Месяцев: {filtered['Месяц'].nunique()} · "
           f"Порог аномалии: X = {threshold:.1f}")

usage_columns = [config["usage"] for config in resources.values()]
observed_months = filtered.loc[filtered[usage_columns].notna().any(axis=1), "Месяц"]
if observed_months.empty:
    st.warning("За выбранный период нет показаний.")
    st.stop()
last_month = observed_months.max()


def render_requested_forecast():
    if not st.checkbox("Показать прогноз расхода и затрат"):
        return
    try:
        # The model trains on the network, but the result is restricted to the visible offices.
        network = (dataframe if scope[0] == "all" and requested_office is None
                   else load_data(source, ("all", ""), None)[0])
    except (OSError, ValueError, sqlite3.Error, SQLAlchemyError):
        logging.exception("Dashboard could not load training data for %s", source)
        st.error("Не удалось загрузить данные для прогноза.")
        return
    show_forecast(network, resources, filtered["id"])


if single_office is not None:
    show_office_values(filtered, resources, last_month)
    render_requested_forecast()

    if identity["role"] == AccessLevel.MANAGER:
        st.divider()
        st.subheader("Рекомендации по энергоэффективности")

        office_row = filtered.loc[filtered["Месяц"].eq(last_month)]
        if office_row.empty:
            st.info("Недостаточно данных для формирования рекомендаций.")
        else:
            latest = office_row.iloc[-1]
            office_history = analyzed_dataframe.loc[analyzed_dataframe["id"].eq(single_office)]
            recommendations = build_office_recommendations(latest, resources, office_history=office_history)
            if not recommendations:
                st.info("За выбранный месяц рекомендаций нет.")
            else:
                st.caption(
                    "Суммы показывают, сколько можно было бы сэкономить за месяц при возврате "
                    "расхода к прогнозу. Для каждого ресурса сумма указана один раз."
                )

            shown_in = {}
            for number, (recommendation, affected) in enumerate(recommendations, 1):
                with st.expander(f"Рекомендация {number}", expanded=(number == 1)):
                    st.markdown(recommendation)
                    for name in resources:
                        if name not in affected:
                            continue
                        if name in shown_in:
                            st.write(f"{name} · оценка в рекомендации № {shown_in[name]}")
                            continue
                        amount = latest[f"{name} - потенциальная экономия, ₽"]
                        effect = "тариф недоступен" if pd.isna(amount) else format_rubles(amount)
                        st.write(f"{name} · {effect}")
                        shown_in[name] = number

    st.stop()

latest = filtered[filtered["Месяц"].eq(last_month)].copy()
any_resource_reading = pd.Series(False, index=latest.index)
for config in resources.values():
    any_resource_reading |= latest[config["usage"]].notna()
latest_with_readings = latest[any_resource_reading].copy()

if latest_with_readings.empty:
    st.warning("За последний месяц выбранного периода нет фактических показаний.")
    st.stop()

latest_office_status = pd.DataFrame(index=latest_with_readings["id"].drop_duplicates())
latest_office_status.index.name = "id"
evaluated_offices = set()
for name, config in resources.items():
    anomaly_column = f"{name} - аномалия"
    status = latest_with_readings.groupby("id")[anomaly_column].max()
    latest_office_status = latest_office_status.join(status.rename(name), how="left")
    evaluated = latest_with_readings[config["usage"]].notna() & latest_with_readings[f"{name} - прогноз"].notna()
    evaluated_offices.update(latest_with_readings.loc[evaluated, "id"])
latest_office_status = latest_office_status.fillna(False).astype(bool)
latest_office_status["Есть аномалия"] = latest_office_status.any(axis=1)

network_anomalies = int(latest_office_status["Есть аномалия"].sum())
network_offices = int(len(latest_office_status))
network_anomaly_percent = f"{network_anomalies / len(evaluated_offices) * 100:.1f}%" if evaluated_offices else "—"
network_savings = []
for name, config in resources.items():
    savings_column = f"{name} - потенциальная экономия, ₽"
    resource_latest = latest[latest[config["usage"]].notna()]
    network_savings.append(resource_latest[savings_column].sum(min_count=1))

metric_columns = st.columns(4)
metric_columns[0].metric("Отделений с показаниями", f"{network_offices:,}".replace(",", " "))
metric_columns[1].metric("Отделений с аномалиями", f"{network_anomalies:,}".replace(",", " "))
metric_columns[2].metric("Доля аномалий среди оценённых", network_anomaly_percent)
metric_columns[3].metric("Потенциальная экономия за месяц", format_rubles(pd.Series(network_savings).sum(min_count=1)))

st.subheader(f"Аномалии по ресурсам — {last_month.strftime('%m.%Y')}")
st.caption(
    "Каждое отделение учитывается один раз внутри выбранного ресурса. "
    "Потенциальная экономия считается только для перерасхода: разница между фактом и прогнозом умножается на фактический тариф."
)

name = st.selectbox("Ресурс для анализа аномалий", list(resources))
config = resources[name]
usage_column = config["usage"]
anomaly_column = f"{name} - аномалия"
prediction_column = f"{name} - прогноз"
ratio_column = f"{name} - коэффициент отклонения"
savings_column = f"{name} - потенциальная экономия, ₽"

resource_data = latest[latest[usage_column].notna()].copy()
evaluated_data = resource_data.loc[resource_data[prediction_column].notna()]
office_status = evaluated_data.groupby("id")[anomaly_column].max()
anomalous_count = int(office_status.sum())
total_count = resource_data["id"].nunique()
evaluated_count = office_status.size
normal_count = evaluated_count - anomalous_count
anomaly_percent = f"{anomalous_count / evaluated_count * 100:.1f}%" if evaluated_count else "—"
savings = resource_data[savings_column].sum(min_count=1)

left_metric, middle_metric, right_metric = st.columns(3)
left_metric.metric("Всего отделений", f"{total_count:,}".replace(",", " "))
middle_metric.metric("Аномальных отделений", f"{anomalous_count:,}".replace(",", " "))
right_metric.metric("Доля аномалий среди оценённых", anomaly_percent)

if total_count:
    pie_data = pd.DataFrame({
        "Статус": ["Аномальные", "Без аномалии", "Нет прогноза"],
        "Количество отделений": [anomalous_count, normal_count, total_count - evaluated_count],
    })
    figure = px.pie(
        pie_data,
        names="Статус",
        values="Количество отделений",
        hole=0.58,
        title=f"Распределение отделений: {name.lower()}",
        color="Статус",
        color_discrete_map={
            "Аномальные": "#1858B5",
            "Без аномалии": "#2A9D8F",
            "Нет прогноза": "#8A94A6",
        },
    )
    figure.update_traces(
        textinfo="label+percent",
        textposition="inside",
        hovertemplate="%{label}<br>Отделений: %{value}<br>Доля: %{percent}<extra></extra>",
        insidetextorientation="radial",
    )
    figure.update_layout(
        legend_title="Статус",
        margin=dict(t=65, b=15, l=15, r=15),
        height=420,
    )
    st.plotly_chart(figure, use_container_width=True)
else:
    st.info("Нет отделений с фактическими показаниями по этому ресурсу.")

st.metric("Расчётная экономия при устранении перерасхода", format_rubles(savings))

problem_data = resource_data[resource_data[anomaly_column]].copy()
if not problem_data.empty:
    display_columns = [
        "id",
        "Регион",
        usage_column,
        prediction_column,
        ratio_column,
        savings_column,
    ]
    display_data = problem_data[display_columns].rename(columns={
        "id": "ID отделения",
        usage_column: "Фактический расход",
        prediction_column: "Прогноз расхода",
        ratio_column: "Отклонение, раз",
        savings_column: "Потенциальная экономия, ₽",
    }).sort_values("Отклонение, раз", ascending=False)
    show_dashboard_table(display_data, use_container_width=True)
elif resource_data[prediction_column].notna().any():
    st.success("Среди отделений с прогнозом по этому ресурсу аномалии не обнаружены.")
else:
    st.info("Для оценки аномалий пока недостаточно истории.")

monthly = filtered[["Месяц"]].drop_duplicates()

for name, config in resources.items():
    usage_column = config["usage"]
    cost_column = f"Суммарная стоимость {name}"
    usage_monthly = (
        filtered.groupby("Месяц", as_index=False)[usage_column]
        .sum(min_count=1)
        .rename(columns={usage_column: f"{name} — расход"})
    )
    cost_monthly = (
        filtered.groupby("Месяц", as_index=False)[cost_column]
        .sum(min_count=1)
        .rename(columns={cost_column: name})
    )
    monthly = monthly.merge(usage_monthly, on="Месяц", how="left")
    monthly = monthly.merge(cost_monthly, on="Месяц", how="left")
    for label, numerator in (("₽", cost_column), ("расход", usage_column)):
        for unit, denominator in (("м²", "Площадь участка"), ("посетителя", "Кол-во посетителей")):
            paired = filtered.loc[filtered[numerator].notna() & filtered[denominator].gt(0)]
            sums = paired.groupby("Месяц")[[numerator, denominator]].sum()
            monthly[f"{name} - {label} на {unit}"] = monthly["Месяц"].map(sums[numerator] / sums[denominator])

monthly = monthly.sort_values("Месяц")

st.subheader("Расход ресурсов по месяцам")
usage_name = st.selectbox("Ресурс для графика расхода", list(resources))
show_monthly_trend(monthly, f"{usage_name} — расход", "За выбранный период по этому ресурсу нет замеров.")

st.subheader("Динамика стоимости ресурсов")
st.caption("Суммы рассчитаны по показаниям с известным тарифом. Записи без тарифа в стоимость не входят.")
cost_name = st.selectbox("Ресурс для графика стоимости", list(resources))
show_monthly_trend(monthly, cost_name, "За выбранный период нет показаний с тарифом.", y_label="Стоимость, ₽",
                   title=f"Затраты на ресурс «{cost_name.lower()}»")

unit_metrics = (
    [f"{name} - ₽ на м²" for name in resources]
    + [f"{name} - ₽ на посетителя" for name in resources]
    + [f"{name} - расход на м²" for name in resources]
    + [f"{name} - расход на посетителя" for name in resources]
)

render_requested_forecast()

st.subheader("Удельные показатели по сети")
unit_metric = st.selectbox("Удельный показатель", unit_metrics)
if unit_metric.endswith("на посетителя"):
    st.caption("В расчёт входят отделения с известным положительным числом посетителей за месяц.")
show_monthly_trend(monthly, unit_metric, "За выбранный период нет данных для этого показателя.")

st.divider()
st.subheader(f"Рейтинг отделений за последний месяц ({last_month.strftime('%m.%Y')})")

last_aggregate = filtered[filtered["Месяц"].eq(last_month)].copy()
last_month_has_reading = pd.Series(False, index=last_aggregate.index)
for config in resources.values():
    last_month_has_reading |= last_aggregate[config["usage"]].notna()
last_aggregate = last_aggregate[last_month_has_reading].copy()
aggregate_specification = {
    "Площадь участка": ("Площадь участка", "mean"),
    "Кол-во посетителей": ("Кол-во посетителей", lambda values: values.sum(min_count=1)),
}

for name, config in resources.items():
    usage_column = config["usage"]
    cost_column = f"Суммарная стоимость {name}"
    savings_column = f"{name} - потенциальная экономия, ₽"
    anomaly_column = f"{name} - аномалия"
    aggregate_specification[usage_column] = (usage_column, lambda values: values.sum(min_count=1))
    aggregate_specification[cost_column] = (cost_column, lambda values: values.sum(min_count=1))
    aggregate_specification[savings_column] = (savings_column, lambda values: values.sum(min_count=1))
    aggregate_specification[anomaly_column] = (anomaly_column, "max")

ranked = last_aggregate.groupby(
    ["id", "Регион", "Городское или сельское", "Открытые и закрытые"],
    as_index=False,
).agg(**aggregate_specification)

for name, config in resources.items():
    usage_column = config["usage"]
    cost_column = f"Суммарная стоимость {name}"
    area = ranked["Площадь участка"].replace(0, np.nan)
    visitors = ranked["Кол-во посетителей"].where(ranked["Кол-во посетителей"].gt(0))
    ranked[f"{name} - ₽ на м²"] = ranked[cost_column] / area
    ranked[f"{name} - ₽ на посетителя"] = ranked[cost_column] / visitors
    ranked[f"{name} - расход на м²"] = ranked[usage_column] / area
    ranked[f"{name} - расход на посетителя"] = ranked[usage_column] / visitors

rank_metrics = (
    unit_metrics
    + [f"{name} - потенциальная экономия, ₽" for name in resources]
)

control_columns = st.columns(4)
with control_columns[0]:
    selected_metric = st.selectbox("Показатель рейтинга", rank_metrics)
with control_columns[1]:
    rank_direction = st.radio(
        "Сортировка",
        ["Наибольшие значения", "Наименьшие значения"],
        horizontal=False,
    )
with control_columns[3]:
    color_option = st.selectbox(
        "Группировка цвета",
        ["Без группировки", "Регион", "Городское или сельское", "Открытые и закрытые"],
    )

show_zero_rank = st.checkbox("Показывать отделения с нулевым значением")
if selected_metric.endswith("на посетителя"):
    st.caption("Отделения с нулевой или неизвестной посещаемостью не входят в этот рейтинг.")
ranked_data = ranked.dropna(subset=[selected_metric])
if not show_zero_rank:
    ranked_data = ranked_data.loc[ranked_data[selected_metric].ne(0)]
available_offices = len(ranked_data)
if not available_offices:
    with control_columns[2]:
        st.markdown("Количество отделений")
        st.caption("Доступно 0")
    st.info("Нет значений для выбранного показателя с учётом фильтра.")
else:
    count_key = "rank_office_count"
    max_count = min(MAX_RANK_OFFICES, available_offices)
    saved_count = st.session_state.get(count_key)
    count = saved_count if type(saved_count) is int else 10
    count = max(1, min(count, max_count))
    st.session_state[count_key] = count
    with control_columns[2]:
        entered_count = st.number_input(
            "Количество отделений", min_value=1, max_value=max_count,
            value=None, step=1, key=count_key,
            help=f"Введите целое число от 1 до {max_count}. Если очистить поле, восстановится значение по умолчанию.",
        )
    top_n = count if entered_count is None else entered_count
    ascending = rank_direction == "Наименьшие значения"
    ranked_data = ranked_data.sort_values(selected_metric, ascending=ascending).head(top_n)
    st.caption(
        f"На графике {len(ranked_data)} из {available_offices} отделений. "
        f"Лимит графика — {MAX_RANK_OFFICES}."
    )
    color_column = None if color_option == "Без группировки" else color_option
    ordered_ids = ranked_data["id"].tolist()
    hover_data = {
        "Регион": True,
        "Городское или сельское": True,
        "Открытые и закрытые": True,
        "Площадь участка": ":.6~g",
        "Кол-во посетителей": ":,.0f",
        selected_metric: ":.2f",
    }
    resource_name = selected_metric.split(" - ", 1)[0]
    if resource_name in resources:
        hover_data[resources[resource_name]["usage"]] = ":.6~g"
        hover_data[f"Суммарная стоимость {resource_name}"] = ":,.2f"
    figure = px.bar(
        ranked_data,
        x="id",
        y=selected_metric,
        orientation="v",
        color=color_column,
        hover_data=hover_data,
        title=f"{rank_direction}: {selected_metric}",
    )
    dense_chart = len(ranked_data) > 20
    figure.update_traces(
        texttemplate="%{y:.4~g}", textposition="outside", textfont_size=11,
        textangle=-90 if dense_chart else 0, cliponaxis=False,
    )
    figure.update_xaxes(
        type="category",
        categoryorder="array",
        categoryarray=ordered_ids,
        tickmode="array",
        tickvals=ordered_ids,
        tickangle=-90,
        title="ID отделения",
        automargin=True,
    )
    values = ranked_data[selected_metric]
    padding = 1.35 if dense_chart else 1.18
    figure.update_yaxes(range=[min(values.min(), 0) * padding, max(values.max(), 0) * padding or 1])
    format_numeric_axis(figure)
    figure.update_layout(
        height=460,
        legend=dict(orientation="h", y=1.02, yanchor="bottom"),
    )
    st.plotly_chart(figure, use_container_width=True)

st.subheader("Потенциальная экономия по отделениям")
saving_columns = [f"{name} - потенциальная экономия, ₽" for name in resources]
ranked["Итого потенциальная экономия, ₽"] = ranked[saving_columns].sum(axis=1, min_count=1)
show_zero_savings = st.checkbox("Показывать отделения с нулевой экономией")
savings_total = "Итого потенциальная экономия, ₽"
savings_ranking = ranked[["id", "Регион", savings_total]].dropna(subset=[savings_total])
if not show_zero_savings:
    savings_ranking = savings_ranking.loc[savings_ranking[savings_total].ne(0)]
savings_ranking = savings_ranking.nlargest(20, savings_total).rename(columns={
    "id": "ID отделения",
    savings_total: "Потенциальная экономия, ₽",
})
show_dashboard_table(savings_ranking, use_container_width=True)
