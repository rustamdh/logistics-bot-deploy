#!/usr/bin/env python3
"""
bot.py — Telegram-бот «План vs Факт» для логистики 3Dplitka.

Безопасный старт: ПАССИВНЫЙ режим по умолчанию — бот только слушает и
логирует свои выводы, в Telegram ничего не пишет (кроме служебных команд
в личке владельца). Активные ответы водителям/в сводку — по флагу --active.

Использование:
    # Пассивный режим (слушаем, разбираем, логируем):
    python scripts/bot.py

    # Активный режим (бот будет писать в чаты — НЕ запускать без проверки):
    python scripts/bot.py --active

    # Указать собственника (Telegram user_id) для служебных команд:
    BOT_OWNER_ID=123456789 python scripts/bot.py

Конфигурация:
    Токен берётся из credentials.md (секция «Telegram — logistics_bot»),
    либо из переменной окружения LOGISTICS_BOT_TOKEN.

Активный режим (Этап 2):
    Бот пишет live-уведомления в чат «Сводка-доставки» о notable событиях
    (расхождения, бой, не доставлен, отказ). Водителям ничего не пишет.
    Для активного режима нужен LOGISTICS_SUMMARY_CHAT_ID (env var или
    параметр в data/bot-config.json).

Команды владельца (в личке для BOT_OWNER_ID):
    /ping          — проверка жив ли бот
    /status        — последние 10 событий из лога
    /chats         — список chat_id, в которых видел сообщения
    /whoami        — твой user_id и chat_id

Команды в чате-сводки (для всех участников):
    /daily [YYYY-MM-DD]      — полная сводка по дню (по умолчанию сегодня)
    /driver <id|name>        — статистика по конкретному водителю за сегодня

Логи:
    logs/bot-events-YYYY-MM-DD.jsonl  — структурированные события
    logs/bot.log                       — обычный лог библиотеки
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from telegram import Update
from telegram.constants import ChatType
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# Импорт парсера/сверки из того же каталога
sys.path.insert(0, str(Path(__file__).resolve().parent))
from reconcile import (  # noqa: E402
    parse_message,
    reconcile_with_plan,
    load_plan,
    load_drivers,
    format_human,
    ParsedEvent,
    ReconciliationResult,
)

# ───────── Пути ─────────

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"
CHATS_FILE = ROOT / "data" / "known_chats.json"
CONFIG_FILE = ROOT / "data" / "bot-config.json"
# Путь к credentials.md настраивается через env (на сервере другой путь).
CREDS_FILE = Path(os.environ.get(
    "CREDENTIALS_FILE",
    "/Users/rustamdh/Documents/Claude-code/credentials.md",
))
LOGS.mkdir(parents=True, exist_ok=True)


def load_summary_chat_id() -> Optional[int]:
    """Достать chat_id чата-сводки. Сначала env var, потом config-файл."""
    env = os.environ.get("LOGISTICS_SUMMARY_CHAT_ID")
    if env:
        try:
            return int(env)
        except ValueError:
            return None
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            v = data.get("summary_chat_id")
            return int(v) if v is not None else None
        except Exception:
            return None
    return None


# Вердикты, которые требуют внимания (попадают в чат-сводки в активном режиме)
# format_mismatch НЕ попадает сюда — это идёт к ВОДИТЕЛЮ (когда включён --teach)
NOTABLE_VERDICTS = {"diff_amount", "extra_payment", "missing_amount", "not_in_plan"}
# Новые kind'ы из v4 — всегда сигнал в сводки (даже если verdict=informational)
NOTABLE_KINDS = {
    "defect", "not_delivered", "return",
}

VERDICT_ICON = {
    "ok": "✅",
    "diff_amount": "⚠️", "extra_payment": "⚠️",
    "missing_amount": "❌", "not_in_plan": "❓",
    "format_mismatch": "📝",
    "informational": "ℹ️",
}


def is_notable(event: ParsedEvent, result: ReconciliationResult) -> bool:
    if result.verdict in NOTABLE_VERDICTS:
        return True
    if event.kind in NOTABLE_KINDS:
        return True
    return False


def format_summary_line(event: ParsedEvent, result: ReconciliationResult, chat_title: str) -> str:
    """Короткая строка-уведомление в чат-сводки. Без лишнего."""
    icon = VERDICT_ICON.get(result.verdict, "•")
    driver = result.plan_driver_name or chat_title or "?"
    # Сокращаем имя водителя до фамилии
    driver_short = driver.split()[0] if driver else "?"

    parts = [f"{icon} {driver_short}"]
    if event.order:
        parts.append(f"Заказ {event.order}")

    # Финансовая часть, если есть
    if event.amount is not None and result.plan_payment is not None:
        if result.delta is not None and abs(float(result.delta)) > 1:
            sign = "+" if result.delta > 0 else ""
            parts.append(f"план {result.plan_payment} ₽, факт {event.amount} ₽ ({sign}{result.delta} ₽)")
        else:
            parts.append(f"{event.amount} ₽")
    elif result.plan_payment is not None and event.kind == "bare_order" and result.verdict == "missing_amount":
        parts.append(f"в плане {result.plan_payment} ₽, факт не подтверждён")

    # Тип события (по v4 kind'ам)
    kind_label = {
        "defect": "🔨 бой",
        "not_delivered": "❌ не доставлен",
        "return": "↩️ возврат",
        "tc_handover": "📦 в ТК",
        "delivered_prepaid": "✅ предоплата",
        "departure": "🚗 выехал",
    }.get(event.kind)
    if kind_label:
        parts.append(kind_label)
    if event.defect_qty:
        parts.append(f"({event.defect_qty} плит)")
    if event.reason:
        parts.append(f"причина: {event.reason[:60]}")

    line = " · ".join(parts)
    # Короткое объяснение под основной строкой
    return f"{line}\n   {result.explanation[:150]}"

# ───────── Логирование ─────────

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
logging.basicConfig(
    level=logging.INFO,
    format=LOG_FORMAT,
    handlers=[
        logging.FileHandler(LOGS / "bot.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
# Понижаем шум от библиотек
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.INFO)

log = logging.getLogger("logistics_bot")


def event_log_path() -> Path:
    return LOGS / f"bot-events-{datetime.now().strftime('%Y-%m-%d')}.jsonl"


def write_event(event: dict) -> None:
    """Дописать одно структурированное событие в jsonl."""
    event = {"ts": datetime.now(timezone.utc).isoformat(), **event}
    with open(event_log_path(), "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


# ───────── Токен ─────────

def load_token() -> str:
    """Достать токен бота из env или credentials.md."""
    token = os.environ.get("LOGISTICS_BOT_TOKEN")
    if token:
        return token

    if not CREDS_FILE.exists():
        sys.exit("ERROR: credentials.md не найден и LOGISTICS_BOT_TOKEN не задан")

    text = CREDS_FILE.read_text(encoding="utf-8")
    # Ищем секцию logistics_bot
    m = re.search(
        r"##\s*Telegram\s*[—\-]\s*logistics[_\-]?bot.*?(?=\n##\s|\Z)",
        text,
        re.S | re.I,
    )
    if not m:
        sys.exit(
            "ERROR: в credentials.md не найдена секция «Telegram — logistics_bot».\n"
            "Добавьте её, или задайте переменную LOGISTICS_BOT_TOKEN."
        )
    section = m.group(0)
    token_m = re.search(r"(\d{7,12}:[A-Za-z0-9_\-]{30,})", section)
    if not token_m:
        sys.exit("ERROR: токен не распознан в секции logistics_bot")
    return token_m.group(1)


# ───────── Состояние ─────────

class BotState:
    """Простое состояние в памяти. Для прод — потом перевести на SQLite."""

    def __init__(self):
        self.plan_cache: dict[str, dict] = {}
        self.drivers: dict[int, str] = load_drivers()
        self.known_chats: dict[str, dict] = self._load_known_chats()

    def _load_known_chats(self) -> dict[str, dict]:
        if CHATS_FILE.exists():
            return json.loads(CHATS_FILE.read_text(encoding="utf-8"))
        return {}

    def remember_chat(self, chat) -> None:
        cid = str(chat.id)
        rec = {
            "id": chat.id,
            "type": chat.type,
            "title": chat.title or "",
            "first_seen": self.known_chats.get(cid, {}).get(
                "first_seen", datetime.now(timezone.utc).isoformat()
            ),
            "last_seen": datetime.now(timezone.utc).isoformat(),
        }
        self.known_chats[cid] = rec
        CHATS_FILE.parent.mkdir(parents=True, exist_ok=True)
        CHATS_FILE.write_text(
            json.dumps(self.known_chats, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def get_plan(self, date: str) -> dict:
        """Кэшированная загрузка плана."""
        if date not in self.plan_cache:
            self.plan_cache[date] = load_plan(date)
        return self.plan_cache[date]


# ───────── Обработчики ─────────

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Главный обработчик текстовых сообщений в группах."""
    msg = update.message
    if not msg or not msg.text:
        return

    state: BotState = context.application.bot_data["state"]
    active: bool = context.application.bot_data["active"]

    state.remember_chat(msg.chat)

    # Логируем сырое сообщение всегда
    base = {
        "chat_id": msg.chat.id,
        "chat_title": msg.chat.title or "",
        "chat_type": str(msg.chat.type),
        "from_user_id": msg.from_user.id if msg.from_user else None,
        "from_user": (msg.from_user.full_name if msg.from_user else None),
        "message_id": msg.message_id,
        "text": msg.text,
    }

    # Парсим — теперь СПИСОК событий (одно сообщение может содержать несколько заказов)
    events = parse_message(msg.text)

    # Если все события — unknown/chitchat, не дёргаем API
    if all(e.kind in ("unknown", "chitchat") for e in events):
        write_event({
            "kind": "raw",
            "parsed": [e.to_dict() for e in events],
            **base,
        })
        kinds = ",".join(e.kind for e in events)
        log.info(f"[{msg.chat.title or msg.chat.id}] [{kinds}] {msg.text[:60]!r}")
        return

    # Есть содержательное событие — сверяем с планом.
    # ВАЖНО: водители могут писать отчёты с задержкой (вчерашний заказ — сегодня утром).
    # Поэтому ищем заказ в плане в окне [сегодня, сегодня-3 дня].
    from datetime import timedelta as _td
    today = datetime.now().date()
    LATE_WINDOW_DAYS = 3
    candidate_dates = [(today - _td(days=i)).isoformat() for i in range(0, LATE_WINDOW_DAYS + 1)]

    results = []
    for ev in events:
        result = None
        if ev.order is None:
            # события без order сверяем с планом на сегодня (для departure etc.)
            plan = state.get_plan(today.isoformat())
            result = reconcile_with_plan(ev, plan, state.drivers)
        else:
            # ищем заказ в плане по дням от сегодня назад
            for d in candidate_dates:
                try:
                    plan = state.get_plan(d)
                except Exception:
                    continue
                r = reconcile_with_plan(ev, plan, state.drivers)
                if r.verdict != "not_in_plan":
                    # нашли заказ — фиксируем в каком плане (полезно для логов)
                    r.explanation = (
                        f"[план {d}]" + (" (с задержкой)" if d != today.isoformat() else "")
                        + " " + r.explanation
                    )
                    result = r
                    break
            if result is None:
                # ни в одном из последних N планов нет — действительно не в плане
                plan = state.get_plan(today.isoformat())
                result = reconcile_with_plan(ev, plan, state.drivers)
        results.append(result)

    write_event({
        "kind": "reconciled",
        "parsed": [e.to_dict() for e in events],
        "results": [r.to_dict() for r in results],
        **base,
    })

    # Лог в консоль — по каждому событию отдельной строкой
    for ev, r in zip(events, results):
        log.info(
            f"[{msg.chat.title or msg.chat.id}] "
            f"[{ev.kind}] order={ev.order} → {r.verdict}"
        )

    # ПАССИВНЫЙ режим: только лог, никаких ответов в чат
    if not active:
        return

    # АКТИВНЫЙ режим (Этап 2): live-уведомления в чат-сводки
    summary_chat_id = context.application.bot_data.get("summary_chat_id")
    if not summary_chat_id:
        log.warning("Active mode, но summary_chat_id не настроен — пропускаю отправку")
        return

    # Не отправляем уведомления из самого чата-сводки (избежать loop)
    if msg.chat.id == summary_chat_id:
        return

    # 1. Notable события → в чат-сводки (бухгалтер+логист+директор)
    notable = [(ev, r) for ev, r in zip(events, results) if is_notable(ev, r)]
    if notable:
        lines = [format_summary_line(ev, r, msg.chat.title or "") for ev, r in notable]
        text = "\n\n".join(lines)
        try:
            await context.bot.send_message(
                chat_id=summary_chat_id, text=text, disable_notification=False,
            )
            log.info(f"→ summary_chat: {len(notable)} событий")
        except Exception as e:
            log.exception(f"Не удалось отправить в чат-сводки: {e}")

    # 2. Бот-учитель: если включён --teach и есть format_mismatch → ответить водителю
    teach: bool = context.application.bot_data.get("teach", False)
    if teach:
        mismatches = [(ev, r) for ev, r in zip(events, results) if r.verdict == "format_mismatch"]
        if mismatches and msg.chat.id != summary_chat_id:  # не пишем в сам чат-сводки
            from_name = (msg.from_user.first_name if msg.from_user else "коллега") or "коллега"
            for ev, r in mismatches[:1]:  # одна подсказка на сообщение (не спамим)
                hint_text = (
                    f"{from_name}, не понял сообщение «{ev.raw_text[:60]}».\n\n"
                    f"📋 По стандарту:\n"
                    f"• Доставлен: `<номер> доставлен <сумма>` или `<номер> доставлен предоплата`\n"
                    f"• Бой: `<номер> бой <N> плитки`\n"
                    f"• Не доставлен: `<номер> не доставлен <причина>`\n"
                    f"• Возврат: `<номер> возврат <причина>`\n"
                    f"• В ТК: `<номер> в тк`\n"
                    f"• Выезд: `выехал HH:MM`"
                )
                try:
                    await context.bot.send_message(
                        chat_id=msg.chat.id,
                        text=hint_text,
                        reply_to_message_id=msg.message_id,
                        parse_mode="Markdown",
                    )
                    log.info(f"→ TEACH к {msg.chat.title}: подсказка по mismatch")
                except Exception as e:
                    log.exception(f"Не удалось отправить teach-подсказку: {e}")


# ───────── Служебные команды (только для владельца в личке) ─────────

def is_owner_pm(update: Update, owner_id: Optional[int]) -> bool:
    if not update.message or not update.message.from_user:
        return False
    if update.message.chat.type != ChatType.PRIVATE:
        return False
    return owner_id is None or update.message.from_user.id == owner_id


async def cmd_ping(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    owner_id = context.application.bot_data.get("owner_id")
    if not is_owner_pm(update, owner_id):
        return
    active = context.application.bot_data["active"]
    mode = "ACTIVE 🔥" if active else "PASSIVE (только слушает)"
    await update.message.reply_text(f"pong\nрежим: {mode}\nя жив, {datetime.now().strftime('%H:%M:%S')}")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    owner_id = context.application.bot_data.get("owner_id")
    if not is_owner_pm(update, owner_id):
        return
    path = event_log_path()
    if not path.exists():
        await update.message.reply_text("событий за сегодня пока нет")
        return
    lines = path.read_text(encoding="utf-8").splitlines()[-10:]
    summary = []
    for line in lines:
        try:
            ev = json.loads(line)
            chat = ev.get("chat_title") or ev.get("chat_id")
            k = ev.get("kind")
            text = (ev.get("text") or "")[:50]
            extra = ""
            if "result" in ev:
                extra = f" → {ev['result'].get('verdict')}"
            summary.append(f"[{chat}] {k} «{text}»{extra}")
        except Exception:
            summary.append(f"(bad line) {line[:80]}")
    await update.message.reply_text("Последние 10 событий:\n\n" + "\n".join(summary))


async def cmd_chats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    owner_id = context.application.bot_data.get("owner_id")
    if not is_owner_pm(update, owner_id):
        return
    state: BotState = context.application.bot_data["state"]
    if not state.known_chats:
        await update.message.reply_text("пока не видел ни одного чата — добавь меня куда-нибудь")
        return
    lines = []
    for cid, info in state.known_chats.items():
        lines.append(
            f"{info.get('type'):<10} id={cid:<15} «{info.get('title') or '(личка)'}»"
        )
    await update.message.reply_text(
        f"Видел {len(state.known_chats)} чатов:\n\n" + "\n".join(lines)
    )


async def cmd_whoami(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Полезная команда: бот пишет твой user_id, чтобы вписать в BOT_OWNER_ID."""
    u = update.message.from_user
    await update.message.reply_text(
        f"Ты: user_id={u.id}, имя={u.full_name}, username=@{u.username or '?'}\n"
        f"chat_id здесь = {update.message.chat.id} (тип: {update.message.chat.type})"
    )


# ───────── Команды чата-сводки (доступны всем участникам этого чата) ─────────

def _aggregate_day(target_date: str) -> dict:
    """Собрать сводку событий за день из jsonl-логов."""
    log_path = LOGS / f"bot-events-{target_date}.jsonl"
    if not log_path.exists():
        return {"date": target_date, "total": 0, "by_chat": {}, "by_verdict": {}, "notable": []}

    by_chat: dict[str, dict] = {}
    by_verdict: dict[str, int] = {}
    notable_list: list[dict] = []

    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("kind") not in ("reconciled", "raw"):
            continue
        chat_title = ev.get("chat_title") or f"id={ev.get('chat_id')}"
        bc = by_chat.setdefault(chat_title, {"total_messages": 0, "verdicts": {}})
        bc["total_messages"] += 1
        results = ev.get("results") or []
        if not results and "result" in ev:  # старый формат с одиночным result
            results = [ev["result"]]
        for r in results:
            v = r.get("verdict", "?")
            by_verdict[v] = by_verdict.get(v, 0) + 1
            bc["verdicts"][v] = bc["verdicts"].get(v, 0) + 1
            if v in NOTABLE_VERDICTS or (r.get("event") or {}).get("kind") in NOTABLE_KINDS:
                notable_list.append({
                    "chat": chat_title,
                    "verdict": v,
                    "event": r.get("event") or {},
                    "explanation": r.get("explanation", ""),
                    "driver": r.get("plan_driver_name"),
                })
    return {
        "date": target_date,
        "total": sum(bc["total_messages"] for bc in by_chat.values()),
        "by_chat": by_chat,
        "by_verdict": by_verdict,
        "notable": notable_list,
    }


async def cmd_daily(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Полная сводка по дню. /daily [YYYY-MM-DD]"""
    args = (context.args or [])
    target_date = args[0] if args else datetime.now().strftime("%Y-%m-%d")
    agg = _aggregate_day(target_date)

    if agg["total"] == 0:
        await update.message.reply_text(f"📊 За {target_date}: событий не зафиксировано.")
        return

    lines = [f"📊 *Сводка за {target_date}*", ""]
    lines.append(f"Всего сообщений с разбором: *{agg['total']}*")
    lines.append("")
    lines.append("*По вердиктам:*")
    for v in ("ok", "ok_prepaid", "extra_payment", "diff_amount", "missing_amount", "not_in_plan", "informational"):
        n = agg["by_verdict"].get(v, 0)
        if n:
            icon = VERDICT_ICON.get(v, "•")
            lines.append(f"  {icon} {v}: {n}")
    lines.append("")
    lines.append("*По чатам:*")
    for chat, info in sorted(agg["by_chat"].items()):
        v_str = ", ".join(f"{k}:{n}" for k, n in info["verdicts"].items())
        lines.append(f"  • {chat}: {info['total_messages']} сообщ. ({v_str})")
    if agg["notable"]:
        lines.append("")
        lines.append(f"*Требует внимания ({len(agg['notable'])}):*")
        for n in agg["notable"][:20]:
            ev = n["event"]
            icon = VERDICT_ICON.get(n["verdict"], "•")
            drv = (n["driver"] or n["chat"]).split()[0]
            order = ev.get("order")
            lines.append(f"  {icon} {drv} · {('Заказ '+str(order)) if order else ev.get('kind')} · {n['explanation'][:80]}")
        if len(agg["notable"]) > 20:
            lines.append(f"  ... и ещё {len(agg['notable']) - 20}")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_driver(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Сводка по одному водителю. /driver <id|часть_имени>"""
    args = context.args or []
    if not args:
        await update.message.reply_text("Использование: /driver <id> или /driver <часть_имени>\nНапример: /driver 11 или /driver Грушнин")
        return
    query = " ".join(args).strip().lower()

    state: BotState = context.application.bot_data["state"]
    # Найти водителя
    matches = []
    for did, name in state.drivers.items():
        if str(did) == query or query in (name or "").lower():
            matches.append((did, name))
    if not matches:
        await update.message.reply_text(f"Водитель «{query}» не найден")
        return

    today = datetime.now().strftime("%Y-%m-%d")
    agg = _aggregate_day(today)

    lines = [f"🧑 *Водители найдены ({len(matches)}):*"]
    for did, name in matches[:5]:
        # Считаем сколько событий по этому водителю в сегодняшних notable
        my_events = [n for n in agg["notable"] if n["driver"] == name]
        lines.append(f"\n*{name}* (id={did})")
        if my_events:
            lines.append(f"  Notable событий сегодня: {len(my_events)}")
            for ev in my_events[:5]:
                icon = VERDICT_ICON.get(ev["verdict"], "•")
                lines.append(f"  {icon} {ev['explanation'][:90]}")
        else:
            lines.append("  Notable событий сегодня нет (либо всё в норме, либо ещё не отчитался)")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_save_summary_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Сохранить chat_id текущего чата как summary chat. /save_summary_chat (только владелец)"""
    owner_id = context.application.bot_data.get("owner_id")
    if owner_id and update.message.from_user.id != owner_id:
        await update.message.reply_text("Эту команду может вызвать только владелец бота.")
        return
    chat_id = update.message.chat.id
    chat_title = update.message.chat.title or "(личка)"
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    cfg = {}
    if CONFIG_FILE.exists():
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    cfg["summary_chat_id"] = chat_id
    cfg["summary_chat_title"] = chat_title
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    # Сразу применяем
    context.application.bot_data["summary_chat_id"] = chat_id
    await update.message.reply_text(
        f"✅ Чат «{chat_title}» (id={chat_id}) сохранён как чат-сводки.\n"
        f"При активном режиме все notable события будут приходить сюда."
    )
    log.info(f"Summary chat saved: {chat_id} «{chat_title}»")


# ───────── main ─────────

def main():
    parser = argparse.ArgumentParser(description="Telegram-бот «План vs Факт»")
    parser.add_argument(
        "--active",
        action="store_true",
        help="АКТИВНЫЙ режим (бот пишет в чат-сводки). По умолчанию — пассивный.",
    )
    parser.add_argument(
        "--teach",
        action="store_true",
        help="БОТ-УЧИТЕЛЬ (отвечает водителю с подсказкой формата при mismatch). "
             "Требует --active. По умолчанию — выключено.",
    )
    args = parser.parse_args()

    token = load_token()
    owner_id = os.environ.get("BOT_OWNER_ID")
    owner_id = int(owner_id) if owner_id else None

    app = Application.builder().token(token).build()
    app.bot_data["active"] = args.active
    app.bot_data["teach"] = args.teach
    app.bot_data["owner_id"] = owner_id
    app.bot_data["state"] = BotState()
    app.bot_data["summary_chat_id"] = load_summary_chat_id()

    # Личные служебные команды
    app.add_handler(CommandHandler("ping", cmd_ping, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("status", cmd_status, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("chats", cmd_chats, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("whoami", cmd_whoami))  # в любом чате (используется для интроспекции)

    # Команды для чата-сводки (доступны в группах тоже)
    app.add_handler(CommandHandler("daily", cmd_daily))
    app.add_handler(CommandHandler("driver", cmd_driver))
    app.add_handler(CommandHandler("save_summary_chat", cmd_save_summary_chat))

    # Все текстовые сообщения (включая в группах)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    if args.active and args.teach:
        mode = "АКТИВНЫЙ + БОТ-УЧИТЕЛЬ 🎓"
    elif args.active:
        mode = "АКТИВНЫЙ (сводки) ⚠️"
    else:
        mode = "пассивный (только слушаю)"
    summary_id = app.bot_data.get("summary_chat_id")
    log.info(f"=== logistics_bot стартует, режим: {mode} ===")
    log.info(f"owner_id={owner_id} (None = команды работают для всех)")
    log.info(f"summary_chat_id={summary_id} ({'настроен' if summary_id else 'НЕ настроен — активный режим без получателя'})")
    log.info(f"события → {event_log_path()}")
    log.info("останов: Ctrl+C")

    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
