import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta

import pandas as pd
import streamlit as st

import database
from forecast import ForecastHorizon, Resource, forecast_usage
from models import PostOffice, ResourceUsage


RESOURCE_LABELS = {
    Resource.ELECTRICITY: "Электроэнергия",
    Resource.HOT_WATER: "Горячая вода",
    Resource.COLD_WATER: "Холодная вода",
    Resource.HEATING: "Отопление",
    Resource.GAS: "Газ",
}
HORIZON_LABELS = {
    ForecastHorizon.MONTH: "Ближайший месяц",
    ForecastHorizon.YEAR: "Ближайший год",
}


def render_usage(
    offices: list[PostOffice],
    histories: dict[int, list[ResourceUsage]],
    resource: Resource,
    horizon: ForecastHorizon | None,
    today: date,
) -> None:
    rows: list[tuple[datetime, float, str]] = []
    for office in offices:
        for record in histories[office.id]:
            amount = getattr(record, resource)
            if amount is not None:
                label = "Факт" if horizon else f"{office.city}, {office.address} (№ {office.id})"
                rows.append((record.recorded_at, amount, label))

    if not rows:
        st.info("За выбранный период нет данных по этому ресурсу.")
        return

    if horizon is not None:
        try:
            points = forecast_usage(histories[offices[0].id], resource, horizon, as_of=today)
        except NotImplementedError:
            st.info("Модель прогноза пока не подключена.")
        except ValueError as error:
            st.error(str(error))
        else:
            if not points:
                st.info("Модель не вернула прогноз за выбранный период.")
            rows.extend(
                (datetime.combine(point.day, time.min), point.amount, "Прогноз")
                for point in points
            )

    chart = pd.DataFrame(rows, columns=["Дата", "Расход", "Ряд"])
    chart["Дата"] = pd.to_datetime(chart["Дата"], utc=True)
    st.line_chart(chart.sort_values("Дата"), x="Дата", y="Расход", color="Ряд")


def office_label(option: PostOffice | None) -> str:
    if option is None:
        return "Все отделения"
    return f"{option.city}, {option.address} (№ {option.id})"


def render_dashboard(connection: sqlite3.Connection) -> None:
    offices = database.list_offices(connection)
    if not offices:
        st.info("В базе пока нет отделений.")
        return

    city_options: list[str | None] = [None, *sorted({office.city for office in offices})]
    city = st.sidebar.selectbox(
        "Город",
        city_options,
        format_func=lambda value: value or "Все города",
    )
    offices = [office for office in offices if city is None or office.city == city]
    type_options: list[str | None] = [None, *sorted({office.office_type for office in offices})]
    office_type = st.sidebar.selectbox(
        "Тип отделения", type_options,
        format_func=lambda value: value or "Все типы",
    )
    matching_offices = [
        office for office in offices
        if office_type is None or office.office_type == office_type
    ]
    office_options: list[PostOffice | None] = [None, *matching_offices]
    selected_office = st.sidebar.selectbox(
        "Отделение", office_options, format_func=office_label
    )
    selected = matching_offices if selected_office is None else [selected_office]
    resource = st.sidebar.selectbox(
        "Ресурс", list(RESOURCE_LABELS), format_func=RESOURCE_LABELS.__getitem__
    )
    horizon = None
    if selected_office is not None:
        horizon = st.sidebar.selectbox(
            "Горизонт прогноза", list(HORIZON_LABELS),
            format_func=HORIZON_LABELS.__getitem__,
        )

    today = date.today()
    start = st.sidebar.date_input("История с", value=today - timedelta(days=365), max_value=today)
    histories = {
        office.id: database.list_usage(connection, office.id, start, today)
        for office in selected
    }
    render_usage(selected, histories, resource, horizon, today)


def main() -> None:
    st.set_page_config(page_title="Расход ресурсов", layout="wide")
    st.title("Расход ресурсов")
    if not database.DEFAULT_DATABASE_PATH.is_file():
        st.info("История появится после создания базы и загрузки данных.")
        return

    try:
        with closing(database.connect(database.DEFAULT_DATABASE_PATH)) as connection:
            render_dashboard(connection)
    except NotImplementedError:
        st.info("Загрузка отделений и истории из базы пока не реализована.")
    except sqlite3.Error:
        st.error("Не удалось загрузить данные из SQLite.")


if __name__ == "__main__":
    main()
