import os
import sqlite3
from contextlib import closing

import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st
from sklearn.linear_model import LinearRegression
from sqlalchemy import create_engine

from access import COOKIE, dashboard_scope, session_identity
from database import DEFAULT_DATABASE_PATH, DEFAULT_METRICS_CSV

st.set_page_config(
    page_title="Энергоэффективность ОПС",
    page_icon="📊",
    layout="wide",
)

def current_scope():
    token = st.context.cookies.get(COOKIE)
    if not token:
        return None
    try:
        uri = DEFAULT_DATABASE_PATH.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            return dashboard_scope(session_identity(connection, token))
    except sqlite3.Error:
        return None


scope = current_scope()
if scope is None:
    st.warning("Для просмотра статистики требуется вход и назначенная роль.")
    st.stop()


@st.fragment(run_every="15s")
def check_access():
    if current_scope() != scope:
        st.rerun()


check_access()
st.sidebar.markdown("[Личный кабинет и задачи](/)")
st.title("📊 Энергоэффективность отделений почтовой связи")
st.caption("Мониторинг ресурсов, временная проверка прогнозов и выявление перерасхода")

DATA_FILE = DEFAULT_METRICS_CSV
DATABASE_URL = os.getenv("DATABASE_URL")
MIN_TRAIN_MONTHS = 6
DATA_TTL_SECONDS = 3600
MODEL_TTL_SECONDS = 24 * 60 * 60
EPSILON = 1e-6

RESOURCE_LABELS = {
    "электроэнергии": "Электроэнергия",
    "тепла": "Тепло",
    "холодной воды": "Холодная вода",
    "горячей воды": "Горячая вода",
    "газа": "Газ",
}

BASE_COLUMNS = ["id", "Дата замера"]
OPTIONAL_DEFAULTS = {
    "Регион": "Не указан",
    "Кол-во посетителей": np.nan,
    "Площадь участка": np.nan,
    "Городское или сельское": "Не указано",
    "Открытые и закрытые": "Не указано",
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
        }
    return found


def to_numeric(series):
    values = series.astype(str).str.replace("\u00a0", "", regex=False).str.replace(" ", "", regex=False).str.replace(",", ".", regex=False)
    values = values.replace({"nan": np.nan, "None": np.nan, "": np.nan})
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

    date_values = dataframe["Дата замера"].astype(str).str.strip()
    try:
        parsed_dates = pd.to_datetime(date_values, format="mixed", dayfirst=True, errors="coerce")
    except (TypeError, ValueError):
        parsed_dates = pd.to_datetime(date_values, dayfirst=True, errors="coerce")
    dataframe["Дата замера"] = parsed_dates
    dataframe = dataframe.dropna(subset=["Дата замера"]).copy()
    if dataframe.empty:
        raise ValueError("В файле нет строк с корректными датами замера.")

    dataframe["id"] = dataframe["id"].astype(str).str.strip()
    dataframe = dataframe[dataframe["id"].ne("") & dataframe["id"].ne("nan")].copy()

    categorical_columns = [
        "Регион",
        "Городское или сельское",
        "Открытые и закрытые",
    ]
    numeric_columns = ["Площадь участка", "Кол-во посетителей"]
    for config in resources.values():
        numeric_columns.extend([config["usage"], config["tariff"]])

    for column in numeric_columns:
        dataframe[column] = to_numeric(dataframe[column])

    for column in categorical_columns:
        dataframe[column] = dataframe[column].fillna("Не указано").astype(str).str.strip()
        dataframe.loc[dataframe[column].eq(""), column] = "Не указано"

    dataframe["Месяц"] = dataframe["Дата замера"].dt.to_period("M").dt.to_timestamp()

    for name, config in resources.items():
        cost_column = f"Суммарная стоимость {name}"
        dataframe[cost_column] = dataframe[config["usage"]] * dataframe[config["tariff"]]

    aggregation = {
        "Регион": "first",
        "Площадь участка": "mean",
        "Кол-во посетителей": lambda values: values.sum(min_count=1),
        "Городское или сельское": "first",
        "Открытые и закрытые": "first",
    }
    for name, config in resources.items():
        usage_column = config["usage"]
        cost_column = f"Суммарная стоимость {name}"
        aggregation[usage_column] = lambda values: values.sum(min_count=1)
        aggregation[cost_column] = lambda values: values.sum(min_count=1)

    panel = (
        dataframe.groupby(["id", "Месяц"], as_index=False, sort=True)
        .agg(aggregation)
        .sort_values(["id", "Месяц"])
        .reset_index(drop=True)
    )

    all_months = pd.date_range(panel["Месяц"].min(), panel["Месяц"].max(), freq="MS")
    all_ids = panel["id"].drop_duplicates().tolist()
    monthly_grid = pd.MultiIndex.from_product(
        [all_ids, all_months], names=["id", "Месяц"]
    ).to_frame(index=False)
    panel = monthly_grid.merge(panel, on=["id", "Месяц"], how="left")
    panel = panel.sort_values(["id", "Месяц"]).reset_index(drop=True)

    for column in categorical_columns + ["Площадь участка"]:
        panel[column] = panel.groupby("id", sort=False)[column].transform(
            lambda values: values.ffill().bfill()
        )

    panel["Дата замера"] = panel["Месяц"]
    return panel, resources


@st.cache_data(ttl=DATA_TTL_SECONDS, show_spinner="Загружаем данные...")
def load_data(csv_path, file_mtime, database_url, data_scope, requested_office=None):
    if database_url:
        engine = create_engine(database_url, pool_pre_ping=True)
        try:
            with engine.connect() as connection:
                raw_dataframe = pd.read_sql("SELECT * FROM post_offices_metrics", connection)
        finally:
            engine.dispose()
    else:
        raw_dataframe = pd.read_csv(csv_path, dtype={"id": str})
    scope_type, value = data_scope
    if scope_type == "region":
        if "Регион" not in raw_dataframe:
            raise ValueError("В источнике отсутствует регион.")
        raw_dataframe = raw_dataframe[raw_dataframe["Регион"].astype("string").str.strip().eq(value)]
    elif scope_type == "office":
        raw_dataframe = raw_dataframe[raw_dataframe["id"].astype("string").str.strip().eq(value)]
    elif scope_type == "offices":
        raw_dataframe = raw_dataframe[raw_dataframe["id"].astype("string").str.strip().isin(value)]
    elif scope_type != "all":
        raise ValueError("Нет доступа к статистике.")
    if requested_office is not None:
        office_ids = raw_dataframe["id"].astype("string").str.strip()
        raw_dataframe = raw_dataframe[office_ids.eq(requested_office)]
    if raw_dataframe.empty:
        return raw_dataframe, {}
    return prepare_dataframe(raw_dataframe)


def build_feature_matrix(dataframe, usage_column):
    ordered = dataframe.sort_values(["id", "Месяц"]).copy()
    grouped_usage = ordered.groupby("id", sort=False)[usage_column]
    visitors = ordered.groupby("id", sort=False)["Кол-во посетителей"]

    features = pd.DataFrame(index=ordered.index)
    features["Площадь участка"] = ordered["Площадь участка"]

    for lag in range(1, 7):
        features[f"Лаг {lag}"] = grouped_usage.shift(lag)

    for lag in [1, 2, 3]:
        features[f"Посетители лаг {lag}"] = visitors.shift(lag)

    month_number = ordered["Месяц"].dt.month.astype(float)
    features["Месяц sin"] = np.sin(2 * np.pi * month_number / 12)
    features["Месяц cos"] = np.cos(2 * np.pi * month_number / 12)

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


@st.cache_data(ttl=MODEL_TTL_SECONDS, show_spinner="Проводим помесячную временную проверку моделей...")
def calculate_walk_forward_predictions(panel, resources, min_train_months):
    result = panel.sort_values(["id", "Месяц"]).reset_index(drop=True).copy()
    available_months = pd.DatetimeIndex(sorted(result["Месяц"].dropna().unique()))
    validation_rows = []

    for name, config in resources.items():
        usage_column = config["usage"]
        target = pd.to_numeric(result[usage_column], errors="coerce")
        features = build_feature_matrix(result, usage_column)
        predictions = np.full(len(result), np.nan, dtype=float)

        for month_index in range(min_train_months, len(available_months)):
            target_month = available_months[month_index]
            train_mask = (
                (result["Месяц"] < target_month)
                & target.notna()
                & target.ge(0)
            )
            test_mask = result["Месяц"].eq(target_month)
            train_indices = result.index[train_mask]
            test_indices = result.index[test_mask]

            if len(test_indices) == 0:
                continue
            train_months = result.loc[train_indices, "Месяц"].nunique()
            if train_months < min_train_months or len(train_indices) < max(10, train_months):
                continue

            try:
                month_predictions = fit_and_predict_month(
                    features,
                    target,
                    train_indices,
                    test_indices,
                )
                predictions[test_indices] = month_predictions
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
        potential_saving = (excess_usage * tariff).where(anomaly, 0)
        potential_saving = potential_saving.where(valid)

        result[f"{name} - коэффициент отклонения"] = ratio.where(valid)
        result[f"{name} - аномалия"] = anomaly.fillna(False)
        result[f"{name} - потенциальная экономия, ₽"] = potential_saving

    return result



def format_rubles(value):
    if pd.isna(value):
        value = 0
    return f"{value:,.0f} ₽".replace(",", " ")


def format_number(value):
    if pd.isna(value):
        return "—"
    return f"{value:,.2f}".replace(",", " ")


if not DATABASE_URL and not DATA_FILE.exists():
    st.error(f"Файл {DATA_FILE.name} не найден. Положите CSV рядом с dashboard.py или задайте DATABASE_URL.")
    st.stop()

requested_office = st.query_params.get("office")
try:
    file_mtime = DATA_FILE.stat().st_mtime if DATA_FILE.exists() else 0.0
    dataframe, resources = load_data(str(DATA_FILE), file_mtime, DATABASE_URL, scope, requested_office)
except Exception:
    st.error("Не удалось загрузить показатели. Проверьте источник данных и обязательные колонки.")
    st.stop()

if dataframe.empty:
    if requested_office is None:
        st.warning("Нет данных для анализа.")
    else:
        st.warning("Отделение недоступно или по нему нет данных.")
        st.markdown("[Открыть доступную статистику](/analytics/)")
    st.stop()

if requested_office is not None:
    st.caption(f"Отделение № {requested_office}")
    st.markdown("[Открыть доступную статистику](/analytics/)")

with st.sidebar:
    st.header("Параметры анализа")
    threshold = st.slider(
        "Порог аномалии X",
        min_value=1.1,
        max_value=5.0,
        value=2.0,
        step=0.1,
        help="Значение считается аномальным, если факт отличается от прогноза более чем в X раз.",
    )
    st.caption(f"Минимальная история для обучения: {MIN_TRAIN_MONTHS} месяцев")
    st.divider()
    st.header("Фильтры сети и объектов")

    regions = sorted(dataframe["Регион"].dropna().unique().tolist())
    selected_regions = st.multiselect("Регион", regions, default=regions)

    territory_values = sorted(dataframe["Городское или сельское"].dropna().unique().tolist())
    selected_territories = st.multiselect("Территория", territory_values, default=territory_values)

    status_values = sorted(dataframe["Открытые и закрытые"].dropna().unique().tolist())
    selected_statuses = st.multiselect("Статус объекта", status_values, default=status_values)

    available_base = dataframe[
        dataframe["Регион"].isin(selected_regions)
        & dataframe["Городское или сельское"].isin(selected_territories)
        & dataframe["Открытые и закрытые"].isin(selected_statuses)
    ]
    available_ids = sorted(available_base["id"].dropna().unique().tolist())
    selected_ids = []
    if requested_office is None:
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

filtered = analyzed_dataframe[
    analyzed_dataframe["Регион"].isin(selected_regions)
    & analyzed_dataframe["Городское или сельское"].isin(selected_territories)
    & analyzed_dataframe["Открытые и закрытые"].isin(selected_statuses)
].copy()

if selected_ids:
    filtered = filtered[filtered["id"].isin(selected_ids)].copy()

if isinstance(date_range, (tuple, list)) and len(date_range) == 2:
    start_month = pd.Timestamp(date_range[0]).to_period("M")
    end_month = pd.Timestamp(date_range[1]).to_period("M")
    filtered = filtered[
        filtered["Месяц"].dt.to_period("M").between(start_month, end_month)
    ].copy()
elif date_range:
    selected_month = pd.Timestamp(date_range).to_period("M")
    filtered = filtered[filtered["Месяц"].dt.to_period("M").eq(selected_month)].copy()

if filtered.empty:
    st.warning("Нет данных по выбранным фильтрам.")
    st.stop()

source_label = "SQL БД" if DATABASE_URL else DATA_FILE.name
scope_label = f"{filtered['id'].nunique():,} отделений"
st.caption(
    f"Источник: {source_label} · Объектов в выборке: {scope_label} · "
    f"Месяцев: {filtered['Месяц'].nunique()} · Порог аномалии: X = {threshold:.1f}"
)

last_month = filtered["Месяц"].max()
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
for name in resources:
    anomaly_column = f"{name} - аномалия"
    status = latest_with_readings.groupby("id")[anomaly_column].max()
    latest_office_status = latest_office_status.join(status.rename(name), how="left")
latest_office_status = latest_office_status.fillna(False).astype(bool)
latest_office_status["Есть аномалия"] = latest_office_status.any(axis=1)

network_anomalies = int(latest_office_status["Есть аномалия"].sum())
network_offices = int(len(latest_office_status))
network_anomaly_percent = network_anomalies / network_offices * 100 if network_offices else 0
network_savings = 0.0
for name, config in resources.items():
    savings_column = f"{name} - потенциальная экономия, ₽"
    resource_latest = latest[latest[config["usage"]].notna()]
    network_savings += float(resource_latest[savings_column].sum())

metric_columns = st.columns(4)
metric_columns[0].metric("Отделений с показаниями", f"{network_offices:,}".replace(",", " "))
metric_columns[1].metric("Отделений с аномалиями", f"{network_anomalies:,}".replace(",", " "))
metric_columns[2].metric("Доля отделений с аномалиями", f"{network_anomaly_percent:.1f}%")
metric_columns[3].metric("Потенциальная экономия за месяц", format_rubles(network_savings))

st.subheader(f"Аномалии по ресурсам — {last_month.strftime('%m.%Y')}")
st.caption(
    "Каждое отделение учитывается один раз внутри выбранного ресурса. "
    "Потенциальная экономия считается только для перерасхода: разница между фактом и прогнозом умножается на фактический тариф."
)

anomaly_tabs = st.tabs(list(resources.keys()))
for tab, (name, config) in zip(anomaly_tabs, resources.items()):
    with tab:
        usage_column = config["usage"]
        anomaly_column = f"{name} - аномалия"
        prediction_column = f"{name} - прогноз"
        ratio_column = f"{name} - коэффициент отклонения"
        savings_column = f"{name} - потенциальная экономия, ₽"

        resource_data = latest[latest[usage_column].notna()].copy()
        office_status = resource_data.groupby("id")[anomaly_column].max()
        anomalous_count = int(office_status.sum())
        total_count = int(office_status.shape[0])
        normal_count = total_count - anomalous_count
        anomaly_percent = anomalous_count / total_count * 100 if total_count else 0
        savings = float(resource_data[savings_column].sum())

        left_metric, middle_metric, right_metric = st.columns(3)
        left_metric.metric("Всего отделений", f"{total_count:,}".replace(",", " "))
        middle_metric.metric("Аномальных отделений", f"{anomalous_count:,}".replace(",", " "))
        right_metric.metric("Доля аномальных", f"{anomaly_percent:.1f}%")

        if total_count:
            pie_data = pd.DataFrame({
                "Статус": ["Аномальные", "Без аномалии"],
                "Количество отделений": [anomalous_count, normal_count],
            })
            figure = px.pie(
                pie_data,
                names="Статус",
                values="Количество отделений",
                hole=0.58,
                title=f"Распределение отделений: {name.lower()}",
                color="Статус",
                color_discrete_map={
                    "Аномальные": "#E45756",
                    "Без аномалии": "#2A9D8F",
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
            st.dataframe(display_data, use_container_width=True, hide_index=True)
        else:
            st.success("Аномальных отделений по этому ресурсу не обнаружено.")

monthly = filtered.groupby("Месяц", as_index=False).agg(
    Площадь=("Площадь участка", "sum"),
    Посетители=("Кол-во посетителей", "sum"),
)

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
    monthly[f"{name} - ₽ на м²"] = monthly[name] / monthly["Площадь"].replace(0, np.nan)
    monthly[f"{name} - ₽ на посетителя"] = monthly[name] / monthly["Посетители"].replace(0, np.nan)
    monthly[f"{name} - расход на м²"] = monthly[f"{name} — расход"] / monthly["Площадь"].replace(0, np.nan)
    monthly[f"{name} - расход на посетителя"] = monthly[f"{name} — расход"] / monthly["Посетители"].replace(0, np.nan)

monthly = monthly.sort_values("Месяц")

st.subheader("Динамика стоимости ресурсов")
cost_tabs = st.tabs(list(resources.keys()))
for tab, name in zip(cost_tabs, resources.keys()):
    with tab:
        figure = px.line(
            monthly,
            x="Месяц",
            y=name,
            markers=True,
            title=f"Затраты на ресурс «{name.lower()}»",
        )
        figure.update_layout(
            xaxis_title="Месяц",
            yaxis_title="Стоимость, ₽",
            xaxis=dict(tickformat="%b %Y", dtick="M1"),
        )
        st.plotly_chart(figure, use_container_width=True)

unit_metrics = (
    [f"{name} - ₽ на м²" for name in resources]
    + [f"{name} - ₽ на посетителя" for name in resources]
    + [f"{name} - расход на м²" for name in resources]
    + [f"{name} - расход на посетителя" for name in resources]
)

st.subheader("Удельные показатели по сети")
unit_tabs = st.tabs(unit_metrics)
for tab, metric in zip(unit_tabs, unit_metrics):
    with tab:
        figure = px.line(
            monthly,
            x="Месяц",
            y=metric,
            markers=True,
            title=metric,
        )
        figure.update_layout(
            xaxis_title="Месяц",
            yaxis_title=metric,
            xaxis=dict(tickformat="%b %Y", dtick="M1"),
        )
        st.plotly_chart(figure, use_container_width=True)

st.divider()
st.subheader(f"Рейтинг отделений за последний месяц ({last_month.strftime('%m.%Y')})")

last_aggregate = filtered[filtered["Месяц"].eq(last_month)].copy()
last_month_has_reading = pd.Series(False, index=last_aggregate.index)
for config in resources.values():
    last_month_has_reading |= last_aggregate[config["usage"]].notna()
last_aggregate = last_aggregate[last_month_has_reading].copy()
aggregate_specification = {
    "Площадь участка": ("Площадь участка", "mean"),
    "Кол-во посетителей": ("Кол-во посетителей", "sum"),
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
    visitors = ranked["Кол-во посетителей"].replace(0, np.nan)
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
with control_columns[2]:
    top_n = st.number_input("Количество отделений", min_value=3, max_value=100, value=10, step=1)
with control_columns[3]:
    color_option = st.selectbox(
        "Группировка цвета",
        ["Без группировки", "Регион", "Городское или сельское", "Открытые и закрытые"],
    )

ranked_data = ranked.dropna(subset=[selected_metric]).copy()
ascending = rank_direction == "Наименьшие значения"
ranked_data = ranked_data.sort_values(selected_metric, ascending=ascending).head(int(top_n))

if ranked_data.empty:
    st.info("Нет значений для выбранного показателя.")
else:
    color_column = None if color_option == "Без группировки" else color_option
    ordered_ids = ranked_data["id"].tolist()
    figure = px.bar(
        ranked_data,
        x="id",
        y=selected_metric,
        color=color_column,
        text_auto=".2f",
        hover_data={
            "id": True,
            "Регион": True,
            "Городское или сельское": True,
            "Открытые и закрытые": True,
            "Площадь участка": ":.1f",
            "Кол-во посетителей": ":,.0f",
            selected_metric: ":.2f",
        },
        title=f"{rank_direction}: {selected_metric}",
    )
    figure.update_xaxes(
        type="category",
        categoryorder="array",
        categoryarray=ordered_ids,
        title="ID отделения",
    )
    figure.update_yaxes(title=selected_metric)
    figure.update_traces(textposition="outside")
    st.plotly_chart(figure, use_container_width=True)

st.subheader("Потенциальная экономия по отделениям")
saving_columns = [f"{name} - потенциальная экономия, ₽" for name in resources]
ranked["Итого потенциальная экономия, ₽"] = ranked[saving_columns].sum(axis=1)
savings_ranking = ranked[
    ["id", "Регион", "Итого потенциальная экономия, ₽"]
].sort_values("Итого потенциальная экономия, ₽", ascending=False).head(20)
savings_ranking = savings_ranking.rename(columns={
    "id": "ID отделения",
    "Итого потенциальная экономия, ₽": "Потенциальная экономия, ₽",
})
savings_ranking=savings_ranking[savings_ranking["Потенциальная экономия, ₽"]>0]
st.dataframe(savings_ranking, use_container_width=True, hide_index=True)
