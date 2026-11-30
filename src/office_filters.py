"""Shared catalog attributes used by the office list and dashboards."""

TERRITORIES = {"город": "Город", "село": "Сельская местность"}
OFFICE_STATUSES = {"открытое": "Открытое", "закрытое": "Закрытое"}
OFFICE_FILTERS = (
    ("region", "Регион", "region", "Регион"),
    ("type", "Тип отделения", "office_type", "Тип отделения"),
    ("territory", "Территория", "territory", "Городское или сельское"),
    ("status", "Статус объекта", "status", "Открытые и закрытые"),
)
LABELS = {**TERRITORIES, **OFFICE_STATUSES}

OFFICE_CATALOG_SQL = """
    SELECT o.office, o.region, c.address, c.office_type, c.area_m2, c.floors,
           c.territory AS card_territory, c.status AS card_status,
           COALESCE(c.territory, json_extract(m.payload, '$."Городское или сельское"'), d.territory) AS territory,
           COALESCE(c.status, json_extract(m.payload, '$."Открытые и закрытые"'), d.status) AS status
    FROM access_offices o
    LEFT JOIN office_cards c ON c.office=o.office
    LEFT JOIN office_reference_traits d ON d.office=o.office
    LEFT JOIN dashboard_monthly_import m ON m.office=o.office AND m.month=(
        SELECT MAX(latest.month) FROM dashboard_monthly_import latest WHERE latest.office=o.office
    )
"""
