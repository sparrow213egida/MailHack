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
| `src/accounts/` | Вход, область доступа и назначение ролей |
| `src/catalog/` | Карточки, фильтры и удаление позиций справочника |
| `src/tasks/` | Журнал, правила повторения и календарь отделения |
| `src/metering/` | Показания, история, импорт, выгрузка и API |
| `src/analytics/` | Подготовка месячных данных, загрузка CSV и расчёты для дашборда |
| `src/dashboard.py` | Точка входа Streamlit |
| `src/database.py`, `src/models.py` | Схема SQLite и общие модели |
| `src/web/templates/`, `src/web/static/` | HTML, CSS и JavaScript |

Для тестов в локальном Python-окружении выполните из корня:

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Тесты используют временную SQLite и не требуют запущенного Docker.
