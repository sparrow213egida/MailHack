# Архитектура и разработка

| Сервис | Назначение |
|---|---|
| `gateway` | Nginx публикует порт 8000 и проверяет сессию перед проксированием запросов и WebSocket к Streamlit |
| `web` | Flask под Waitress обслуживает вход, каталог, задачи, показания и API |
| `dashboard` | Streamlit и Plotly строят статистику и прогнозы в пределах прав пользователя |

Flask пишет в `/app/instance/post_offices.sqlite3` в томе `postal_data`. Streamlit подключает тот же том только для чтения. Flask обновляет схему при старте.

| Модуль | Назначение |
|---|---|
| `src/app.py`, `src/routes.py` | Фабрика Flask и маршруты |
| `src/auth.py`, `src/access.py`, `src/permissions.py` | Вход, область доступа, назначения и задачи |
| `src/office_cards.py`, `src/catalog_admin.py` | Карточки и удаление позиций справочника |
| `src/meters.py`, `src/meter_data.py`, `src/meter_files.py` | Журнал, история, импорт, выгрузка и API |
| `src/analytics_data.py`, `src/analytics_import.py` | Подготовка месячных данных и загрузка CSV |
| `src/dashboard.py`, `src/dashboard_series.py` | Статистика, прогнозы и временные ряды |
| `src/web/templates/`, `src/web/static/` | HTML, CSS и JavaScript |

Для тестов в локальном Python-окружении выполните из корня:

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Тесты используют временную SQLite и не требуют запущенного Docker.
