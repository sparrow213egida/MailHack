# Запуск и обслуживание

Запустите Docker Desktop с Linux-контейнерами. В терминале из корня репозитория выполните:

```powershell
docker compose up -d --build
docker compose ps
```

Откройте [личный кабинет](http://localhost:8000/). Для первого запуска зарегистрируйте аккаунт администратора, затем выполните с его точным логином:

```powershell
docker compose exec web flask --app app bootstrap-admin LOGIN
```

Дальнейшие назначения выполняются через кабинет. Подробнее в [описании ролей](usage.md).

Локальные параметры хранятся в `.env` рядом с `compose.yaml`. Этот файл исключён из Git. За внешним HTTPS-прокси можно задать `AUTH_COOKIE_SECURE=1`. Настройки интеграции описаны в [разделе API](api.md).

Для изменений Flask и шаблонов используйте `docker compose up -d --build web`, для изменений аналитики — `docker compose up -d --build dashboard`. При обновлении обоих компонентов выполните `docker compose up -d --build`.

SQLite находится в томе `postal_data`. Пересборка и `docker compose stop` сохраняют данные. Команда `docker compose down -v` удаляет том вместе с данными.

При сбое проверьте `docker compose ps` и `docker compose logs --tail 80 web dashboard gateway`. Исправный Flask отвечает `204` по пути `/healthz`. Для синтетического источника нужен [CSV или внешний SQL-источник](data.md#источники-дашборда).
