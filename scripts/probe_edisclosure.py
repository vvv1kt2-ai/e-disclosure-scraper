"""Probe e-disclosure company search: pass antibot, dump result DOM/network."""
import json
import sys
import time
from urllib.parse import quote

from playwright.sync_api import sync_playwright

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

QUERY = sys.argv[1] if len(sys.argv) > 1 else "Селигдар"
HEADLESS = "--headful" not in sys.argv


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS, args=[
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
        ])
        ctx = browser.new_context(user_agent=UA, locale="ru-RU",
                                  viewport={"width": 1366, "height": 900})
        ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        page = ctx.new_page()

        xhr = []
        page.on("response", lambda r: xhr.append((r.status, r.url))
                if any(k in r.url for k in ("ajax", "search", "api", "ashx", "poisk")) else None)

        url = f"https://www.e-disclosure.ru/poisk-po-kompaniyam?query={quote(QUERY)}"
        page.goto(url, timeout=90000, wait_until="domcontentloaded")

        html = ""
        for i in range(60):
            time.sleep(1)
            try:
                title = page.title()
            except Exception:
                continue
            if title and title != "Loading":
                print(f"settled after {i}s: {page.url} | {title}")
                time.sleep(2)
                html = page.content()
                break
        else:
            print("still loading after 60s:", page.url)
            return

        with open("scripts/_probe_search.html", "w", encoding="utf-8") as f:
            f.write(html)
        print("html bytes:", len(html), "| query hits:", html.count(QUERY))

        links = page.eval_on_selector_all(
            "a[href*='files.aspx'], a[href*='company'], a[href*='Company']",
            "els => els.slice(0,40).map(e => [e.textContent.trim().slice(0,80), e.getAttribute('href')])")
        print("LINKS:", json.dumps(links, ensure_ascii=False)[:3000])
        print("XHR:", json.dumps(xhr[:30], ensure_ascii=False)[:2000])
        browser.close()


if __name__ == "__main__":
    main()
