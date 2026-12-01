from html import escape

import pandas as pd
import plotly.express as px
import streamlit as st

from analytics.dashboard_series import monthly_value_series


NAVIGATION_CSS = """
<style>
.mailhack-dashboard-link, .mailhack-dashboard-logout button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-height: 2.5rem;
    padding: .4rem .75rem;
    border: 1px solid #879cb6;
    border-radius: .5rem;
    background: #edf3fa;
    color: #18283e;
    font: inherit;
    font-weight: 600;
    text-decoration: none;
    cursor: pointer;
}
.mailhack-dashboard-link:visited { color: #18283e; }
.mailhack-dashboard-link:hover, .mailhack-dashboard-logout button:hover {
    color: #18283e;
    border-color: #164b97;
}
.mailhack-dashboard-link:focus-visible, .mailhack-dashboard-logout button:focus-visible {
    outline: 2px solid #1858b5;
    outline-offset: 3px;
}
.mailhack-dashboard-links { display: grid; gap: .55rem; }
[data-testid="stSidebar"]:has(.mailhack-dashboard-links) [data-testid="stSidebarHeader"] {
    margin-bottom: 0;
    padding-block: .35rem;
}
[data-testid="stSidebar"]:has(.mailhack-dashboard-links) [data-testid="stSidebarUserContent"] {
    padding-top: 0;
}
.mailhack-dashboard-logout { position: fixed; z-index: 999; top: 4.25rem; right: 1rem; margin: 0; }
</style>
"""


def render_navigation(csrf, can_import):
    st.html(NAVIGATION_CSS)
    st.html(
        '<form class="mailhack-dashboard-logout" action="/logout" method="post" target="_self">'
        f'<input type="hidden" name="csrf" value="{escape(csrf, quote=True)}">'
        '<button type="submit">Выйти</button></form>'
    )
    import_link = (
        '<a class="mailhack-dashboard-link" href="/#monthly-import" target="_self">Загрузить месячный CSV</a>'
        if can_import else ""
    )
    st.sidebar.html(
        '<nav class="mailhack-dashboard-links" aria-label="Навигация">'
        '<a class="mailhack-dashboard-link" href="/" target="_self">Личный кабинет и задачи</a>'
        '<a class="mailhack-dashboard-link" href="/manual" target="_self">Руководство</a>'
        f"{import_link}</nav>"
    )


def format_numeric_axis(figure, *, axis="y"):
    update_axis = figure.update_xaxes if axis == "x" else figure.update_yaxes
    update_axis(
        automargin=True,
        tickmode="auto",
        nticks=7,
        tickformatstops=[dict(dtickrange=[1000, None], value="~s")],
    )


def show_monthly_trend(monthly, column, empty_message, *, y_label=None, title=None):
    points = monthly_value_series(monthly, column)
    if points.empty:
        st.info(empty_message)
        return
    figure = px.line(points, x="Месяц", y=column, markers=True, title=title)
    figure.update_layout(
        xaxis=dict(type="date", tickmode="auto", nticks=10, tickformat="%m.%Y", hoverformat="%m.%Y"),
        yaxis_title=y_label or column,
    )
    format_numeric_axis(figure)
    st.plotly_chart(figure, use_container_width=True)


def show_dashboard_table(data, **options):
    st.dataframe(data, hide_index=True, column_config={"_index": "ID"}, **options)


def show_office_values(filtered, resources, last_month):
    latest = filtered.loc[filtered["Месяц"].eq(last_month)].iloc[0]
    area = latest["Площадь участка"]
    visitors = latest["Кол-во посетителей"]
    snapshot = []
    for name, config in resources.items():
        usage = latest[config["usage"]]
        predicted = latest[f"{name} - прогноз"]
        if pd.isna(usage):
            status = "Нет показаний"
        elif pd.isna(predicted):
            status = "Недостаточно истории"
        else:
            status = "Аномалия" if latest[f"{name} - аномалия"] else "Без аномалии"
        snapshot.append({
            "Ресурс": f"{name}, {config['unit']}", "Расход": usage, "Прогноз": predicted, "Оценка": status,
            "Расход на м²": usage / area if pd.notna(area) and area > 0 else None,
            "Расход на посетителя": usage / visitors if pd.notna(visitors) and visitors > 0 else None,
            "Стоимость, ₽": latest[f"Суммарная стоимость {name}"],
            "Потенциальная экономия, ₽": latest[f"{name} - потенциальная экономия, ₽"],
        })

    st.subheader(f"Показатели отделения за {last_month:%m.%Y}")
    show_zero = st.checkbox("Показывать ресурсы и месяцы с нулевым расходом")
    snapshot_data = pd.DataFrame(snapshot)
    if not show_zero:
        snapshot_data = snapshot_data.loc[~snapshot_data["Расход"].eq(0)]
    show_dashboard_table(snapshot_data)
    st.subheader("Динамика показателей по месяцам")
    resource = st.selectbox("Ресурс", list(resources))
    usage_column = resources[resource]["usage"]
    cost_column = f"Суммарная стоимость {resource}"
    visitors_column = "Кол-во посетителей"
    unit = resources[resource]["unit"]
    labels = {
        usage_column: f"Расход, {unit}",
        cost_column: "Стоимость, ₽",
        "Расход на м²": f"Расход, {unit}/м²",
        "Расход на посетителя": f"Расход, {unit}/посетителя",
        "₽ на посетителя": "Стоимость, ₽/посетителя",
        visitors_column: "Посетители, чел.",
    }
    metric = st.selectbox("Показатель графика", list(labels), format_func=labels.__getitem__)
    rows = filtered.loc[filtered[usage_column].notna(),
                        ["Месяц", usage_column, cost_column, visitors_column, "Площадь участка"]].copy()
    if rows.empty:
        st.info("За выбранный период по этому ресурсу нет замеров.")
        return
    if not show_zero:
        rows = rows.loc[rows[usage_column].ne(0)]
        if rows.empty:
            st.info("Все замеры по этому ресурсу за выбранный период равны нулю.")
            return
    visitors = rows[visitors_column].where(rows[visitors_column].gt(0))
    area = rows["Площадь участка"]
    rows["Расход на м²"] = rows[usage_column] / area.where(area.gt(0))
    rows["Расход на посетителя"] = rows[usage_column] / visitors
    rows["₽ на посетителя"] = rows[cost_column] / visitors
    label = labels[metric]
    show_monthly_trend(rows.rename(columns={metric: label}), label,
                       "За выбранный период нет данных для этого показателя.")
