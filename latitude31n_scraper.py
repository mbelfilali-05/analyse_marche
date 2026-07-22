#!/usr/bin/env python3
"""
latitude31n_scraper.py
======================
Listing-only scraper for latitude31n.com (WooCommerce / WordPress, Savoy theme).

WHY listing-only:
    We read the paginated Shop pages and pull what a product CARD exposes:
    name, url, price (single / range / sale), on_sale, star rating, in_stock, type.
    We do NOT open each product page, so review_count / sku / n_images / dimensions
    come back EMPTY. That is the deliberate trade-off you chose: fast, gentle on the
    server, good enough for a category + price + naming snapshot.

WHAT it is good for (per the Morazon analysis):
    - Export category & USD price landscape for crafts Morazon might add later.
    - SEO-rich product naming to mine as a keyword bank.
    NOT a like-for-like price comparison with Morazon's leather goods — Latitude 31n
    sells woven decor, not leather. Only 'floor-cushions-poufs' and 'handbags-baskets'
    genuinely overlap.

ETHICS / POLITENESS (do not remove):
    - Checks robots.txt before crawling and obeys it.
    - One request every DELAY seconds (default 2.5s). Never parallel.
    - Identifies itself honestly in the User-Agent (put a real contact in UA_CONTACT).
    - Public listing pages only. Never touches /cart/, /checkout/, /my-account/,
      or ?add-to-cart= URLs.
    - Also read their Terms + Legal pages once, manually:
        https://www.latitude31n.com/en/terms-sales-conditions/
        https://www.latitude31n.com/en/legal-notice/

USAGE:
    pip install requests beautifulsoup4
    python latitude31n_scraper.py --selftest        # verify parsers, no network
    python latitude31n_scraper.py --limit 1         # crawl only the first shop page
    python latitude31n_scraper.py                    # full crawl -> latitude31n_raw.csv

Output columns are IDENTICAL to marrakeche_bags_and_poufs_clean.csv so the two files
concatenate. Columns that need a product-page visit or your cleaning step are left blank.
When you combine the two datasets, add a 'brand' column yourself (marrakeche / latitude31n).
"""

import argparse
import csv
import re
import sys
import time
import urllib.robotparser
from datetime import date
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

# ----------------------------------------------------------------------------
# CONFIG
# ----------------------------------------------------------------------------
BASE = "https://www.latitude31n.com"
SHOP_URL = f"{BASE}/en/shop/"                 # WooCommerce lists ALL products here
DELAY = 2.5                                    # seconds between requests (be gentle)
TIMEOUT = 20
MAX_PAGES = 60                                 # safety stop
UA_CONTACT = "youremail@example.com"           # <-- put a real contact here
USER_AGENT = (
    f"MorazonResearchBot/1.0 (market research; contact {UA_CONTACT}) "
    "python-requests"
)
OUT_CSV = "latitude31n_raw.csv"

# Column order copied EXACTLY from marrakeche_bags_and_poufs_clean.csv
COLUMNS = [
    "sku", "product_name", "type", "categories", "primary_category",
    "price_min_usd", "price_max_usd", "on_sale", "rating", "review_count",
    "in_stock", "material", "color", "shape", "craft_technique", "n_images",
    "tags", "url", "scraped_at", "material_group", "item_type",
]

# Fields we cannot get from a listing card (need a product page) or that belong to
# your cleaning/enrichment step. Left blank on purpose.
BLANK_FIELDS = {
    "sku", "primary_category", "review_count", "n_images", "tags",
    "material", "color", "shape", "craft_technique", "material_group", "item_type",
}

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": USER_AGENT})


# ----------------------------------------------------------------------------
# PARSING HELPERS  (these are what --selftest exercises)
# ----------------------------------------------------------------------------
MONEY_RE = re.compile(r"\$\s*([\d\.,]+)")
RATING_RE = re.compile(r"Rated\s*([\d.]+)\s*out of\s*5", re.I)


def _to_float(num_str):
    """'1,270' -> 1270.0 ; '129.00' -> 129.0"""
    return float(num_str.replace(",", ""))


def parse_price(price_el):
    """
    Return (price_min, price_max, on_sale) from a WooCommerce '.price' element.

    Handles the three shapes seen on latitude31n:
      single:  $62
      range:   $39 – $130
      sale:    <del>$78</del> <ins>$52</ins>   (on_sale=True, use the <ins> value)
    """
    if price_el is None:
        return (None, None, False)

    on_sale = price_el.find("del") is not None
    # On a sale, the CURRENT price is inside <ins>; otherwise use the whole element.
    scope = price_el.find("ins") if on_sale and price_el.find("ins") else price_el

    # Prefer the structured .amount spans; fall back to regex on raw text.
    amounts = [a.get_text(" ", strip=True) for a in scope.select(".amount")]
    text = " ".join(amounts) if amounts else scope.get_text(" ", strip=True)

    nums = [_to_float(m) for m in MONEY_RE.findall(text)]
    if not nums:
        return (None, None, on_sale)
    return (min(nums), max(nums), on_sale)


def parse_rating(card):
    """Star rating from a card, or 0.0 if the card shows no stars."""
    star = card.select_one(".star-rating")
    if not star:
        return 0.0
    # Rating sits in the title attribute ("Rated 5.00 out of 5") or the inner text.
    hay = star.get("title", "") or star.get_text(" ", strip=True)
    m = RATING_RE.search(hay)
    return float(m.group(1)) if m else 0.0


def parse_type(card):
    """WooCommerce puts product-type-* on the <li>. simple / variable / etc."""
    classes = card.get("class", [])
    for c in classes:
        if c.startswith("product-type-"):
            return c.replace("product-type-", "")
    return ""


def parse_in_stock(card):
    """<li> carries 'instock' or 'outofstock'. Default to in-stock if unmarked."""
    classes = card.get("class", [])
    if "outofstock" in classes:
        return False
    return True  # 'instock' or unmarked


def category_from_url(url):
    """
    Derive a category label from the URL path, e.g.
      /en/home-accessories/vases-planters/woven-palm-leaf-vase/
        -> 'Home Accessories | Vases Planters'
    Not the exact display name, but usable; you refine it in cleaning.
    """
    parts = [p for p in urlparse(url).path.split("/") if p]
    # drop leading language code ('en') and the trailing product slug
    if parts and parts[0] in ("en", "fr"):
        parts = parts[1:]
    cats = parts[:-1] if len(parts) > 1 else parts
    pretty = [seg.replace("-", " ").title() for seg in cats]
    return " | ".join(pretty)


def parse_card(card):
    """Turn one WooCommerce product <li> into a row dict, or None if unparseable."""
    link = card.select_one("a.woocommerce-LoopProduct-link, a[href]")
    title_el = card.select_one(
        ".woocommerce-loop-product__title, h2, h3"
    )
    if not link or not title_el:
        return None

    url = urljoin(BASE, link.get("href", "").split("?")[0])
    name = title_el.get_text(" ", strip=True)
    pmin, pmax, on_sale = parse_price(card.select_one(".price"))

    row = {c: "" for c in COLUMNS}
    row.update({
        "product_name": name,
        "type": parse_type(card),
        "categories": category_from_url(url),
        "price_min_usd": pmin if pmin is not None else "",
        "price_max_usd": pmax if pmax is not None else "",
        "on_sale": on_sale,
        "rating": parse_rating(card),
        "review_count": "",             # product page only
        "in_stock": parse_in_stock(card),
        "url": url,
        "scraped_at": date.today().isoformat(),
    })
    for f in BLANK_FIELDS:
        row.setdefault(f, "")
    return row


def parse_listing_page(html):
    """Return (list_of_rows, has_next_page) for one shop page."""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("li.product")
    rows = [r for r in (parse_card(c) for c in cards) if r]
    next_link = soup.select_one("a.next.page-numbers, .next.page-numbers")
    return rows, (next_link is not None)


# ----------------------------------------------------------------------------
# NETWORK
# ----------------------------------------------------------------------------
def robots_allows(url):
    """Fetch robots.txt and check our UA is allowed to crawl `url`."""
    rp = urllib.robotparser.RobotFileParser()
    rp.set_url(urljoin(BASE, "/robots.txt"))
    try:
        rp.read()
    except Exception as e:
        print(f"[warn] could not read robots.txt ({e}); proceeding cautiously.")
        return True
    return rp.can_fetch(USER_AGENT, url)


def fetch(url, tries=3):
    """GET with polite delay + simple backoff. Returns HTML text or None."""
    for attempt in range(1, tries + 1):
        try:
            r = SESSION.get(url, timeout=TIMEOUT)
            if r.status_code == 200:
                return r.text
            if r.status_code == 404:
                return None
            print(f"[warn] {r.status_code} on {url} (try {attempt})")
        except requests.RequestException as e:
            print(f"[warn] {e} on {url} (try {attempt})")
        time.sleep(DELAY * attempt)   # back off progressively
    return None


def crawl(limit=None):
    """Walk paginated /en/shop/ and collect deduped rows."""
    if not robots_allows(SHOP_URL):
        print(f"[stop] robots.txt disallows crawling {SHOP_URL}. Aborting.")
        return []

    rows_by_url = {}
    page = 1
    while page <= MAX_PAGES:
        page_url = SHOP_URL if page == 1 else f"{SHOP_URL}page/{page}/"
        print(f"[fetch] page {page}: {page_url}")
        html = fetch(page_url)
        if html is None:
            break
        rows, has_next = parse_listing_page(html)
        if not rows:
            break
        for row in rows:
            rows_by_url.setdefault(row["url"], row)  # dedupe by URL
        print(f"        +{len(rows)} cards (total unique: {len(rows_by_url)})")

        if limit and page >= limit:
            break
        if not has_next:
            break
        page += 1
        time.sleep(DELAY)

    return list(rows_by_url.values())


def write_csv(rows, path=OUT_CSV):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for row in rows:
            w.writerow({c: row.get(c, "") for c in COLUMNS})
    print(f"[done] wrote {len(rows)} rows -> {path}")


# ----------------------------------------------------------------------------
# SELF TEST  (no network) — real card snippets captured from the live site
# ----------------------------------------------------------------------------
SELFTEST_HTML = """
<li class="product product-type-simple instock">
  <a class="woocommerce-LoopProduct-link" href="/en/home-accessories/decorative-accents/blanket-ladder/"></a>
  <h3 class="woocommerce-loop-product__title">Black Blanket Ladder</h3>
  <span class="price"><span class="woocommerce-Price-amount amount">$62</span></span>
</li>
<li class="product product-type-variable instock">
  <a class="woocommerce-LoopProduct-link" href="/en/home-accessories/vases-planters/wicker-vase/"></a>
  <h3 class="woocommerce-loop-product__title">Large Wicker Vase</h3>
  <span class="price">
    <span class="woocommerce-Price-amount amount">$39</span> &ndash;
    <span class="woocommerce-Price-amount amount">$130</span>
  </span>
</li>
<li class="product product-type-simple instock">
  <a class="woocommerce-LoopProduct-link" href="/en/home-accessories/wooden-candlesticks/"></a>
  <h3 class="woocommerce-loop-product__title">Wooden Candlestick Trio</h3>
  <div class="star-rating" title="Rated 4.50 out of 5"></div>
  <span class="price">
    <del><span class="woocommerce-Price-amount amount">$78</span></del>
    <ins><span class="woocommerce-Price-amount amount">$52</span></ins>
  </span>
</li>
<li class="product product-type-variable instock">
  <a class="woocommerce-LoopProduct-link" href="/en/home-accessories/cacti/cactus-lamp/"></a>
  <h3 class="woocommerce-loop-product__title">Cactus Lamp</h3>
  <div class="star-rating">Rated 5.00 out of 5</div>
  <span class="price">
    <span class="woocommerce-Price-amount amount">$75</span> &ndash;
    <span class="woocommerce-Price-amount amount">$91</span>
  </span>
</li>
"""

def selftest():
    rows, _ = parse_listing_page(SELFTEST_HTML)
    assert len(rows) == 4, f"expected 4 rows, got {len(rows)}"

    r0 = rows[0]
    assert r0["product_name"] == "Black Blanket Ladder"
    assert r0["price_min_usd"] == 62.0 and r0["price_max_usd"] == 62.0
    assert r0["on_sale"] is False
    assert r0["type"] == "simple"
    assert r0["rating"] == 0.0
    assert r0["in_stock"] is True
    assert r0["categories"] == "Home Accessories | Decorative Accents"
    assert r0["url"] == "https://www.latitude31n.com/en/home-accessories/decorative-accents/blanket-ladder/"

    r1 = rows[1]
    assert r1["price_min_usd"] == 39.0 and r1["price_max_usd"] == 130.0
    assert r1["type"] == "variable"

    r2 = rows[2]  # sale item: current price is the <ins> value
    assert r2["on_sale"] is True
    assert r2["price_min_usd"] == 52.0 and r2["price_max_usd"] == 52.0
    assert r2["rating"] == 4.5

    r3 = rows[3]
    assert r3["rating"] == 5.0
    assert r3["price_min_usd"] == 75.0 and r3["price_max_usd"] == 91.0

    print("selftest OK — parsers handle single / range / sale prices, ratings, "
          "type, stock, and URL-derived categories.")


# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Listing-only scraper for latitude31n.com")
    ap.add_argument("--selftest", action="store_true", help="run parser tests, no network")
    ap.add_argument("--limit", type=int, default=None, help="max shop pages to crawl")
    ap.add_argument("--out", default=OUT_CSV, help="output CSV path")
    args = ap.parse_args()

    if args.selftest:
        selftest()
        return

    if UA_CONTACT == "youremail@example.com":
        print("[note] Set UA_CONTACT to a real email before a full crawl — it's the "
              "polite thing to do and lets the site owner reach you.\n")

    rows = crawl(limit=args.limit)
    if rows:
        write_csv(rows, args.out)
    else:
        print("[done] no rows collected.")


if __name__ == "__main__":
    main()
