"""Раздел дашборда с прогнозом на будущие месяцы."""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from analytics.dashboard_views import format_numeric_axis
from analytics.usage_forecast import (
    MIN_LEVEL_MONTHS, MODEL_RESOURCES, YEAR, complete_months, forecast_resource, monthly_totals,
)

MAX_HORIZON = 24
FACT_COLOR = "#8A94A6"
FORECAST_COLOR = "#1858B5"
BAND_COLOR = "rgba(24, 88, 181, 0.18)"

cached_forecast = st.cache_data(ttl=3600, max_entries=24, show_spinner="Строим прогноз...")(forecast_resource)


def forecast_figure(fact, totals, usage_column):
    figure = go.Figure()
    figure.add_scatter(x=totals["Месяц"], y=totals["hi80"], mode="lines", line_width=0,
                       showlegend=False, hoverinfo="skip")
    figure.add_scatter(x=totals["Месяц"], y=totals["lo80"], mode="lines", line_width=0, fill="tonexty",
                       fillcolor=BAND_COLOR, name="Интервал 80%", hoverinfo="skip")
    figure.add_scatter(x=fact.index, y=fact, mode="lines+markers", name="Факт", line_color=FACT_COLOR)
    figure.add_scatter(
        x=totals["Месяц"], y=totals["forecast"], mode="lines+markers", name="Прогноз",
        line_color=FORECAST_COLOR, customdata=totals[["lo80", "hi80"]],
        hovertemplate="%{x|%m.%Y}<br>Прогноз: %{y:,.1f}<br>От %{customdata[0]:,.1f} до %{customdata[1]:,.1f}"
                      "<extra></extra>",
    )
    forecast_start = totals["Месяц"].min()
    if pd.notna(forecast_start):
        previous_month = forecast_start - pd.offsets.MonthBegin(1)
        boundary = previous_month + (forecast_start - previous_month) / 2
        figure.add_vline(x=boundary, line_width=1, line_dash="dot", line_color=FACT_COLOR)
        figure.add_annotation(
            x=boundary, y=1, xref="x", yref="paper", text="Начало прогноза",
            showarrow=False, xanchor="left", yanchor="top", xshift=7,
        )
    figure.update_layout(
        xaxis=dict(type="date", nticks=12, tickformat="%m.%Y"),
        yaxis=dict(title=usage_column, rangemode="tozero"),
        legend=dict(orientation="h", y=1.1),
    )
    format_numeric_axis(figure)
    return figure


def show_forecast(network, resources, office_ids):
    """Обучается на network, показывает только office_ids."""
    st.subheader("Прогноз расхода и затрат")
    names = [name for name, config in resources.items() if config["usage"] in MODEL_RESOURCES]
    if not names:
        st.info("Для этих ресурсов прогноз не поддерживается.")
        return
    left, right = st.columns(2)
    name = left.selectbox("Ресурс для прогноза", names)
    horizon = right.slider("Горизонт планирования, месяцев", 1, MAX_HORIZON, 12)

    usage_column = resources[name]["usage"]
    office_ids = sorted(set(office_ids))
    history = complete_months(network, pd.Timestamp.now("UTC").tz_localize(None))
    forecast = cached_forecast(history, usage_column, f"Суммарная стоимость {name}", horizon, office_ids)
    if forecast.empty:
        st.info(
            f"Недостаточно данных для прогноза. Отделению нужно не меньше {MIN_LEVEL_MONTHS} недавних месяцев "
            f"с расходом без аномалий, а сети — история минимум за {YEAR} месяцев. "
            "Для тепла и газа прогнозируемые месяцы должны быть в истории региона."
        )
        return

    covered = forecast["id"].unique()
    totals = monthly_totals(forecast)
    fact = (history.loc[history["id"].isin(covered)].groupby("Месяц")[usage_column]
            .sum(min_count=1).dropna().tail(24))
    start, end = totals["Месяц"].min(), totals["Месяц"].max()
    st.caption(
        f"Период: {start:%m.%Y}–{end:%m.%Y}, от последнего месяца с данными по ресурсу. "
        f"Отделений в прогнозе: {len(covered)} из {len(office_ids)}. "
        "Сезонность рассчитана по всей сети (для тепла и газа — по региону), уровень расхода — по самому отделению. "
        "Фактическое значение с вероятностью около 80% попадёт в закрашенный интервал."
    )

    cost = totals["cost_rub"].sum(min_count=1)
    volume_metric, cost_metric = st.columns(2)
    volume_metric.metric(f"Расход за период: {name.lower()}", f"{totals['forecast'].sum():,.1f}".replace(",", " "))
    cost_metric.metric("Затраты за период", "—" if pd.isna(cost) else f"{cost:,.0f} ₽".replace(",", " "))
    if forecast["cost_rub"].isna().any():
        st.caption("Затраты посчитаны только по отделениям с известным тарифом.")

    st.plotly_chart(forecast_figure(fact, totals, usage_column), use_container_width=True)

    labels = {"id": "ID отделения", "forecast": "Прогноз", "lo80": "Нижняя граница",
              "hi80": "Верхняя граница", "tariff": "Тариф, ₽", "cost_rub": "Затраты, ₽"}
    with st.expander("Прогноз по месяцам"):
        table = totals.assign(Месяц=totals["Месяц"].dt.strftime("%m.%Y")).rename(columns=labels)
        st.dataframe(table.round(2), use_container_width=True, hide_index=True)
    export = forecast[["id", "Месяц", "forecast", "lo80", "hi80", "tariff", "cost_rub"]]
    export = export.assign(Месяц=export["Месяц"].dt.strftime("%Y-%m")).rename(columns=labels)
    st.download_button(
        "Скачать прогноз по отделениям (CSV)",
        export.round(2).to_csv(index=False).encode("utf-8-sig"),
        file_name=f"forecast_{MODEL_RESOURCES[usage_column]}_{start:%Y-%m}_{end:%Y-%m}.csv",
        mime="text/csv",
    )
