"""
Vinted deal finder.

Watches your Vinted searches, learns the typical asking price for each one,
and sends listings that are well below it to Telegram.

Run once:      python vinted_bot.py
Run forever:   python vinted_bot.py --loop 600     (checks every 600 s)
Test alerts:   python vinted_bot.py --test-telegram
"""

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

import yaml

try:  # curl_cffi looks like a real Chrome browser, which Vinted blocks less often
    from curl_cffi import requests as http
    IMPERSONATE = {"impersonate": "chrome"}
except ImportError:  # plain requests still works, just gets blocked more
    import requests as http
    IMPERSONATE = {}

HERE = Path(__file__).parent
CONFIG_FILE = HERE / "config.yaml"
STATE_FILE = HERE / "state.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-GB,en;q=0.9",
}


# ---------- state (seen listings + price history) ----------

def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"searches": {}}


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=1, sort_keys=True))


# ---------- Vinted ----------

class Vinted:
    """Since Sept 2026 search lives at api.vinted.<tld>/svc-catalogue/items and
    needs a bearer token, which the www site hands out as the access_token_web cookie."""

    def __init__(self, domain):
        self.base = f"https://www.{domain}"
        self.api = f"https://api.{domain}/svc-catalogue/items"
        self.session = http.Session()
        self.session.headers.update(HEADERS)
        self._get_token()

    def _get_token(self):
        self.session.cookies.clear()
        r = self.session.get(self.base + "/", timeout=30, **IMPERSONATE)
        if r.status_code != 200:
            raise RuntimeError(f"Vinted homepage returned {r.status_code} (probably blocked)")
        if not self._cookie("access_token_web"):
            raise RuntimeError("Vinted didn't hand out a token (access_token_web cookie missing)")

    def _cookie(self, name):
        # last non-empty value; avoids errors when a cookie is set on two domains
        jar = getattr(self.session.cookies, "jar", self.session.cookies)
        vals = [c.value for c in jar if c.name == name and c.value]
        return vals[-1] if vals else None

    def _auth_headers(self):
        h = {
            "Accept": "application/json",
            "Referer": self.base + "/",
            "Origin": self.base,
            "Authorization": f"Bearer {self._cookie('access_token_web')}",
        }
        anon = self._cookie("anon_id")
        if anon:
            h["x-anon-id"] = anon
        return h

    def search(self, query, price_to=None, brand_ids=None, per_page=96):
        params = {
            "search_text": query,
            "order": "newest_first",
            "per_page": per_page,
            "page": 1,
        }
        if price_to:  # blank filters now cause a 400, so only send if set
            params["price_to"] = price_to
        if brand_ids:
            params["attribute_ids[brand]"] = ",".join(map(str, brand_ids))

        def get():
            return self.session.get(self.api, params=params, headers=self._auth_headers(),
                                    timeout=30, **IMPERSONATE)

        r = get()
        if r.status_code in (401, 403):  # token expired: refresh once and retry
            self._get_token()
            r = get()
        if r.status_code != 200:
            raise RuntimeError(f"search '{query}' returned {r.status_code}: {r.text[:150]}")
        return [parse_item(i, self.base) for i in r.json().get("items", [])]


def parse_item(raw, base=""):
    def money(v):
        # Vinted has sent price both as "12.0" and as {"amount": "12.0", ...}
        if isinstance(v, dict):
            v = v.get("amount")
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    title = raw.get("title", "")
    # The new API puts brand/size/condition in a display block:
    #   branded:   first_line = brand,  second_line = "size · condition"
    #   unbranded: first_line = title,  second_line = "condition"
    box = raw.get("item_box") or {}
    first = box.get("first_line") or ""
    parts = [p.strip() for p in (box.get("second_line") or "").split("·") if p.strip()]
    brand = raw.get("brand_title") or (first if first and first != title else "")
    size = raw.get("size_title") or (parts[0] if len(parts) >= 2 else "")
    condition = raw.get("status") or (parts[-1] if parts else "")

    url = raw.get("url", "")
    if url.startswith("/"):  # URLs are now relative
        url = base + url

    photo = raw.get("photo") or {}
    return {
        "id": str(raw["id"]),
        "title": title,
        "price": money(raw.get("price")),
        "total": money(raw.get("total_item_price")),  # includes buyer protection fee
        "brand": brand,
        "size": size,
        "condition": condition,
        "url": url,
        "photo": photo.get("url") or photo.get("full_size_url"),
    }


# ---------- deal logic ----------

def evaluate(item, history, s, defaults):
    """Return a reason string if this is a deal, else None."""
    price = item["price"]
    if price is None:
        return None

    min_price = s.get("min_price", defaults.get("min_price", 0))
    if price < min_price:  # filters out "£1 swap/ISO" style junk listings
        return None

    words = s.get("exclude_words", []) + defaults.get("exclude_words", [])
    title = item["title"].lower()
    if any(w.lower() in title for w in words):
        return None

    conditions = s.get("conditions") or defaults.get("conditions")
    if conditions and item["condition"] and item["condition"] not in conditions:
        return None

    snipe = s.get("always_alert_under")
    if snipe and price <= snipe:
        return f"under your £{snipe:g} snipe price"

    min_samples = s.get("min_samples", defaults.get("min_samples", 30))
    if len(history) < min_samples:
        return None  # still learning what "normal" looks like

    median = statistics.median(history)
    discount = s.get("discount", defaults.get("discount", 0.4))
    if price <= median * (1 - discount):
        pct = round((1 - price / median) * 100)
        return f"{pct}% below typical £{median:.0f}"
    return None


def run_once(cfg, state, send=True):
    defaults = cfg.get("defaults", {})
    vinted = Vinted(cfg.get("domain", "vinted.co.uk"))
    history_size = defaults.get("history_size", 300)
    alerts = 0

    for s in cfg["searches"]:
        name = s["query"]
        st = state["searches"].setdefault(name, {"seen": [], "prices": []})
        first_run = not st["seen"]

        try:
            items = vinted.search(name, s.get("price_to"), s.get("brand_ids"))
        except Exception as e:
            print(f"[{name}] error: {e}")
            continue

        seen = set(st["seen"])
        new = [i for i in items if i["id"] not in seen]
        print(f"[{name}] {len(items)} results, {len(new)} new")

        # only keep listings from the brand(s) you want, so other brands' items
        # neither alert you nor skew the "usual price"
        brands = [b.lower() for b in s.get("brands", defaults.get("brands", []))]

        # oldest first so price history builds up in order
        for item in reversed(new):
            if brands and not any(b in item["brand"].lower() for b in brands):
                st["seen"].append(item["id"])
                continue
            reason = None if first_run else evaluate(item, st["prices"], s, defaults)
            if reason:
                alerts += 1
                print(f"  DEAL: {item['title']} £{item['price']:g} ({reason})")
                if send:
                    send_telegram(item, reason, name)
            if item["price"] is not None:
                st["prices"].append(item["price"])
            st["seen"].append(item["id"])

        if first_run:
            print(f"[{name}] first run: learned {len(new)} prices, no alerts sent")

        st["prices"] = st["prices"][-history_size:]
        st["seen"] = st["seen"][-2000:]
        time.sleep(2)  # be gentle between searches

    return alerts


# ---------- Telegram ----------

def send_telegram(item, reason, search_name):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("  (Telegram not configured, skipping send)")
        return

    total = f" (£{item['total']:.2f} inc. fees)" if item.get("total") else ""
    details = " · ".join(x for x in [item["brand"], item["size"], item["condition"]] if x)
    text = (
        f"🔥 <b>{escape(item['title'])}</b>\n"
        f"£{item['price']:.2f}{total}\n"
        f"{escape(details)}\n"
        f"📉 {escape(reason)}\n"
        f"🔎 {escape(search_name)}\n"
        f"{item['url']}"
    )
    api = f"https://api.telegram.org/bot{token}"
    try:
        if item.get("photo"):
            r = http.post(f"{api}/sendPhoto", data={
                "chat_id": chat_id, "photo": item["photo"],
                "caption": text, "parse_mode": "HTML"}, timeout=20)
            if r.status_code == 200:
                return
        http.post(f"{api}/sendMessage", data={
            "chat_id": chat_id, "text": text, "parse_mode": "HTML"}, timeout=20)
    except Exception as e:
        print(f"  Telegram error: {e}")


def escape(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------- main ----------

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--loop", type=int, metavar="SECONDS", help="keep running, checking every N seconds")
    p.add_argument("--dry-run", action="store_true", help="print deals but don't send to Telegram")
    p.add_argument("--test-telegram", action="store_true", help="send a test message and exit")
    args = p.parse_args()

    if args.test_telegram:
        send_telegram({"title": "Test listing", "price": 10.0, "total": 11.2, "brand": "Orlebar Brown",
                       "size": "M", "condition": "Very good", "url": "https://www.vinted.co.uk",
                       "photo": None}, "this is a test", "test")
        print("Sent (check Telegram).")
        return

    cfg = yaml.safe_load(CONFIG_FILE.read_text())
    while True:
        state = load_state()
        try:
            n = run_once(cfg, state, send=not args.dry_run)
            print(f"Done: {n} deal(s)")
        except Exception as e:
            print(f"Run failed: {e}")
            if not args.loop:
                save_state(state)
                sys.exit(1)
        save_state(state)
        if not args.loop:
            break
        time.sleep(args.loop)


if __name__ == "__main__":
    main()
