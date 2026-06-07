#!/usr/bin/env python3
"""
dump_drivers.py — выгрузка справочника водителей из админки в data/drivers.json.

Источник: /admin/itinerary/driver/
Выход:    data/drivers.json — список {id, name, phone, tonnage_kg, orders_count, returns, deliveries}

Запускать редко (раз в неделю или при добавлении новых водителей).
"""
import json
import re
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

CREDS_FILE = Path("/Users/rustamdh/Documents/Claude-code/credentials.md")
BASE = "https://3dplitka.ru"
OUT = Path(__file__).resolve().parent.parent / "data" / "drivers.json"


def load_creds():
    text = CREDS_FILE.read_text(encoding="utf-8")
    section_m = re.search(r"##\s*3Dplitka CRM.*?(?=\n##\s|\Z)", text, re.S)
    if not section_m:
        sys.exit("ERROR: section '3Dplitka CRM' not found in credentials.md")
    section = section_m.group(0)
    login_m = re.search(r"Логин:\s*(\S+)", section)
    pwd_m = re.search(r"Пароль:\s*(\S+)", section)
    return login_m.group(1), pwd_m.group(1)


def main():
    login, pwd = load_creds()
    OUT.parent.mkdir(parents=True, exist_ok=True)

    drivers = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="ru-RU")
        page = ctx.new_page()

        # Login
        page.goto(f"{BASE}/admin/", wait_until="domcontentloaded", timeout=20000)
        page.fill("#id_username", login)
        page.fill("#id_password", pwd)
        page.press("#id_password", "Enter")
        page.wait_for_load_state("domcontentloaded", timeout=20000)
        if page.locator("#id_password").count() > 0:
            sys.exit("ERROR: login failed")
        print(f"✔ logged in")

        # Чтобы загрузить всех — параметр ?all (стандарт Django admin)
        # или просто без пагинации; 92 строки помещаются на одной странице
        page.goto(f"{BASE}/admin/itinerary/driver/?all=", wait_until="domcontentloaded", timeout=30000)
        # Структурированный extract через JS — надёжнее чем BeautifulSoup на сложной разметке
        drivers = page.evaluate("""() => {
            const table = document.querySelector('#result_list');
            if (!table) return [];
            const headers = [...table.querySelectorAll('thead th')].map(t => t.textContent.trim());
            const out = [];
            for (const tr of table.querySelectorAll('tbody tr')) {
                const cells = [...tr.querySelectorAll('th, td')];
                if (!cells.length) continue;
                // ID — из ссылки на /change/
                let id = null, name = null;
                for (const c of cells) {
                    const a = c.querySelector('a[href*="/change/"]');
                    if (a) {
                        const m = a.href.match(/driver\\/(\\d+)\\/change/);
                        if (m) id = parseInt(m[1], 10);
                        name = a.textContent.trim();
                        break;
                    }
                }
                const obj = { id, name };
                cells.forEach((c, i) => {
                    const h = headers[i] || `col${i}`;
                    let val = c.textContent.trim().replace(/\\s+/g, ' ');
                    // Только если в этой ячейке нет ссылки (имя уже взяли)
                    if (!c.querySelector('a[href*="/change/"]')) {
                        obj[h] = val;
                    }
                });
                out.push(obj);
            }
            return out;
        }""")
        print(f"✔ parsed {len(drivers)} drivers")
        browser.close()

    OUT.write_text(json.dumps(drivers, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✔ saved → {OUT}")
    print(f"\nFirst 5:")
    for d in drivers[:5]:
        print(f"  id={d.get('id'):>4}  {d.get('name', '?')[:40]:<40}  {d.get('Телефон', '')}")


if __name__ == "__main__":
    main()
