# API показаний

Один запрос отдаёт текущие записи одного отделения. Для нескольких отделений выполните запрос по каждому ID. Архивные и отдельные месячные записи дашборда исключены из ответа.

## Включение

В `.env` рядом с `compose.yaml` задайте случайный `METER_API_KEY` длиной от 32 символов и `METER_API_OFFICES` с ID через запятую. Ключ можно сгенерировать командой `python -c "import secrets; print(secrets.token_hex(32))"`.

```ini
METER_API_KEY=подставьте_сгенерированный_ключ
METER_API_OFFICES=OFF-0001,OFF-0002
```

Список `*` разрешает все отделения. Для внешнего доступа используйте HTTPS. Примените настройки через `docker compose up -d --force-recreate web`.

## Запрос и ответ

```powershell
$key = Read-Host "METER_API_KEY"
curl.exe -i -H "Authorization: Bearer $key" "http://localhost:8000/api/v1/offices/OFF-0001/readings?page=1"
```

```json
{
  "office_id": "OFF-0001",
  "readings": [
    {
      "meter_id": "M-001",
      "resource": "electricity",
      "kind": "reading",
      "period_start": "",
      "measured_at": "2026-11-30T08:00:00Z",
      "value": "1250.5"
    }
  ],
  "next_page": null
}
```

До 50 записей на страницу, от новых к старым. Параметр `page` по умолчанию равен 1. Для следующего запроса используйте `next_page`, пока оно содержит число. `value` — строка для сохранения точности. См. [формат журнала](data.md#журнал-показаний).

| HTTP | Код ответа |
|---|---|
| 200 | Успех, даже если массив записей пуст |
| 400 | `invalid_page` |
| 401 | `invalid_api_key` — ключ отсутствует или неверен |
| 403 | `office_out_of_scope` — отделение вне области ключа |
| 404 | `office_not_found` — отделение отсутствует |
| 503 | `meter_api_disabled` — ключ или список отделений не настроены |
