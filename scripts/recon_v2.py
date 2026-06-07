#!/usr/bin/env python3
"""
recon_v2.py — прицельная разведка по известным URL.

Что изменилось vs recon_login.py:
  - Используем КОНКРЕТНЫЕ URL из меню (узнали в первой итерации)
  - Заходим напрямую: 4-5, 4-3, 4-6, Маршруты, Приходы, SMS, ИИ Звонки
  - Открываем РЕАЛЬНУЮ карточку заказа из списка 4-5
  - Зондируем DRF API на нескольких стандартных путях
  - Извлекаем структуру таблицы заказов: колонки, фильтры

БЕЗОПАСНОСТЬ:
  - Только GET-запросы (никаких POST/PUT/DELETE)
  - На страницах только смотрим — никаких кликов на actions
  - При любой ошибке — стоп + скриншот
"""
import os
import sys
import json
import re
from datetime import datetime
from pathlib import Path
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

BASE = "https://3dplitka.ru"
CREDS_FILE = Path("/Users/rustamdh/Documents/Claude-code/credentials.md")

ROOT = Path(__file__).resolve().parent.parent
SCREENSHOTS = ROOT / "recon" / "screenshots"
HTML_DIR = ROOT / "recon" / "html"
LOGS = ROOT / "logs"
for d in (SCREENSHOTS, HTML_DIR, LOGS):
    d.mkdir(parents=True, exist_ok=True)

TS = datetime.now().strftime("%Y%m%d-%H%M%S")
LOG_FILE = LOGS / f"recon-v2-{TS}.log"

# Целевые страницы админки (URL уже точно известны)
ADMIN_PAGES = [
    ("4-5-delivery-agreed",     "/admin/catalog/order-delivery-agreed/"),
    ("4-3-delivery-agreement",  "/admin/catalog/order-delivery-agreement/"),
    ("4-6-delivering",          "/admin/catalog/order-delivering/"),
    ("warehouse",               "/admin/catalog/warehouse/"),
    ("itinerary-list",          "/admin/itinerary/itinerary/"),
    ("drivers",                 "/admin/itinerary/driver/"),
    ("itinerary-letters",       "/admin/itinerary/"),
    ("sms-list",                "/admin/sms/sms/"),
    ("ai-calls",                "/admin/calls/voiceagentcall/"),
    ("regular-calls",           "/admin/calls/call/"),
]

# Зондируем DRF API на стандартных DRF-путях
API_PROBES = [
    "/api/",
    "/api/v1/",
    "/api/v2/",
    "/api/schema/",
    "/api/schema/swagger-ui/",
    "/api/docs/",
    "/api/redoc/",
    "/api/orders/",
    "/api/catalog/",
    "/api/itinerary/",
    "/api/sms/",
    "/api/calls/",
]


def load_creds():
    text = CREDS_FILE.read_text(encoding="utf-8")
    section_m = re.search(r"##\s*3Dplitka CRM.*?(?=\n##\s|\Z)", text, re.S)
    if not section_m:
        sys.exit("ERROR: section '3Dplitka CRM' not found in credentials.md")
    section = section_m.group(0)
    login_m = re.search(r"Логин:\s*(\S+)", section)
    pwd_m = re.search(r"Пароль:\s*(\S+)", section)
    if not (login_m and pwd_m):
        sys.exit("ERROR: login/password not parsed from credentials.md")
    return login_m.group(1), pwd_m.group(1)


LOGIN, PWD = load_creds()


def log(msg: str):
    safe = msg.replace(LOGIN, "***LOGIN***").replace(PWD, "***PWD***")
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {safe}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def snap(page, name: str):
    png = SCREENSHOTS / f"{TS}-{name}.png"
    htm = HTML_DIR / f"{TS}-{name}.html"
    page.screenshot(path=str(png), full_page=True)
    htm.write_text(page.content(), encoding="utf-8")
    log(f"    ✔ {png.name}")


def extract_table_structure(page) -> dict:
    """Прочитать структуру таблицы списка Django admin: колонки, фильтры, кол-во строк."""
    return page.evaluate("""() => {
        const table = document.querySelector('#result_list, table');
        const ths = table ? [...table.querySelectorAll('thead th')].map(t => t.textContent.trim()) : [];
        const tbody = table ? table.querySelectorAll('tbody tr') : [];
        const filters = [...document.querySelectorAll('#changelist-filter li, .filtered .filter-choice')].map(f => f.textContent.trim()).slice(0, 30);
        const filter_titles = [...document.querySelectorAll('#changelist-filter h3, #changelist-filter h2')].map(h => h.textContent.trim());
        const search = !!document.querySelector('#searchbar, input[name=q]');
        const date_hierarchy = !!document.querySelector('.xfull, .date-hierarchy');
        const first_row_link = (() => {
            const row = table ? table.querySelector('tbody tr') : null;
            if (!row) return null;
            const a = row.querySelector('a[href]');
            return a ? a.href : null;
        })();
        return {
            columns: ths,
            row_count_on_page: tbody.length,
            filter_titles: filter_titles,
            filter_choices_sample: filters,
            has_search: search,
            has_date_hierarchy: date_hierarchy,
            first_row_link: first_row_link
        };
    }""")


def extract_card_structure(page) -> dict:
    """Структура одной карточки Django admin: fieldsets, поля, inlines."""
    return page.evaluate("""() => {
        const fieldsets = [...document.querySelectorAll('fieldset')].map(fs => ({
            title: (fs.querySelector('h2, h3, legend') || {}).textContent || '',
            fields: [...fs.querySelectorAll('.form-row label, .form-row .field-box label')].map(l => l.textContent.trim()).slice(0, 50)
        }));
        const inlines = [...document.querySelectorAll('.inline-group h2, .inline-group h3')].map(h => h.textContent.trim());
        const buttons = [...document.querySelectorAll('input[type=submit], button')].map(b => (b.textContent || b.value || '').trim()).filter(Boolean);
        return { fieldsets, inlines, buttons };
    }""")


def main():
    log(f"=== Recon v2 started ===")
    log(f"Log: {LOG_FILE.name}")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="ru-RU")
        page = ctx.new_page()

        try:
            # 1. Login
            log("[1] Login")
            page.goto(f"{BASE}/admin/", wait_until="domcontentloaded", timeout=20000)
            page.fill("#id_username", LOGIN)
            page.fill("#id_password", PWD)
            page.press("#id_password", "Enter")
            page.wait_for_load_state("domcontentloaded", timeout=20000)
            if page.locator("#id_password").count() > 0:
                log("  LOGIN FAILED, aborting")
                snap(page, "ERROR-login-failed")
                return
            log(f"  ✔ logged in, URL: {page.url}")

            # 2. API probing
            log("[2] Probing API endpoints")
            api_results = {}
            for path in API_PROBES:
                try:
                    r = page.request.get(f"{BASE}{path}", timeout=8000)
                    info = {
                        "status": r.status,
                        "content_type": r.headers.get("content-type", ""),
                        "body_preview": r.text()[:1000] if r.status < 400 else None,
                    }
                    api_results[path] = info
                    log(f"  {path} → {r.status} ({info['content_type'][:30]})")
                except Exception as e:
                    api_results[path] = {"error": f"{type(e).__name__}: {e}"}
                    log(f"  {path} → ERROR: {type(e).__name__}")
            (HTML_DIR / f"{TS}-api-probes.json").write_text(
                json.dumps(api_results, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            # 3. Admin pages
            log("[3] Walking admin pages")
            page_structures = {}
            for slug, path in ADMIN_PAGES:
                log(f"  Open {slug}: {path}")
                try:
                    page.goto(f"{BASE}{path}", wait_until="domcontentloaded", timeout=20000)
                    snap(page, f"page-{slug}")
                    structure = extract_table_structure(page)
                    page_structures[slug] = {"url": path, "structure": structure}
                    log(f"    columns: {structure.get('columns')[:6] if structure.get('columns') else 'none'}")
                    log(f"    rows on page: {structure.get('row_count_on_page')}")
                except Exception as e:
                    log(f"    ERROR on {slug}: {type(e).__name__}: {e}")
                    page_structures[slug] = {"url": path, "error": str(e)}
            (HTML_DIR / f"{TS}-page-structures.json").write_text(
                json.dumps(page_structures, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            # 4. Open a real order card from 4-5
            log("[4] Open real order card from 4-5")
            page.goto(f"{BASE}/admin/catalog/order-delivery-agreed/", wait_until="domcontentloaded", timeout=20000)
            first_link = page_structures.get("4-5-delivery-agreed", {}).get("structure", {}).get("first_row_link")
            if first_link:
                log(f"  Opening: {first_link}")
                page.goto(first_link, wait_until="domcontentloaded", timeout=20000)
                snap(page, "real-order-card")
                card = extract_card_structure(page)
                (HTML_DIR / f"{TS}-real-order-card-structure.json").write_text(
                    json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                log(f"  ✔ card has {len(card.get('fieldsets', []))} fieldsets, {len(card.get('inlines', []))} inlines")
            else:
                log("  ✗ no first_row_link found on 4-5 — list may be empty")

            # 5. Same for one itinerary
            log("[5] Open real itinerary card")
            it_link = page_structures.get("itinerary-list", {}).get("structure", {}).get("first_row_link")
            if it_link:
                log(f"  Opening: {it_link}")
                page.goto(it_link, wait_until="domcontentloaded", timeout=20000)
                snap(page, "real-itinerary-card")
                card = extract_card_structure(page)
                (HTML_DIR / f"{TS}-real-itinerary-card-structure.json").write_text(
                    json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                log(f"  ✔ itinerary card has {len(card.get('fieldsets', []))} fieldsets, {len(card.get('inlines', []))} inlines")
            else:
                log("  ✗ no first_row_link on itinerary list")

        except Exception as e:
            log(f"FATAL ERROR: {type(e).__name__}: {e}")
            snap(page, "ERROR-state")
        finally:
            browser.close()
            log("=== Recon v2 finished ===")


if __name__ == "__main__":
    main()
