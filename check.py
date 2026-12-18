import json, os, re, sys, time, random, datetime as dt
import requests
from bs4 import BeautifulSoup

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
NTFY = os.environ.get("NTFY_TOPIC", "").strip()
HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
    "Accept-Language": "es-CO,es;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml",
}
PRICE_SELECTORS = [
    "#corePrice_feature_div span.a-offscreen",
    "#corePriceDisplay_desktop_feature_div span.a-offscreen",
    "span.priceToPay span.a-offscreen",
    "span.a-price span.a-offscreen",
    "#priceblock_dealprice", "#priceblock_ourprice", "#price_inside_buybox",
    "#tp_price_block_total_price_ww span.a-offscreen",
]

def parse_price(text):
    """'$1,299.99' / 'COP 1.299.900,00' / '1299,99 EUR' -> (float, moneda)"""
    if not text:
        return None
    m = re.search(r"\d[\d.,\s]*\d|\d", text)
    if not m:
        return None
    num = re.sub(r"\s", "", m.group(0))
    cur = re.sub(r"[\d.,\s]", "", text).strip() or ""
    last_dot, last_com = num.rfind("."), num.rfind(",")
    if last_dot > -1 and last_com > -1:
        dec = "." if last_dot > last_com else ","
    elif last_dot > -1 or last_com > -1:
        sep = "." if last_dot > -1 else ","
        after = num[num.rfind(sep) + 1:]
        dec = sep if (len(after) in (1, 2) and num.count(sep) == 1) else None
    else:
        dec = None
    if dec:
        ent, frac = num.rsplit(dec, 1)
        ent = re.sub(r"[.,]", "", ent)
        val = float(f"{ent}.{frac}")
    else:
        val = float(re.sub(r"[.,]", "", num))
    return val, cur

def parse_page(html):
    low = html.lower()
    if "api-services-support@amazon.com" in low or "enter the characters you see" in low or "/errors/validatecaptcha" in low:
        raise RuntimeError("Amazon pidio captcha (bloqueo)")
    soup = BeautifulSoup(html, "lxml")
    title_el = soup.select_one("#productTitle")
    title = title_el.get_text(strip=True) if title_el else None
    price = cur = None
    for sel in PRICE_SELECTORS:
        for el in soup.select(sel):
            r = parse_price(el.get_text(strip=True))
            if r and r[0] > 0:
                price, cur = r
                break
        if price:
            break
    return title, price, cur

def asin_of(url):
    m = re.search(r"/(?:dp|gp/product|d)/([A-Z0-9]{10})", url)
    return m.group(1) if m else None

def notify(title, msg, click):
    if not NTFY:
        print("[sin NTFY_TOPIC] " + title + " - " + msg)
        return
    try:
        requests.post(f"https://ntfy.sh/{NTFY}", data=msg.encode("utf-8"),
                      headers={"Title": title.encode("utf-8"), "Click": click, "Tags": "moneybag"}, timeout=15)
    except Exception as e:
        print("ntfy fallo:", e)

def main():
    with open(DATA, encoding="utf-8") as f:
        db = json.load(f)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
    for p in db["products"]:
        p.setdefault("history", [])
        p["asin"] = p.get("asin") or asin_of(p["url"])
        try:
            r = requests.get(p["url"], headers=HEADERS, timeout=25)
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}")
            title, price, cur = parse_page(r.text)
            if not price:
                raise RuntimeError("no se encontro el precio (agotado o pagina distinta)")
            p["title"] = title or p.get("title") or p["asin"]
            p["currency"] = cur
            p["price"], p["checked"], p["error"] = price, now, None
            if not p["history"] or p["history"][-1][1] != price:
                p["history"].append([now, price])
            p["history"] = p["history"][-200:]
            target = p.get("target")
            hist_min = min(h[1] for h in p["history"][:-1]) if len(p["history"]) > 1 else None
            reasons = []
            if target and price <= target and p.get("last_alert") != price:
                reasons.append(f"llego a tu precio objetivo ({target:g})")
            if hist_min and price < hist_min and p.get("last_alert") != price:
                reasons.append(f"nuevo minimo historico (antes {hist_min:g})")
            if reasons:
                p["last_alert"] = price
                notify(f"Bajo: {p['title'][:60]}", f"{cur}{price:g} - " + "; ".join(reasons), p["url"])
        except Exception as e:
            p["error"], p["checked"] = str(e), now
            print(p["url"], "->", e, file=sys.stderr)
        time.sleep(random.uniform(3, 8))
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)

if __name__ == "__main__":
    main()
