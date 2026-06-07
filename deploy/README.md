# Деплой бота логистики на сервер Selectel

Сервер: **161.104.45.9** (Ubuntu 24.04, Москва ru-2c, 2 vCPU / 2 ГБ / 40 ГБ).
Приложение живёт в **/opt/logistics-bot**, работает под пользователем **botuser**,
управляется через **systemd** (автозапуск + автоперезапуск).

## Структура на сервере

```
/opt/logistics-bot/
├── scripts/          # bot.py, reconcile.py, ...
├── data/             # drivers.json, bot-config.json, known_chats.json, itineraries/
├── .venv/            # виртуальное окружение Python
├── credentials.md    # секреты (права 600, только botuser)
└── bot.env           # env-переменные для systemd (BOT_OWNER_ID, CREDENTIALS_FILE)
```

## bot.env (на сервере, права 600)

```
BOT_OWNER_ID=63762206
CREDENTIALS_FILE=/opt/logistics-bot/credentials.md
```

## Шпаргалка по управлению (выполнять на сервере от root)

| Действие | Команда |
|---|---|
| Статус бота | `systemctl status logistics-bot` |
| Смотреть логи в реальном времени | `journalctl -u logistics-bot -f` |
| Последние 100 строк лога | `journalctl -u logistics-bot -n 100` |
| Перезапустить бот | `systemctl restart logistics-bot` |
| Остановить бот | `systemctl stop logistics-bot` |
| Запустить бот | `systemctl start logistics-bot` |
| Включить автозапуск | `systemctl enable logistics-bot` |

## Обновление кода (с Mac разработчика)

```bash
# с Mac, из папки проекта:
rsync -avz -e "ssh -i ~/.ssh/logistics_bot_selectel" \
    scripts/ root@161.104.45.9:/opt/logistics-bot/scripts/
ssh -i ~/.ssh/logistics_bot_selectel root@161.104.45.9 \
    "systemctl restart logistics-bot"
```

## Если сервер перезагрузили / выключали

Ничего делать не нужно — systemd поднимет бот автоматически при старте ОС
(`systemctl enable logistics-bot` это обеспечивает).

## Перезагрузка сервера из панели Selectel

VDS-серверы → сервер «Bots» → меню (⋮) → «Перезагрузить».
После загрузки бот стартует сам через ~30 секунд.
