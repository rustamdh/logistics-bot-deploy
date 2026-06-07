#!/usr/bin/env python3
"""
recon_login.py — первичная разведка админки 3dplitka.ru.

ЦЕЛЬ (только чтение, никаких изменений):
  1. Открыть https://3dplitka.ru/admin/
  2. Сохранить скриншот + HTML страницы входа
  3. Если задана переменная окружения DO_LOGIN=1 — залогиниться под logist-bot
  4. После входа: пройтись по разделам меню (4.5, Маршруты, Приходы на наш склад),
     открыть ОДНУ карточку заказа, сохранить скриншоты + HTML каждой страницы
  5. Выйти из аккаунта (logout-ссылка, если есть)

СТРОГИЕ ПРАВИЛА БЕЗОПАСНОСТИ:
  - НЕ нажимаем: «Сохранить», «Отправить», «Уведомить», «Удалить», «Скачать»,
    «Запросить», «Прокрутить», «Сформировать», «Сменить статус»
  - Только: переход по URL и клик по ссылкам меню/строкам таблицы для открытия
  - При любой ошибке — стоп, скриншот error-state, выход
  - Headless: True (фоновый Chromium, окно не открывается)

ВЫВОД:
  - recon/screenshots/<timestamp>-<step>.png
  - recon/html/<timestamp>-<step>.html
  - logs/recon-<timestamp>.log

КРЕДЫ:
  - читаются из переменных окружения CRM_LOGIN, CRM_PASSWORD
  - в скрипт не зашиты, в логи не пишутся
"""
import os
import sys
import json
import re
from datetime import datetime
from pathlib import Path
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

BASE_URL = "https://3dplitka.ru/admin/"
CREDENTIALS_FILE = Path("/Users/rustamdh/Documents/Claude-code/credentials.md")
DO_LOGIN = os.environ.get("DO_LOGIN", "0") == "1"


def load_credentials_from_md():
    """Прочитать логин/пароль из credentials.md, секция '3Dplitka CRM'.
    Возвращает (login, password) или (None, None) если не нашли.
    Содержимое наружу не печатается."""
    if not CREDENTIALS_FILE.exists():
        return None, None
    text = CREDENTIALS_FILE.read_text(encoding="utf-8")
    # Берём секцию от заголовка '3Dplitka CRM' до следующего '## ' или конца файла
    section_m = re.search(r"##\s*3Dplitka CRM.*?(?=\n##\s|\Z)", text, re.S)
    if not section_m:
        return None, None
    section = section_m.group(0)
    login_m = re.search(r"Логин:\s*(\S+)", section)
    pwd_m = re.search(r"Пароль:\s*(\S+)", section)
    if not (login_m and pwd_m):
        return None, None
    return login_m.group(1), pwd_m.group(1)


# Если в env есть — берём оттуда, иначе из credentials.md
LOGIN = os.environ.get("CRM_LOGIN")
PWD = os.environ.get("CRM_PASSWORD")
if not (LOGIN and PWD):
    LOGIN, PWD = load_credentials_from_md()

ROOT = Path(__file__).resolve().parent.parent
SCREENSHOTS = ROOT / "recon" / "screenshots"
HTML_DIR = ROOT / "recon" / "html"
LOGS = ROOT / "logs"
for d in (SCREENSHOTS, HTML_DIR, LOGS):
    d.mkdir(parents=True, exist_ok=True)

TS = datetime.now().strftime("%Y%m%d-%H%M%S")
LOG_FILE = LOGS / f"recon-{TS}.log"

# Чёрный список текста на кнопках — НЕ кликаем эти кнопки никогда
FORBIDDEN_BUTTON_WORDS = [
    "сохран", "отправ", "удал", "уведом", "запрос", "прокрут",
    "сформир", "сменить", "подтверд", "согласов", "загруз", "печат",
    "сбросить", "очистить", "применить",
]

# Разделы меню, которые мы хотим увидеть (по тексту ссылки, регистр не важен)
TARGET_SECTIONS = [
    ("4.5", "delivery-agreed"),
    ("4.3", "awaiting-delivery"),
    ("Маршруты", "routes"),
    ("Приходы на наш склад", "warehouse-arrivals"),
]


def log(msg: str) -> None:
    """Записать в stdout и в log-файл. Креды не логируем."""
    safe = msg
    if LOGIN:
        safe = safe.replace(LOGIN, "***LOGIN***")
    if PWD:
        safe = safe.replace(PWD, "***PWD***")
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {safe}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def snap(page, name: str) -> None:
    """Сохранить screenshot + полный HTML страницы."""
    png = SCREENSHOTS / f"{TS}-{name}.png"
    htm = HTML_DIR / f"{TS}-{name}.html"
    try:
        page.screenshot(path=str(png), full_page=True)
        htm.write_text(page.content(), encoding="utf-8")
        log(f"  ✔ saved {png.name} + html")
    except Exception as e:
        log(f"  ✗ snap failed: {e}")


def inspect_login_form(page) -> dict:
    """Прочитать структуру форм без подстановки значений."""
    return page.evaluate("""() => {
        const forms = [...document.querySelectorAll('form')];
        return forms.map(f => ({
            action: f.action,
            method: f.method,
            inputs: [...f.querySelectorAll('input')].map(i => ({
                name: i.name, type: i.type, id: i.id, placeholder: i.placeholder
            })),
            submits: [...f.querySelectorAll('button, input[type=submit]')].map(b => ({
                text: (b.textContent || b.value || '').trim().slice(0, 60),
                type: b.type
            }))
        }));
    }""")


def find_menu_links(page) -> list:
    """Найти все ссылки в навигации, вернуть текст + href."""
    return page.evaluate("""() => {
        const links = [...document.querySelectorAll('a[href]')];
        return links
            .map(a => ({ text: (a.textContent || '').trim().slice(0, 80), href: a.href }))
            .filter(x => x.text && x.href && !x.href.startsWith('javascript:'));
    }""")


def click_link_by_text(page, needle: str) -> bool:
    """Найти ссылку по тексту (подстрока, регистр не важен) и кликнуть. True если нашли."""
    links = find_menu_links(page)
    needle_lc = needle.lower()
    for link in links:
        if needle_lc in link["text"].lower():
            # Доп. проверка: текст ссылки НЕ содержит «опасных» слов
            text_lc = link["text"].lower()
            if any(bad in text_lc for bad in FORBIDDEN_BUTTON_WORDS):
                log(f"  ⚠ skipping link '{link['text']}' — contains forbidden word")
                continue
            log(f"  → goto via link: '{link['text']}' → {link['href']}")
            page.goto(link["href"], wait_until="domcontentloaded", timeout=20000)
            return True
    log(f"  ✗ link with text containing '{needle}' not found")
    return False


def main():
    log(f"=== Recon started, DO_LOGIN={DO_LOGIN} ===")
    log(f"Base URL: {BASE_URL}")
    log(f"Log file: {LOG_FILE.name}")

    if DO_LOGIN and (not LOGIN or not PWD):
        log("ERROR: DO_LOGIN=1, but CRM_LOGIN / CRM_PASSWORD env vars not set")
        sys.exit(2)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900},
                                  locale="ru-RU")
        page = ctx.new_page()

        try:
            # --- Шаг 1: открываем страницу входа ---
            log("[1] Open login page")
            page.goto(BASE_URL, wait_until="domcontentloaded", timeout=20000)
            log(f"  URL after load: {page.url}")
            log(f"  Title: {page.title()}")
            snap(page, "01-login-page")

            forms = inspect_login_form(page)
            log(f"  Forms on page: {len(forms)}")
            (HTML_DIR / f"{TS}-01-forms.json").write_text(
                json.dumps(forms, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            log(f"  ✔ saved {TS}-01-forms.json")

            if not DO_LOGIN:
                log("DO_LOGIN=0, stopping after Phase A (login page only)")
                return

            # --- Шаг 2: логин (Django admin selectors) ---
            log("[2] Login as logist-bot (Django admin)")
            page.fill("#id_username", LOGIN)
            page.fill("#id_password", PWD)
            snap(page, "02-login-filled")
            # Жмём кнопку submit — у Django admin это <input type=submit value="Войти">
            page.press("#id_password", "Enter")
            page.wait_for_load_state("domcontentloaded", timeout=20000)
            log(f"  URL after login: {page.url}")
            log(f"  Title: {page.title()}")
            snap(page, "03-after-login")

            # Проверка: похоже ли на успешный вход?
            still_login = page.locator("#id_password").count() > 0
            if still_login:
                log("  ⚠ password field still on page — login likely FAILED, stopping")
                snap(page, "03b-login-failed")
                return

            # --- Бонус: проверить наличие DRF API ---
            log("[2.5] Probing for DRF API endpoints (read-only HEAD/GET)")
            for api_path in ["/api/", "/api/v1/", "/admin/api/"]:
                try:
                    resp = page.request.get(f"https://3dplitka.ru{api_path}", timeout=5000)
                    log(f"  GET {api_path} → {resp.status}")
                    if 200 <= resp.status < 300:
                        body_preview = resp.text()[:500]
                        (HTML_DIR / f"{TS}-api-probe{api_path.replace('/', '_')}.txt").write_text(
                            f"Status: {resp.status}\nHeaders: {dict(resp.headers)}\nBody (500 chars):\n{body_preview}",
                            encoding="utf-8"
                        )
                except Exception as e:
                    log(f"  GET {api_path} failed: {type(e).__name__}")

            # --- Шаг 3: собрать карту меню ---
            log("[3] Collecting menu links")
            menu = find_menu_links(page)
            log(f"  Total links on page: {len(menu)}")
            (HTML_DIR / f"{TS}-03-menu-links.json").write_text(
                json.dumps(menu, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            # --- Шаг 4: пройти по целевым разделам ---
            for needle, slug in TARGET_SECTIONS:
                log(f"[4] Section: {needle}")
                ok = click_link_by_text(page, needle)
                if ok:
                    page.wait_for_load_state("domcontentloaded", timeout=20000)
                    snap(page, f"04-section-{slug}")

            # --- Шаг 5: открыть ОДНУ карточку заказа из 4.5 ---
            log("[5] Open one order card (only if we are on 4.5 page)")
            click_link_by_text(page, "4.5")
            page.wait_for_load_state("domcontentloaded", timeout=20000)
            # Найти первую ссылку, похожую на номер заказа (цифры)
            order_link = page.evaluate("""() => {
                const links = [...document.querySelectorAll('a[href]')];
                for (const a of links) {
                    const t = (a.textContent || '').trim();
                    if (/^\\d{3,}$/.test(t) || /заказ/i.test(t)) {
                        return a.href;
                    }
                }
                return null;
            }""")
            if order_link:
                log(f"  → opening order card: {order_link}")
                page.goto(order_link, wait_until="domcontentloaded", timeout=20000)
                snap(page, "05-order-card")
            else:
                log("  ✗ no order-like link found on 4.5")

            # --- Шаг 6: выход ---
            log("[6] Trying to logout")
            for word in ["Выход", "Logout", "Выйти"]:
                if click_link_by_text(page, word):
                    snap(page, "06-after-logout")
                    break

        except PWTimeout as e:
            log(f"TIMEOUT: {e}")
            snap(page, "99-timeout")
        except Exception as e:
            log(f"ERROR: {type(e).__name__}: {e}")
            snap(page, "99-error")
        finally:
            browser.close()
            log("=== Recon finished ===")


if __name__ == "__main__":
    main()
