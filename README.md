Репозиторий для хранения кода проекта

## Дашборд расхода ресурсов

Streamlit запускается отдельным сервисом командой `docker compose up --build`.
Дашборд доступен на [localhost:8501](http://localhost:8501), Flask — на
[localhost:8000](http://localhost:8000). Для запуска без Docker установите
зависимости из `requirements.txt` и выполните
`python -m streamlit run src/dashboard.py --server.address=127.0.0.1`.

Для истории дашборд использует `database.list_offices` и `database.list_usage`.
Подключите модель временных рядов в `predict_usage` из `src/forecast.py`.
Она получает историю выбранного отделения, ресурс и даты начала и конца
прогноза включительно. Верните последовательность `ForecastPoint(day, amount)`
с одним значением на дату в тех же единицах, что и фактический расход.