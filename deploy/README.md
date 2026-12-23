# Развёртывание на Linux

Шаблоны рассчитаны на systemd и Caddy. Разместите проект с виртуальным окружением в `/opt/hairdresser`, установите зависимости из `requirements.txt` и создайте системного пользователя и группу `hairdresser`.

Создайте `/etc/hairdresser.env` с правами `0600` и владельцем root. Укажите `TOKEN` и `ADMINS` из текущей конфигурации, затем добавьте:

```dotenv
SALON_DB_PATH=/var/lib/hairdresser/hair_salon_bot.sqlite3
SALON_TIMEZONE=Europe/Chisinau
```

## Перенос существующих записей

1. До обновления рабочего checkout сохраните базу вне репозитория. В этой версии файл базы исключён из Git, поэтому обновление checkout может удалить прежний отслеживаемый файл. Остановите запись в старую базу на время переноса. Создайте согласованную копию командой `python deploy/backup_database.py /путь/к/старой.sqlite3 migration.sqlite3`. Скрипт проверяет целостность копии и отказывается перезаписывать существующий файл.
   Перед переносом можно выполнить read-only проверку без запуска приложения: `python deploy/check_database.py /путь/к/старой.sqlite3`.
2. Создайте каталог `/var/lib/hairdresser` с правами `0700` и владельцем `hairdresser`. Поместите проверенную копию по адресу `SALON_DB_PATH` с правами `0600` и тем же владельцем. При первом запуске SQLite добавит уникальный индекс на активные записи. Если найдены дубли, запуск остановится и укажет первый конфликт для ручного разрешения.
3. Остановите старый экземпляр Telegram polling перед запуском нового.

## Запуск

Скопируйте файлы `hairdresser-*.service` и `hairdresser-backup.timer` в `/etc/systemd/system/` и активируйте службы:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now hairdresser-api.service hairdresser-bot.service
sudo systemctl start hairdresser-backup.service
sudo systemctl enable --now hairdresser-backup.timer
curl --fail http://127.0.0.1:8000/api/salon
sudo -u hairdresser /opt/hairdresser/.venv/bin/python /opt/hairdresser/deploy/check_database.py /var/lib/hairdresser/hair_salon_bot.sqlite3
sudo journalctl -u hairdresser-api -u hairdresser-bot -u hairdresser-backup
```

Укажите собственный домен вместо `salon.example.com` в `Caddyfile`, направьте DNS на сервер и загрузите конфигурацию в Caddy. После проверки HTTPS обновите адрес Mini App у BotFather и проверьте сценарии клиента и администратора с тестовыми аккаунтами.

## Резервные копии

Таймер сохраняет проверенные снимки в `/var/lib/hairdresser-backups` и удаляет файлы старше 30 дней. Для коммерческой эксплуатации настройте копирование в отдельное защищённое хранилище. Для проверки восстановления скопируйте один снимок в новый файл, задайте путь через `SALON_DB_PATH` у отдельного тестового API и проверьте расписание. Для восстановления рабочей базы остановите обе службы, сохраните текущую базу отдельным снимком и установите проверенную копию с правами и владельцем, указанными выше.

При перезапуске просроченные напоминания о будущих записях попадают в следующую проверку. Если процесс остановится между ответом Telegram и записью результата в SQLite, это напоминание может прийти повторно.
