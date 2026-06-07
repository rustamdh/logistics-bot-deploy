#!/usr/bin/env python3
"""
reconcile.py — MVP «План vs Факт» для логистики 3Dplitka.

V4 — ЕДИНЫЙ СТАНДАРТ для всех водителей (см. docs/driver-format-standard.md).

Поддерживаемый формат:
    <НОМЕР> <ключевое_слово> [<детали>]

Ключевые слова:
    доставлен      «376589 доставлен 5400»  или  «376589 доставлен предоплата»
    бой            «376589 бой 3 плитки 60х120»
    не доставлен   «376589 не доставлен клиент в отпуске»
    возврат        «376589 возврат не понравился цвет»
    в тк           «376589 в тк»  (далее фото)
    выехал         «выехал 11:35»

Несоответствие формату → kind="format_mismatch" с подсказкой что должно быть.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, asdict
from decimal import Decimal
from pathlib import Path
from typing import Optional

import requests

# ───────── Конфигурация ─────────

BASE_URL = "https://3dplitka.ru"
# Путь к credentials.md настраивается через env (на сервере другой путь).
# Фолбэк — локальный путь на Mac разработчика.
CREDS_FILE = Path(os.environ.get(
    "CREDENTIALS_FILE",
    "/Users/rustamdh/Documents/Claude-code/credentials.md",
))
ROOT = Path(__file__).resolve().parent.parent
DRIVERS_FILE = ROOT / "data" / "drivers.json"
PLANS_CACHE = ROOT / "data" / "itineraries"

ROUNDING_TOLERANCE = Decimal("1")  # ≤1 ₽ расхождение = округление


# ───────── Загрузка кредов ─────────

def load_api_creds() -> tuple[str, str]:
    text = CREDS_FILE.read_text(encoding="utf-8")
    m = re.search(r"##\s*3Dplitka API.*?(?=\n##\s|\Z)", text, re.S)
    if not m:
        sys.exit("ERROR: '3Dplitka API' section not found in credentials.md")
    section = m.group(0)
    login_m = re.search(r"Логин:\s*(\S+)", section)
    pwd_m = re.search(r"Пароль:\s*(\S+)", section)
    if not (login_m and pwd_m):
        sys.exit("ERROR: login/password not parsed from API section")
    return login_m.group(1), pwd_m.group(1)


# ───────── Регулярки (ЕДИНЫЙ СТАНДАРТ) ─────────

ORDER = r"(?P<order>\d{6})"
AMOUNT_RAW = r"(?P<amount>\d[\d\s]{0,8})\s*(?:руб|р\.?|₽)?"

# 1) доставлен с явной суммой
RE_DELIVERED_AMOUNT = re.compile(
    rf"(?i)(?<!\d){ORDER}\s*\.?\s*доставлен\w*\s+{AMOUNT_RAW}\b"
)
# 2) доставлен предоплата (нал не брал)
RE_DELIVERED_PREPAID = re.compile(
    rf"(?i)(?<!\d){ORDER}\s*\.?\s*доставлен\w*\s+(?:предоплат\w*|по\s+предоплате)\b"
)
# 3) бой
RE_DEFECT = re.compile(
    rf"(?i)(?<!\d){ORDER}\s*\.?\s*бой\s+(?P<qty>\d+)\s*(?:плит|шт)"
)
# 4) не доставлен + причина (опц.)
RE_NOT_DELIVERED = re.compile(
    rf"(?i)(?<!\d){ORDER}\s*\.?\s*не\s+доставлен\w*(?:\s+(?P<reason>.+?))?\s*(?:\n|$)"
)
# 5) возврат + причина (опц.)
RE_RETURN = re.compile(
    rf"(?i)(?<!\d){ORDER}\s*\.?\s*возврат\b(?:\s+(?P<reason>.+?))?\s*(?:\n|$)"
)
# 6) в тк
RE_TC_HANDOVER = re.compile(
    rf"(?i)(?<!\d){ORDER}\s*\.?\s*(?:в\s+тк|сдал\s+в\s+тк|в\s+транспортн\w*)\b"
)
# 7) выехал [в] HH:MM
RE_DEPARTURE = re.compile(r"(?i)\bвыехал(?:\s+в)?\s+(?P<time>\d{1,2}[:.]\d{2})")

# Свободные реплики
RE_CHITCHAT = re.compile(
    r"(?i)^\s*(?:привет|здравствуй\w*|спасибо|хорошо|ок|ясно|понял|понятно"
    r"|добр(?:ый|ое|ой)\s+(?:день|утро|вечер)|ага|угу|плюс|хор|\+|ok\b|👍)"
)

# Голый 6-значный номер — НЕ соответствует стандарту, но регистрируем как mismatch
RE_BARE_ORDER = re.compile(rf"(?m)^\s*{ORDER}\s*\.?\s*$")
# Любой 6-значный номер в тексте — для эвристики mismatch
RE_ANY_ORDER = re.compile(rf"(?<!\d){ORDER}(?!\d)")


# ───────── Модели данных ─────────

@dataclass
class ParsedEvent:
    """Одно событие, извлечённое из сообщения водителя.
    Одно сообщение может породить несколько событий (несколько заказов)."""
    kind: str
    # Возможные kind:
    #   delivered, delivered_prepaid, defect, not_delivered, return,
    #   tc_handover, departure, chitchat,
    #   format_mismatch (есть номер заказа, но не по стандарту),
    #   unknown (нет ничего — игнорируем)
    order: Optional[int] = None
    amount: Optional[Decimal] = None
    reason: Optional[str] = None
    defect_qty: Optional[int] = None
    departure_time: Optional[str] = None
    hint: Optional[str] = None  # подсказка водителю при format_mismatch
    raw_text: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        if self.amount is not None:
            d["amount"] = float(self.amount)
        return d


@dataclass
class ReconciliationResult:
    """Результат сверки одного события с планом."""
    event: ParsedEvent
    verdict: str
    explanation: str
    plan_payment: Optional[Decimal] = None
    plan_is_cashless: Optional[bool] = None
    plan_address: Optional[str] = None
    plan_driver_id: Optional[int] = None
    plan_driver_name: Optional[str] = None
    delta: Optional[Decimal] = None

    def to_dict(self) -> dict:
        return {
            "event": self.event.to_dict(),
            "verdict": self.verdict,
            "explanation": self.explanation,
            "plan_payment": float(self.plan_payment) if self.plan_payment is not None else None,
            "plan_is_cashless": self.plan_is_cashless,
            "plan_address": self.plan_address,
            "plan_driver_id": self.plan_driver_id,
            "plan_driver_name": self.plan_driver_name,
            "delta": float(self.delta) if self.delta is not None else None,
        }


# ───────── Парсер ─────────

def _to_decimal(amount_str: str) -> Decimal:
    cleaned = re.sub(r"\s+", "", amount_str.strip())
    if not cleaned:
        return Decimal(0)
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    return Decimal(cleaned)


FORMAT_HINT = (
    "По стандарту:\n"
    "  Доставка: «<номер> доставлен <сумма>» или «<номер> доставлен предоплата»\n"
    "  Бой: «<номер> бой <N> плитки»\n"
    "  Не доставлен: «<номер> не доставлен <причина>»\n"
    "  Возврат: «<номер> возврат <причина>»\n"
    "  В ТК: «<номер> в тк»\n"
    "  Выезд: «выехал HH:MM»"
)


def parse_message(text: str) -> list[ParsedEvent]:
    """Разобрать сообщение в список событий по единому стандарту."""
    text = (text or "").strip()
    if not text:
        return [ParsedEvent(kind="unknown", raw_text=text)]

    events: list[ParsedEvent] = []
    seen_orders: set[int] = set()

    # 1) Доставлен + сумма
    for m in RE_DELIVERED_AMOUNT.finditer(text):
        o = int(m.group("order"))
        if o in seen_orders:
            continue
        seen_orders.add(o)
        events.append(ParsedEvent(
            kind="delivered", order=o,
            amount=_to_decimal(m.group("amount")),
            raw_text=text,
        ))

    # 2) Доставлен предоплата
    for m in RE_DELIVERED_PREPAID.finditer(text):
        o = int(m.group("order"))
        if o in seen_orders:
            continue
        seen_orders.add(o)
        events.append(ParsedEvent(
            kind="delivered_prepaid", order=o, amount=Decimal(0),
            raw_text=text,
        ))

    # 3) Бой
    for m in RE_DEFECT.finditer(text):
        o = int(m.group("order"))
        events.append(ParsedEvent(
            kind="defect", order=o, defect_qty=int(m.group("qty")),
            raw_text=text,
        ))
        # бой может идти В ПАРЕ с доставкой на тот же заказ — не помечаем как seen,
        # чтобы доставка тоже сохранилась если есть

    # 4) Не доставлен
    for m in RE_NOT_DELIVERED.finditer(text):
        o = int(m.group("order"))
        if o in seen_orders:
            continue
        seen_orders.add(o)
        events.append(ParsedEvent(
            kind="not_delivered", order=o,
            reason=(m.group("reason") or "").strip() or None,
            raw_text=text,
        ))

    # 5) Возврат
    for m in RE_RETURN.finditer(text):
        o = int(m.group("order"))
        if o in seen_orders:
            continue
        seen_orders.add(o)
        events.append(ParsedEvent(
            kind="return", order=o,
            reason=(m.group("reason") or "").strip() or None,
            raw_text=text,
        ))

    # 6) В ТК
    for m in RE_TC_HANDOVER.finditer(text):
        o = int(m.group("order"))
        if o in seen_orders:
            continue
        seen_orders.add(o)
        events.append(ParsedEvent(kind="tc_handover", order=o, raw_text=text))

    # 7) Выехал
    for m in RE_DEPARTURE.finditer(text):
        events.append(ParsedEvent(
            kind="departure",
            departure_time=m.group("time").replace(".", ":"),
            raw_text=text,
        ))

    if events:
        return events

    # Ничего не распознано: chitchat / format_mismatch / unknown
    if RE_CHITCHAT.match(text) and len(text) < 100:
        return [ParsedEvent(kind="chitchat", raw_text=text)]

    # Есть номер заказа, но не по стандарту → format_mismatch (бот может спросить водителя)
    if (om := RE_ANY_ORDER.search(text)):
        return [ParsedEvent(
            kind="format_mismatch",
            order=int(om.group("order")),
            hint=FORMAT_HINT,
            raw_text=text,
        )]

    return [ParsedEvent(kind="unknown", raw_text=text)]


# ───────── Работа с планом ─────────

def load_plan(date: str, *, use_cache: bool = True) -> dict:
    PLANS_CACHE.mkdir(parents=True, exist_ok=True)
    cache_file = PLANS_CACHE / f"{date}.json"
    if use_cache and cache_file.exists():
        return json.loads(cache_file.read_text(encoding="utf-8"))
    login, pwd = load_api_creds()
    url = f"{BASE_URL}/1c/itinerary/{date}/list.json"
    resp = requests.get(url, auth=(login, pwd), timeout=15)
    resp.raise_for_status()
    cache_file.write_text(resp.text, encoding="utf-8")
    return resp.json()


def load_drivers() -> dict[int, str]:
    if not DRIVERS_FILE.exists():
        return {}
    data = json.loads(DRIVERS_FILE.read_text(encoding="utf-8"))
    return {d["id"]: (d.get("name") or f"id={d['id']}") for d in data if d.get("id")}


def group_plan_by_order(plan: dict) -> dict[int, dict]:
    groups: dict[int, dict] = {}
    for c in plan.get("clients", []):
        site = c["site_order"]
        g = groups.setdefault(site, {
            "payment": Decimal(0),
            "driver_payment": Decimal(0),
            "is_cashless": None,
            "address": c["address"],
            "driver": c["driver"],
            "lines": [],
        })
        g["payment"] += Decimal(str(c["payment"]))
        g["driver_payment"] += Decimal(str(c["driver_payment"]))
        line_cashless = bool(c["is_cashless"])
        if g["is_cashless"] is None:
            g["is_cashless"] = line_cashless
        elif not line_cashless:
            g["is_cashless"] = False
        g["lines"].append(c)
    return groups


# ───────── Сверка ─────────

def reconcile_with_plan(
    event: ParsedEvent, plan: dict, drivers: dict[int, str] | None = None
) -> ReconciliationResult:
    drivers = drivers or {}

    # Не идут на сверку
    if event.kind == "unknown":
        return ReconciliationResult(event=event, verdict="informational",
            explanation="Неизвестный формат — игнорируется")
    if event.kind == "chitchat":
        return ReconciliationResult(event=event, verdict="informational",
            explanation="Свободная реплика")
    if event.kind == "departure":
        return ReconciliationResult(event=event, verdict="informational",
            explanation=f"Выехал в {event.departure_time}")
    if event.kind == "format_mismatch":
        return ReconciliationResult(event=event, verdict="format_mismatch",
            explanation=f"Не подходит под единый формат. Подсказка водителю.")

    if event.order is None:
        return ReconciliationResult(event=event, verdict="informational",
            explanation="Событие без номера заказа")

    grouped = group_plan_by_order(plan)
    group = grouped.get(event.order)

    if group is None:
        return ReconciliationResult(event=event, verdict="not_in_plan",
            explanation=f"Заказ {event.order} не найден в плане на {plan.get('date')}. Возможно довоз.")

    driver_id = group["driver"]
    driver_name = drivers.get(driver_id, f"id={driver_id}")
    plan_payment = group["payment"]
    plan_is_cashless = group["is_cashless"]
    base = dict(
        plan_payment=plan_payment, plan_is_cashless=plan_is_cashless,
        plan_address=group["address"],
        plan_driver_id=driver_id, plan_driver_name=driver_name,
    )

    if event.kind == "tc_handover":
        addr = (group["address"] or "").lower()
        is_tc = bool(re.search(r"тк\b|транспортн|терминал|пэк|деловые\s+линии|кит\b|байкал[\s-]сервис|сдэк", addr))
        if is_tc:
            return ReconciliationResult(event=event, verdict="ok",
                explanation=f"Сдача в ТК. Ожидаем 2+ фото (товар + расписка ТК).", **base)
        return ReconciliationResult(event=event, verdict="diff_amount",
            explanation=f"Водитель сказал «в тк», но в плане НЕ ТК-адрес: {group['address'][:60]}. Уточнить.", **base)

    if event.kind == "not_delivered":
        return ReconciliationResult(event=event, verdict="missing_amount",
            explanation=f"Не доставлен. Причина: {event.reason or '(не указана)'}. План был: {plan_payment} ₽, {group['address'][:60]}", **base)

    if event.kind == "return":
        return ReconciliationResult(event=event, verdict="informational",
            explanation=f"Возврат. Причина: {event.reason or '(не указана)'}. План: {plan_payment} ₽", **base)

    if event.kind == "defect":
        return ReconciliationResult(event=event, verdict="informational",
            explanation=f"Бой {event.defect_qty} плиток. План: {plan_payment} ₽. Требует расчёта компенсации (см. формулу в инструкции).", **base)

    if event.kind == "delivered_prepaid":
        if plan_payment == 0:
            return ReconciliationResult(event=event, verdict="ok",
                explanation=f"Доставлен по предоплате. План: 0 ₽. ✅", **base)
        # план был с суммой, а водитель говорит «предоплата» — расхождение
        return ReconciliationResult(event=event, verdict="missing_amount",
            explanation=f"Водитель сказал «предоплата», но в плане сумма {plan_payment} ₽ ({'безнал' if plan_is_cashless else 'нал'}). Уточнить — деньги взял или нет?", **base)

    # delivered (с суммой)
    fact = event.amount or Decimal(0)
    delta = fact - plan_payment

    if plan_is_cashless and plan_payment == 0 and fact > 0:
        return ReconciliationResult(event=event, verdict="extra_payment",
            explanation=f"План: предоплата (0 ₽ безнал), факт: получил наличными {fact} ₽. Возможно доплата за разгрузку/ожидание.",
            delta=delta, **base)
    if plan_payment > 0 and fact == 0:
        return ReconciliationResult(event=event, verdict="missing_amount",
            explanation=f"План: {plan_payment} ₽ наличными, факт: 0 ₽. Заказ не оплачен?",
            delta=delta, **base)
    if abs(delta) <= ROUNDING_TOLERANCE:
        return ReconciliationResult(event=event, verdict="ok",
            explanation=f"План = факт = {plan_payment} ₽. ✅", delta=delta, **base)
    if delta > 0:
        return ReconciliationResult(event=event, verdict="extra_payment",
            explanation=f"План: {plan_payment} ₽, факт: {fact} ₽ (+{delta} ₽). Возможно доплата.",
            delta=delta, **base)
    return ReconciliationResult(event=event, verdict="diff_amount",
        explanation=f"План: {plan_payment} ₽, факт: {fact} ₽ ({delta} ₽). Возможен бой/скидка/частичный отказ. Требует проверки.",
        delta=delta, **base)


# ───────── Форматирование ─────────

VERDICT_EMOJI = {
    "ok": "✅",
    "diff_amount": "⚠️",
    "extra_payment": "⚠️",
    "missing_amount": "❌",
    "not_in_plan": "❓",
    "format_mismatch": "📝",
    "informational": "ℹ️",
}


def format_human(result: ReconciliationResult) -> str:
    em = VERDICT_EMOJI.get(result.verdict, "•")
    ev = result.event
    head = f"{em} [{ev.kind}]"
    if ev.order:
        head += f" Заказ {ev.order}"
    if result.plan_driver_name:
        head += f"  (водитель: {result.plan_driver_name})"
    return f"{head}\n   {result.explanation}\n   Текст: «{ev.raw_text[:100]}»"


# ───────── CLI ─────────

DEMO_MESSAGES = [
    "376589 доставлен 5400",
    "376589 доставлен 5400р",
    "376589 доставлен предоплата",
    "376589 бой 3 плитки 60х120",
    "376589 не доставлен клиент в отпуске",
    "376589 возврат не понравился цвет",
    "376589 в тк",
    "выехал 11:35",
    "376589 доставлен 5400\n376590 доставлен предоплата",  # два события
    "Привет",
    "5400р",  # старый формат от Грушнина → теперь mismatch
    "376589",  # голый номер → теперь mismatch
]


def run_demo():
    date = "2026-05-23"
    print(f"\n{'='*70}\nДЕМО v4: единый стандарт + маршрут {date}\n{'='*70}\n")
    plan = load_plan(date)
    drivers = load_drivers()
    grouped = group_plan_by_order(plan)
    print("Заказы в плане:")
    for site, g in grouped.items():
        print(f"  {site}: {g['payment']} ₽ ({'нал' if not g['is_cashless'] else 'безнал'}), {g['address'][:50]}")
    print()
    for msg in DEMO_MESSAGES:
        for ev in parse_message(msg):
            r = reconcile_with_plan(ev, plan, drivers)
            print(format_human(r))
            print()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("date", nargs="?")
    p.add_argument("message", nargs="?")
    p.add_argument("--file")
    p.add_argument("--demo", action="store_true")
    p.add_argument("--json", action="store_true")
    args = p.parse_args()

    if args.demo:
        run_demo()
        return
    if not args.date:
        p.error("дата или --demo")

    plan = load_plan(args.date)
    drivers = load_drivers()
    messages = []
    if args.file:
        messages = [l.strip() for l in Path(args.file).read_text().splitlines() if l.strip() and not l.startswith("#")]
    elif args.message:
        messages = [args.message]
    else:
        p.error("сообщение или --file")

    results = []
    for msg in messages:
        for ev in parse_message(msg):
            results.append(reconcile_with_plan(ev, plan, drivers))
    if args.json:
        print(json.dumps([r.to_dict() for r in results], ensure_ascii=False, indent=2))
    else:
        for r in results:
            print(format_human(r))
            print()


if __name__ == "__main__":
    main()
