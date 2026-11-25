"""Probe: capture exact POST body of e-disclosure company search + response shape."""
import json
import sys
import time

from playwright.sync_api import sync_playwright

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

QUERIES = sys.argv[1:] or ["Селигдар"]


def wait_ready(page, limit=90):
    """Wait out the antibot challenge and the page loader."""
    t0 = time.time()
    while time.time() - t0 < limit:
        time.sleep(1.5)
        try:
            if "xpvnsulc" in page.url:
                continue
            ok = page.evaluate(
                "() => { const b = document.querySelector('#sendButton');"
                " const l = document.querySelector('#page-loader');"
                " return !!b && !(l && l.offsetParent); }")
            if ok:
                return True
        except Exception:
            continue
    return False


def main():
    captured = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, args=[
            "--disable-blink-features=AutomationControlled", "--no-sandbox"])
        ctx = browser.new_context(user_agent=UA, locale="ru-RU",
                                  viewport={"width": 1200, "height": 850})
        ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        page = ctx.new_page()

        page.on("request", lambda r: captured.append(("REQ", r.post_data))
                if "api/search/companies" in r.url else None)

        def on_resp(r):
            if "api/search/companies" in r.url:
                try:
                    captured.append(("RESP", r.text()[:4000]))
                except Exception as exc:
                    captured.append(("ERR", str(exc)))
        page.on("response", on_resp)

        page.goto("https://www.e-disclosure.ru/poisk-po-kompaniyam",
                  timeout=90000, wait_until="domcontentloaded")
        print("ready:", wait_ready(page), page.url[:70], flush=True)

        for q in QUERIES:
            captured.clear()
            page.click("#textfield", force=True)
            page.fill("#textfield", "")
            page.type("#textfield", q, delay=30)
            page.click("#sendButton", force=True)
            for _ in range(20):
                time.sleep(1)
                if any(t == "RESP" for t, _ in captured):
                    break
            print(f"\n=== {q} ===", flush=True)
            for tag, body in captured:
                print(tag, (body or "")[:1500], flush=True)
            ctx.storage_state(path="data/edisclosure_state.json")

        browser.close()


if __name__ == "__main__":
    main()
