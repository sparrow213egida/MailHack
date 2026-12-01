from html import escape

import pandas as pd
import streamlit as st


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


def show_dashboard_table(data, **options):
    st.dataframe(data, hide_index=True, column_config={"_index": "ID"}, **options)


def show_office_values(filtered, resources, last_month):
    latest = filtered.loc[filtered["Месяц"].eq(last_month)].iloc[0]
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
            "Ресурс": name, "Расход": usage, "Прогноз": predicted, "Оценка": status,
            "Стоимость, ₽": latest[f"Суммарная стоимость {name}"],
            "Потенциальная экономия, ₽": latest[f"{name} - потенциальная экономия, ₽"],
        })

    st.subheader(f"Показатели отделения за {last_month:%m.%Y}")
    show_zero = st.checkbox("Показывать ресурсы и месяцы с нулевым расходом")
    snapshot_data = pd.DataFrame(snapshot)
    if not show_zero:
        snapshot_data = snapshot_data.loc[~snapshot_data["Расход"].eq(0)]
    show_dashboard_table(snapshot_data)
    st.subheader("Расход и стоимость по месяцам")
    resource = st.selectbox("Ресурс", list(resources))
    usage_column = resources[resource]["usage"]
    cost_column = f"Суммарная стоимость {resource}"
    visitors_column = "Кол-во посетителей"
    rows = filtered.loc[filtered[usage_column].notna(),
                        ["Месяц", usage_column, cost_column, visitors_column]].copy()
    if rows.empty:
        st.info("За выбранный период по этому ресурсу нет замеров.")
        return
    if not show_zero:
        rows = rows.loc[rows[usage_column].ne(0)]
        if rows.empty:
            st.info("Все замеры по этому ресурсу за выбранный период равны нулю.")
            return
    rows = rows.sort_values("Месяц", ascending=False)
    rows["Месяц"] = rows["Месяц"].dt.strftime("%m.%Y")
    visitors = rows[visitors_column]
    cost_per_visitor = rows[cost_column] / visitors.where(visitors.gt(0))
    rows["₽ на посетителя"] = cost_per_visitor.map(lambda value: "—" if pd.isna(value) else f"{value:.2f}")
    show_dashboard_table(rows.rename(columns={
        usage_column: "Расход", cost_column: "Стоимость, ₽", visitors_column: "Посетители",
    }))
    st.caption("Показатель на посетителя не рассчитывается, если число посетителей за месяц равно нулю или неизвестно.")
