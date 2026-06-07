#!/usr/bin/env bash
# setup_server.sh — первичная настройка Ubuntu 24.04 для бота логистики 3Dplitka.
# Запускать на СЕРВЕРЕ от root: bash setup_server.sh
set -euo pipefail

echo "=== 1. Обновление системы ==="
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get upgrade -y

echo "=== 2. Установка пакетов (python, venv, git) ==="
apt-get install -y python3 python3-venv python3-pip git rsync ufw

echo "=== 3. Создание пользователя botuser (без root-прав) ==="
if ! id botuser >/dev/null 2>&1; then
    useradd -m -s /bin/bash botuser
    echo "   ✔ пользователь botuser создан"
else
    echo "   (botuser уже существует)"
fi

echo "=== 4. Каталог приложения /opt/logistics-bot ==="
mkdir -p /opt/logistics-bot
chown -R botuser:botuser /opt/logistics-bot

echo "=== 5. Файрвол: разрешаем только SSH (бот ходит наружу сам, входящие не нужны) ==="
ufw allow OpenSSH
ufw --force enable

echo ""
echo "=== ГОТОВО. Базовая настройка сервера завершена. ==="
echo "Дальше: скопировать код в /opt/logistics-bot, создать venv, поставить зависимости,"
echo "положить bot.env и credentials.md, включить systemd-сервис."
