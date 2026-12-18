import json, os, re, sys, time, random, statistics, datetime as dt
import requests
from bs4 import BeautifulSoup

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
NTFY = os.environ.get("NTFY_TOPIC", "").strip()
SERPER = os.environ.get("SERPER_API_KEY", "").strip()
STORES = re.compile(r"amazon|mercado\s?libre|falabella|[eé]xito|alkosto", re.I)
STOP = r"(\s+(con|de|del|para|y|e|en|el|la|los|las|un|una|and|with|for|the|of|a))+$"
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
    """'$1,299.99' / 'COP 1.299.900,00' / '1299,99 €' -> (float, moneda)"""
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
        raise RuntimeError("Amazon pidió captcha (bloqueo)")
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
        print("ntfy falló:", e)

def fmt(v):
    return f"{v:,.0f}" if v >= 1000 else f"{v:g}"

def short(text, limit):
    n = re.split(r"\s[-–|]\s|,|\(", text or "")[0].strip()
    if len(n) > limit:
        n = n[:limit] if n[limit] == " " else re.sub(r"\s+\S*$", "", n[:limit])
    n = re.sub(STOP, "", n, flags=re.I).strip()
    return n or (text or "")[:limit]

def search_offers(q):
    if not SERPER:
        raise RuntimeError("falta la clave SERPER_API_KEY")
    r = requests.post("https://google.serper.dev/shopping", headers={"X-API-KEY": SERPER, "Content-Type": "application/json"},
                      json={"q": q, "gl": "co", "hl": "es", "num": 40}, timeout=25)
    if r.status_code != 200:
        raise RuntimeError(f"Serper HTTP {r.status_code}")
    offers = []
    for it in r.json().get("shopping", []):
        pr = parse_price(str(it.get("price") or ""))
        if pr and pr[0] > 0 and it.get("link"):
            offers.append({"store": str(it.get("source") or "")[:30], "title": str(it.get("title") or "")[:90], "price": pr[0], "cur": "COP", "url": it["link"]})
    if not offers:
        raise RuntimeError("sin resultados con precio")
    med = statistics.median(o["price"] for o in offers)
    offers = [o for o in offers if o["price"] >= 0.5 * med]
    pref = [o for o in offers if STORES.search(o["store"])]
    return sorted(pref or offers, key=lambda o: o["price"])[:5]

def run_searches(db, now, force):
    for s in db.get("searches", []):
        s.setdefault("history", [])
        s["name"], s["tag"] = s["q"], short(s["q"], 14)
        if not force and s.get("best") and dt.datetime.now(dt.timezone.utc).hour != 12:
            continue
        try:
            offers = search_offers(s["q"])
            best = offers[0]
            s["offers"], s["best"], s["checked"], s["error"] = offers, best, now, None
            if not s["history"] or s["history"][-1][1] != best["price"]:
                s["history"].append([now, best["price"]])
            s["history"] = s["history"][-200:]
            hist_min = min(h[1] for h in s["history"][:-1]) if len(s["history"]) > 1 else None
            target, reasons = s.get("target"), []
            if target and best["price"] <= target and s.get("last_alert") != best["price"]:
                reasons.append(f"llego a tu precio objetivo ({fmt(target)})")
            if hist_min and best["price"] < hist_min and s.get("last_alert") != best["price"]:
                reasons.append(f"nuevo minimo historico (antes {fmt(hist_min)})")
            if reasons:
                s["last_alert"] = best["price"]
                notify(f"Mejor precio: {s['q'][:50]}", f"{best['store']} {best['cur']} {fmt(best['price'])} - " + "; ".join(reasons), best["url"])
        except Exception as e:
            s["error"], s["checked"] = str(e), now
            print("busqueda", s["q"], "->", e, file=sys.stderr)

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
                raise RuntimeError("no se encontró el precio (¿agotado o página distinta?)")
            p["title"] = title or p.get("title") or p["asin"]
            p["name"], p["tag"] = short(p["title"], 28), short(p["title"], 14)
            p["currency"] = cur
            old = p.get("price")
            p["price"], p["checked"], p["error"] = price, now, None
            if not p["history"] or p["history"][-1][1] != price:
                p["history"].append([now, price])
            p["history"] = p["history"][-200:]
            target = p.get("target")
            hist_min = min(h[1] for h in p["history"][:-1]) if len(p["history"]) > 1 else None
            reasons = []
            if target and price <= target and p.get("last_alert") != price:
                reasons.append(f"llegó a tu precio objetivo ({fmt(target)})")
            if hist_min and price < hist_min and p.get("last_alert") != price:
                reasons.append(f"nuevo mínimo histórico (antes {fmt(hist_min)})")
            if reasons:
                p["last_alert"] = price
                notify(f"Bajó: {p['title'][:60]}", f"{cur}{fmt(price)} - " + "; ".join(reasons), p["url"])
        except Exception as e:
            p["error"], p["checked"] = str(e), now
            print(p["url"], "->", e, file=sys.stderr)
        time.sleep(random.uniform(3, 8))
    run_searches(db, now, os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch")
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)

if __name__ == "__main__":
    main()
