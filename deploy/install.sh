#!/usr/bin/env bash
# install.sh — разворачивает бота логистики на сервере Ubuntu 24.04.
# Запускать из каталога проекта на сервере:
#   BOT_TOKEN='...' API_USER='1c_access' API_PASS='...' \
#   SUMMARY_CHAT='-498683392' OWNER='63762206' bash deploy/install.sh
set -euo pipefail

APP=/opt/logistics-bot
SRC="$(cd "$(dirname "$0")/.." && pwd)"

echo "=== 1/7. Системные пакеты ==="
export DEBIAN_FRONTEND=noninteractive
apt-get update -y -qq
apt-get install -y -qq python3 python3-venv python3-pip rsync

echo "=== 2/7. Копирование кода в $APP ==="
mkdir -p "$APP"
rsync -a --delete \
    --exclude .venv --exclude logs --exclude .git \
    --exclude data/itineraries --exclude data/telegram-analysis \
    "$SRC"/ "$APP"/
mkdir -p "$APP/logs" "$APP/data/itineraries"

echo "=== 3/7. Виртуальное окружение + зависимости ==="
cd "$APP"
python3 -m venv .venv
./.venv/bin/pip install --quiet --upgrade pip
./.venv/bin/pip install --quiet -r requirements.txt

echo "=== 4/7. credentials.md (секреты, права 600) ==="
cat > "$APP/credentials.md" <<CREDS
# credentials.md (сервер)

## Telegram — logistics_bot
- Значение: ${BOT_TOKEN}

## 3Dplitka API — маршруты для 1С (1c_access)
- Логин: ${API_USER}
- Пароль: ${API_PASS}
CREDS
chmod 600 "$APP/credentials.md"

echo "=== 5/7. bot.env + bot-config.json ==="
cat > "$APP/bot.env" <<ENV
BOT_OWNER_ID=${OWNER}
CREDENTIALS_FILE=${APP}/credentials.md
ENV
chmod 600 "$APP/bot.env"
mkdir -p "$APP/data"
cat > "$APP/data/bot-config.json" <<CFG
{
  "summary_chat_id": ${SUMMARY_CHAT},
  "summary_chat_title": "3Дплитка - логистика"
}
CFG

if [ "${MTU_FIX:-0}" = "1" ]; then
  echo "=== 6/7. Постоянный MTU 1100 на eth0 (костыль для VPN-пути, Selectel) ==="
  cat > /etc/systemd/system/set-mtu.service <<MTU
[Unit]
Description=Set eth0 MTU to 1100 (VPN path workaround)
After=network.target
[Service]
Type=oneshot
ExecStart=/sbin/ip link set eth0 mtu 1100
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
MTU
  systemctl daemon-reload
  systemctl enable --now set-mtu.service
else
  echo "=== 6/7. MTU-фикс пропущен (MTU_FIX!=1) — для обычного сервера не нужен ==="
fi

echo "=== 7/7. systemd-сервис бота ==="
cp "$APP/deploy/logistics-bot.service" /etc/systemd/system/logistics-bot.service
systemctl daemon-reload
systemctl enable logistics-bot.service

echo ""
echo "=== ГОТОВО. Запуск бота: ==="
echo "  systemctl start logistics-bot"
echo "  systemctl status logistics-bot --no-pager"
echo "  journalctl -u logistics-bot -f"
