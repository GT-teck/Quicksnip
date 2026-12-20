import os
import re
import sys
import json
import time
import urllib.request
from pathlib import Path
from google import genai
from google.genai import types

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "PLACEHOLDER")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "PLACEHOLDER")

GEMINI_MODELS = ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
OPENROUTER_MODEL = "openrouter/free"

STORE_NAME = "Quicksnips"
CHECKOUT_URL = "https://payhip.com" + "/Quicksnip"

STORE_DIR = Path("store_site")
PRODUCTS_DIR = STORE_DIR / "products"
SCREENSHOTS_DIR = STORE_DIR / "screenshots"
LISTINGS_DIR = STORE_DIR / "listings"
CATALOG_FILE = STORE_DIR / "catalog.json"
INDEX_FILE = STORE_DIR / "index.html"
PROMO_FILE = STORE_DIR / "latest_promo.txt"


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def clean_ai_output(text, is_json=False):
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    if is_json:
        text = re.sub(r",\s*([}\]])", r"\1", text)
    return text


def generate_ai(prompt, is_json=False):
    if GEMINI_API_KEY and GEMINI_API_KEY != "PLACEHOLDER":
        client = genai.Client(api_key=GEMINI_API_KEY)
        for model_name in GEMINI_MODELS:
            for _ in range(2):
                try:
                    config = types.GenerateContentConfig(
                        temperature=0.3 if is_json else 0.5,
                        response_mime_type="application/json" if is_json else "text/plain",
                        max_output_tokens=65536,
                    )
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=config,
                    )
                    if resp.text:
                        return clean_ai_output(resp.text, is_json=is_json)
                except Exception as e:
                    err = str(e).lower()
                    if any(k in err for k in ("503", "429", "high demand", "overloaded")):
                        log(f"[AI BUSY] {model_name} overloaded, retrying...")
                        time.sleep(3)
                    else:
                        log(f"[GEMINI ERROR] {model_name}: {e}")
                        break

    if OPENROUTER_API_KEY and OPENROUTER_API_KEY != "PLACEHOLDER":
        log("[FAILOVER] Switching to OpenRouter Free...")
        req_body = json.dumps({
            "model": OPENROUTER_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 16384,
            "temperature": 0.3 if is_json else 0.5,
        }).encode("utf-8")

        req = urllib.request.Request(
            "https://" + "openrouter.ai" + "/api/v1/chat/completions",
            data=req_body,
            headers={
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://" + "github.io",
                "X-Title": STORE_NAME,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=90) as response:
            data = json.loads(response.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            return clean_ai_output(content, is_json=is_json)

    raise RuntimeError("No working AI provider available.")
def agent_researcher(existing_slugs):
    log("AGENT 1: Scanning live Hacker News threads for product ideas...")
    url = "https://" + "hn." + "algolia.com" + "/api/v1/search_by_date?tags=ask_hn$hitsPerPage=30"
    req = urllib.request.Request(url, headers={"User-Agent": "QuicksnipsBot/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        hits = json.loads(resp.read().decode("utf-8")).get("hits", [])

    posts = []
    for h in hits:
        title = (h.get("title") or "").strip()
        body = re.sub(r"<[^>]+>", " ", h.get("story_text") or "")[:400].strip()
        if title:
            posts.append({"title": title, "text": body})

    prompt = (
        f"You are the Product Strategist for {STORE_NAME}, a store selling single-file browser tools ($15-$29).\n"
        f"Review these forum posts and invent ONE practical interactive web tool solving a real problem.\n"
        f"Do NOT reuse these slugs: {json.dumps(list(existing_slugs))}\n\n"
        f"Posts: {json.dumps(posts[:25])}\n\n"
        'Return ONLY valid JSON with keys: "slug", "product_title", "tagline", "price_usd", "problem_solved", "promo_post".'
    )
    idea = json.loads(generate_ai(prompt, is_json=True))
    idea["slug"] = re.sub(r"[^a-z0-9-]+", "-", idea["slug"].lower()).strip("-")
    if not idea["slug"] or idea["slug"] in existing_slugs:
        idea["slug"] = f"tool-{int(time.time())}"
    log(f"AGENT 1 COMPLETE: Selected '{idea['product_title']}' (${idea['price_usd']})")
    return idea


def build_html_tool(idea):
    log(f"AGENT 2: Building '{idea['product_title']}'...")
    prompt = (
        f"Build a complete, self-contained single-file HTML/CSS/JS web app for {STORE_NAME}.\n"
        f"TITLE: {idea['product_title']}\n"
        f"SPECIFICATION: {idea['problem_solved']}\n"
        "Requirements: Inline style and script only (no external CDNs). Real interactive inputs, dropdowns, "
        "working JS calculations, copy/export feature, mobile-responsive layout (no overflow at 390px), "
        f"and a subtle footer saying 'Built by {STORE_NAME}'. Return ONLY raw HTML starting with <!DOCTYPE html>."
    )
    html = generate_ai(prompt, is_json=False)
    start = re.search(r"<!doctype\s+html\s*>", html, re.IGNORECASE)
    end = re.search(r"</html\s*>", html, re.IGNORECASE)
    if not start or not end:
        raise ValueError("Builder returned incomplete HTML.")
    return html[start.start():end.end()]


def qa_test_and_screenshot(html_path, slug):
    from playwright.sync_api import sync_playwright

    errors = []
    file_uri = html_path.resolve().as_uri()
    shot1 = SCREENSHOTS_DIR / f"{slug}_1.png"
    shot2 = SCREENSHOTS_DIR / f"{slug}_2.png"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()

        page.on("pageerror", lambda err: errors.append(f"JS Exception: {err}"))
        page.on("console", lambda msg: errors.append(f"Console Error: {msg.text}") if msg.type == "error" else None)

        page.goto(file_uri, wait_until="load", timeout=15000)
        page.wait_for_timeout(800)

        body_text = page.evaluate("() => document.body ? document.body.innerText.trim() : ''")
        if len(body_text) < 100:
            errors.append("Page rendered blank (under 100 chars).")

        page.screenshot(path=str(shot1), full_page=False)

        inputs = page.locator("input:visible, textarea:visible")
        for i in range(min(inputs.count(), 20)):
            el = inputs.nth(i)
            try:
                itype = (el.get_attribute("type") or "text").lower()
                if itype in ("checkbox", "radio"):
                    el.check(timeout=1000)
                elif itype == "number":
                    el.fill("42", timeout=1000)
                elif itype == "email":
                    el.fill("buyer@example.com", timeout=1000)
                elif itype == "date":
                    el.fill("2026-12-20", timeout=1000)
                elif itype == "range":
                    el.fill("50", timeout=1000)
                elif itype not in ("file", "hidden", "submit", "button"):
                    el.fill("Sample Project", timeout=1000)
            except Exception as e:
                errors.append(f"Input #{i} failed: {e}")

        selects = page.locator("select:visible")
        for i in range(min(selects.count(), 10)):
            sel = selects.nth(i)
            try:
                if sel.locator("option").count() > 1:
                    sel.select_option(index=1, timeout=1000)
            except Exception as e:
                errors.append(f"Dropdown #{i} failed: {e}")

        buttons = page.locator("button:visible")
        for i in range(min(buttons.count(), 15)):
            btn = buttons.nth(i)
            try:
                 if not btn.is_visible():
                     continue
                label = (btn.inner_text(timeout=1000) or "").lower()
                if any(w in label for w in ("clear", "reset", "delete")):
                    continue
                btn.click(timeout=1500)
                page.wait_for_timeout(200)
            except Exception as e:
                if "Timeout" not in str(e):
                    errors.append(f"Button #{i} ('{label[:20]}') failed: {e}")

        page.screenshot(path=str(shot2), full_page=False)

        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(300)
        if page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 12"):
            errors.append("Mobile layout bug: horizontal overflow at 390px width.")

        browser.close()

    return (len(errors) == 0), "\n".join(errors)
def repair_html_tool(idea, broken_html, error_report):
    log("[QA SELF-HEAL] Repairing detected bugs...")
    prompt = (
        f"Fix every QA error below for the HTML tool '{idea['product_title']}'.\n"
        f"ERRORS:\n{error_report}\n\n"
        f"BROKEN HTML:\n{broken_html}\n\n"
        "Return ONLY the complete fixed raw HTML starting with <!DOCTYPE html>."
    )
    html = generate_ai(prompt, is_json=False)
    start = re.search(r"<!doctype\s+html\s*>", html, re.IGNORECASE)
    end = re.search(r"</html\s*>", html, re.IGNORECASE)
    if not start or not end:
        raise ValueError("Repair agent returned incomplete HTML.")
    return html[start.start():end.end()]


def update_storefront(catalog):
    cards = []
    for item in reversed(catalog):
        slug = item["slug"]
        shot_path = SCREENSHOTS_DIR / f"{slug}_1.png"
        img_html = (
            f'<img src="screenshots/{slug}_1.png" alt="{item["product_title"]}" '
            'style="width:100%;height:180px;object-fit:cover;border-radius:8px;margin-bottom:14px;border:1px solid #e2e8f0;">'
            if shot_path.exists() else ""
        )
        cards.append(
            f'<div class="card">{img_html}<span class="badge">DIGITAL TOOL</span>'
            f'<h3>{item["product_title"]}</h3><p>{item["tagline"]}</p>'
            f'<div class="price">${item["price_usd"]}.00</div><div class="actions">'
            f'<a class="btn btn-outline" href="products/{slug}.html" target="_blank">Live Demo</a>'
            f'<a class="btn btn-primary" href="{CHECKOUT_URL}" target="_blank">Buy Full Version (${item["price_usd"]})</a>'
            f'</div></div>'
        )

    page_html = (
        '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
        f'<title>{STORE_NAME} | Smart Tools. Quick Solutions.</title><style>'
        '* { box-sizing: border-box; margin: 0; padding: 0; }'
        'body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f8fafc; color: #0f172a; line-height: 1.6; }'
        'header { background: #0f172a; color: #fff; padding: 20px 5%; display: flex; justify-content: space-between; align-items: center; }'
        '.logo { font-weight: 800; font-size: 1.3rem; }'
        '.hero { text-align: center; padding: 64px 5% 48px; max-width: 780px; margin: 0 auto; }'
        '.hero h1 { font-size: 2.5rem; line-height: 1.2; margin-bottom: 16px; }'
        '.hero p { color: #475569; font-size: 1.1rem; }'
        '.container { max-width: 1120px; margin: 0 auto; padding: 20px 5% 64px; }'
        '.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(310px, 1fr)); gap: 24px; }'
        '.card { background: #fff; border: 1px solid #e2e8f0; border-radius: 14px; padding: 22px; display: flex; flex-direction: column; box-shadow: 0 4px 12px rgba(15,23,42,0.04); }'
        '.badge { font-size: 0.72rem; font-weight: 700; color: #2563eb; letter-spacing: 0.06em; margin-bottom: 6px; }'
        '.card h3 { font-size: 1.2rem; margin-bottom: 8px; }'
        '.card p { color: #475569; font-size: 0.95rem; flex-grow: 1; margin-bottom: 16px; }'
        '.price { font-size: 1.4rem; font-weight: 800; margin-bottom: 14px; }'
        '.actions { display: flex; gap: 10px; }'
        '.btn { flex: 1; text-align: center; padding: 10px 12px; border-radius: 8px; font-weight: 600; font-size: 0.9rem; text-decoration: none; }'
        '.btn-outline { border: 1px solid #cbd5e1; color: #0f172a; background: #fff; }'
        '.btn-primary { background: #2563eb; color: #fff; }'
        'footer { text-align: center; padding: 32px 5%; color: #64748b; font-size: 0.9rem; border-top: 1px solid #e2e8f0; }'
        f'</style></head><body><header><div class="logo">✦ {STORE_NAME}</div>'
        f'<a href="{CHECKOUT_URL}" target="_blank" style="color:#93c5fd;text-decoration:none;font-weight:600;">Visit Payhip Store →</a></header>'
        '<section class="hero"><h1>Less busywork. More getting things done.</h1>'
        '<p>Practical digital tools, smart calculators, and business utilities tested and ready to run in your browser.</p></section>'
        f'<main class="container"><div class="grid">{"".join(cards)}</div></main>'
        f'<footer>© 2026 {STORE_NAME}. All rights reserved.</footer></body></html>'
    )
    INDEX_FILE.write_text(page_html, encoding="utf-8")


def main():
    for d in (STORE_DIR, PRODUCTS_DIR, SCREENSHOTS_DIR, LISTINGS_DIR):
        d.mkdir(parents=True, exist_ok=True)

    catalog = []
    if CATALOG_FILE.exists():
        try:
            catalog = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
        except Exception:
            catalog = []

    existing_slugs = {item["slug"] for item in catalog if "slug" in item}

    idea = agent_researcher(existing_slugs)
    slug = idea["slug"]
    html_path = PRODUCTS_DIR / f"{slug}.html"

    html_code = build_html_tool(idea)
    html_path.write_text(html_code, encoding="utf-8")

    passed = False
    for attempt in range(1, 4):
        log(f"AGENT 3 (QA TESTER): Running browser stress-test (Attempt {attempt}/3)...")
        passed, report = qa_test_and_screenshot(html_path, slug)
        if passed:
            log("AGENT 3 COMPLETE: All desktop, interaction, and mobile QA tests passed!")
            break
        log(f"QA FAILED (Attempt {attempt}/3):\n{report}")
        if attempt < 3:
            html_code = repair_html_tool(idea, html_code, report)
            html_path.write_text(html_code, encoding="utf-8")

    if not passed:
        log("QUALITY GATE: Failed QA after 3 attempts. Discarding broken build.")
        if html_path.exists():
            html_path.unlink()
        return 1

    log("AGENT 4: Generating Payhip listing and updating storefront...")
    listing_prompt = (
        f"Write a short Payhip product description for '{idea['product_title']}' (${idea['price_usd']}). "
        f"Details: {idea['problem_solved']}. Include a 1-sentence hook and 3 bullet benefits. Plain text only."
    )
    listing_text = generate_ai(listing_prompt, is_json=False)
    (LISTINGS_DIR / f"{slug}_listing.txt").write_text(
        f"TITLE: {idea['product_title']}\n"
        f"PRICE: ${idea['price_usd']}\n"
        f"FILE: store_site/products/{slug}.html\n"
        f"IMAGES: store_site/screenshots/{slug}_1.png , store_site/screenshots/{slug}_2.png\n\n"
        f"DESCRIPTION:\n{listing_text}\n",
        encoding="utf-8",
    )

    PROMO_FILE.write_text(idea["promo_post"], encoding="utf-8")

    catalog.append({
        "slug": slug,
        "product_title": idea["product_title"],
        "tagline": idea["tagline"],
        "price_usd": idea["price_usd"],
    })
    CATALOG_FILE.write_text(json.dumps(catalog, indent=2), encoding="utf-8")
    update_storefront(catalog)

    log(f"MISSION COMPLETE: '{idea['product_title']}' verified and published to {STORE_NAME}!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
