#!/usr/bin/env bash
# go.sh — интерактивная установка бота. Спрашивает только 2 секрета,
# остальное (не секретное) уже зашито. Запуск: bash /opt/src/deploy/go.sh
set -e

echo "=================================================="
echo " Установка бота логистики 3Dplitka"
echo "=================================================="
echo ""
echo "Введи два значения (видны на экране — проверь правильность):"
echo ""
read -rp "1) BOT_TOKEN (токен Telegram-бота): " BOT_TOKEN
read -rp "2) API_PASS (пароль 1c_access для маршрутов): " API_PASS
echo ""

# Не секретные параметры — зашиты
export BOT_TOKEN
export API_PASS
export API_USER="1c_access"
export SUMMARY_CHAT="-498683392"
export OWNER="63762206"

DIR="$(cd "$(dirname "$0")" && pwd)"
bash "$DIR/install.sh"
