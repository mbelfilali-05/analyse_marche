#!/usr/bin/env python3
"""
scrape_products.py  —  PHASE 2 of 2
===================================
Read links.txt (from harvest_links.py), open each product page, extract the full
field set, and write rows to a CSV. Failures are set aside and retried
sequentially (NOT in parallel); whatever still fails lands in failed_links.txt.

Fields we get from a product page that the listing cards did NOT have:
    review_count, sku, in_stock (reliable), tags, n_images, and the
    Weight/Height/Dimensions attributes table -> the 'attributes' column
    (that's your Track C dimensions data).

Output columns match marrakeche_bags_and_poufs_clean.csv, PLUS one trailing
'attributes' column. pandas.concat still lines up by column name — marrakeche
rows just get NaN in 'attributes'. Add a 'brand' column yourself when combining.

RESUME: if the output CSV already has rows, their URLs are skipped, so you can
Ctrl-C and re-run without redoing work.

USAGE:
    python scrape_products.py --selftest                 # verify parsers, no network
    python scrape_products.py --links links.txt --limit 3   # try 3 products
    python scrape_products.py --links links.txt          # full run -> latitude31n_products.csv
    # to retry leftovers later:
    python scrape_products.py --links failed_links.txt
"""

import argparse
import csv
import os
import random
import re
import time
import urllib.robotparser
from datetime import date
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE = "https://www.latitude31n.com"
OUT_CSV = "latitude31n_products.csv"
FAILED_FILE = "failed_links.txt"
MIN_DELAY, MAX_DELAY = 3, 8
TIMEOUT = 20
RETRY_ROUNDS = 2                      # automatic sequential retry passes over failures
UA_CONTACT = "mbelfilali14@gmail.com"  # <-- real email before a full run
USER_AGENT = (
    f"MorazonResearchBot/1.0 (student market research; contact {UA_CONTACT}) "
    "python-requests"
)

# NOTE ON COLUMN NAMES: your marrakeche file used price_min_usd / price_max_usd
# because it was scraped in USD. This scrape is in MAD, so USD-named columns would
# LIE about the numbers. We use currency-neutral price_min / price_max plus an
# explicit 'currency' column. To combine the two datasets later, rename marrakeche's
# columns (price_min_usd -> price_min, price_max_usd -> price_max) and add
# currency="USD" to it. Then you have one clean schema with a currency flag, and you
# convert only when you actually need to compare across currencies.
COLUMNS = [
    "sku", "product_name", "type", "categories", "primary_category",
    "price_min", "price_max", "currency", "on_sale", "rating", "review_count",
    "in_stock", "material", "color", "shape", "craft_technique", "n_images",
    "tags", "url", "scraped_at", "material_group", "item_type",
    "attributes",   # trailing extra: Weight/Height/etc from the product page
]
# Enrichment columns you derive in YOUR cleaning step — left blank here.
BLANK = {"primary_category", "material", "color", "shape",
         "craft_technique", "material_group", "item_type"}

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": USER_AGENT})

# Money: matches "$75" (USD) OR "495DH" / "1 990 DH" / "495 MAD" (Moroccan Dirham).
# Group 1 = the $ amount; group 2 = the DH/MAD amount (whichever side fired).
MONEY_RE = re.compile(r"\$\s*([\d\s.,]+)|([\d][\d\s.,]*?)\s*(?:DH|MAD|درهم)", re.I)
# Rating: English "Rated 4.5 out of 5" OR French "Noté 4,5 sur 5" / "Note 4,5 sur 5".
RATING_RE = re.compile(r"(?:Rated|Not[eé])\s*([\d.,]+)\s*(?:out of|sur)\s*5", re.I)
# Review count: a number directly before the count word, EN or FR.
REVIEW_RE = re.compile(
    r"(\d+)\s*(?:avis|notation|customer\s+review|customer\s+rating|reviews?|ratings?)",
    re.I,
)


# ---------------------------------------------------------------- parsers ----
def _num(raw):
    """
    '405' -> 405.0 ; '1 990' -> 1990.0 ; '1.990' -> 1990.0 ; '2,00' -> 2.0.
    Handles Moroccan/European thousands separators and decimal commas.
    """
    s = raw.replace("\u00a0", "").replace(" ", "").strip()   # drop spaces/NBSP
    if not s:
        return None
    # trailing ",dd" or ".dd" = a decimal; anything else is a thousands separator
    m = re.search(r"[.,](\d{1,2})$", s)
    if m and len(m.group(1)) <= 2 and not re.search(r"[.,]\d{3}(?:[.,]|$)", s[:m.start()] + "x"):
        head = re.sub(r"[.,]", "", s[:m.start()])
        return float(f"{head}.{m.group(1)}")
    return float(re.sub(r"[.,\s]", "", s))   # pure integer with grouped separators


def parse_price(price_el):
    """Return (price_min, price_max, currency, on_sale).

    On a sale, WooCommerce wraps the OLD price in <del> and the CURRENT price in
    <ins> — we read the <ins> so we capture what the customer actually pays.
    A price range ("405DH – 585DH") yields two numbers -> min and max.
    """
    if price_el is None:
        return (None, None, "", False)
    on_sale = price_el.find("del") is not None
    scope = price_el.find("ins") if on_sale and price_el.find("ins") else price_el
    amounts = [a.get_text(" ", strip=True) for a in scope.select(".amount")]
    text = " ".join(amounts) if amounts else scope.get_text(" ", strip=True)

    nums, currency = [], ""
    for usd, mad in MONEY_RE.findall(text):
        if usd:
            n = _num(usd); currency = currency or "USD"
        else:
            n = _num(mad); currency = currency or "MAD"
        if n is not None:
            nums.append(n)
    if not nums:
        return (None, None, currency, on_sale)
    return (min(nums), max(nums), currency, on_sale)


def parse_product(html, url):
    """Parse one product page into a row dict. Returns None if it isn't a product."""
    soup = BeautifulSoup(html, "html.parser")

    # IMPORTANT: scope to the main product summary so we don't accidentally read
    # prices/ratings from the "You may also like" / "Related products" blocks.
    summary = soup.select_one("div.summary.entry-summary") or soup.select_one(".summary")
    title_el = soup.select_one("h1.product_title") or (summary and summary.select_one("h1"))
    if not title_el:
        return None

    row = {c: "" for c in COLUMNS}
    row["product_name"] = title_el.get_text(" ", strip=True)
    row["url"] = url
    row["scraped_at"] = date.today().isoformat()

    # price + currency (from the summary only)
    price_el = summary.select_one(".price") if summary else None
    pmin, pmax, currency, on_sale = parse_price(price_el)
    row["price_min"] = pmin if pmin is not None else ""
    row["price_max"] = pmax if pmax is not None else ""
    row["currency"] = currency          # expect "MAD" when run from Morocco
    row["on_sale"] = on_sale

    # rating + review_count. FR: "Noté 5,00 sur 5 basé sur 1 notation client (1 avis client)"
    #                        EN: "Rated 5.00 out of 5 based on 1 customer rating"
    rating_block = summary.select_one(".woocommerce-product-rating") if summary else None
    if rating_block:
        star = rating_block.select_one(".star-rating")
        hay = (star.get("title", "") or star.get_text(" ", strip=True)) if star else ""
        m = RATING_RE.search(hay) or RATING_RE.search(rating_block.get_text(" ", strip=True))
        row["rating"] = float(m.group(1).replace(",", ".")) if m else 0.0   # FR uses "5,00"
        cnt_el = rating_block.select_one(".count")
        if cnt_el and cnt_el.get_text(strip=True).isdigit():
            row["review_count"] = int(cnt_el.get_text(strip=True))
        else:
            rm = REVIEW_RE.search(rating_block.get_text(" ", strip=True))
            row["review_count"] = int(rm.group(1)) if rm else 0
    else:
        row["rating"] = 0.0
        row["review_count"] = 0

    # product type (simple / variable) from the <body>/product classes
    prod = soup.select_one("div.product[class]") or soup.select_one("[class*=product-type-]")
    row["type"] = ""
    if prod:
        for c in prod.get("class", []):
            if c.startswith("product-type-"):
                row["type"] = c.replace("product-type-", "")
                break

    # stock: prefer the og meta, fall back to the summary .stock text
    meta_av = soup.find("meta", attrs={"property": "product:availability"})
    if meta_av and meta_av.get("content"):
        row["in_stock"] = "instock" in meta_av["content"].lower()
    else:
        stock_el = summary.select_one(".stock") if summary else None
        stock_txt = stock_el.get_text(" ", strip=True).lower() if stock_el else ""
        row["in_stock"] = "out of stock" not in stock_txt

    # SKU: EN "N/A" or FR "ND" (Non Disponible) -> blank. These products mostly
    # have no SKU, which is why data-product-id is your real join key (grab it in
    # the harvest step if you want a stable key across weekly scrapes).
    sku_el = soup.select_one(".sku")
    sku = sku_el.get_text(" ", strip=True) if sku_el else ""
    row["sku"] = "" if sku.upper() in ("", "N/A", "ND") else sku

    # categories + tags (the "posted_in" / "tagged_as" spans near the SKU)
    cats = soup.select(".posted_in a")
    row["categories"] = " | ".join(a.get_text(" ", strip=True) for a in cats)
    tags = soup.select(".tagged_as a")
    row["tags"] = " | ".join(a.get_text(" ", strip=True) for a in tags)

    # image count (gallery thumbnails)
    imgs = soup.select(".woocommerce-product-gallery__image")
    if not imgs:
        imgs = soup.select(".woocommerce-product-gallery figure img")
    row["n_images"] = len(imgs)

    # attributes table (Weight, Height, Dimensions, ...) -> "Height: ...; Weight: ..."
    attrs = []
    for tr in soup.select("table.woocommerce-product-attributes tr, table.shop_attributes tr"):
        label = tr.select_one("th")
        val = tr.select_one("td")
        if label and val:
            attrs.append(f"{label.get_text(' ', strip=True)}: {val.get_text(' ', strip=True)}")
    row["attributes"] = "; ".join(attrs)

    for b in BLANK:
        row[b] = ""
    return row


# ---------------------------------------------------------------- network ----
def polite_sleep():
    time.sleep(random.uniform(MIN_DELAY, MAX_DELAY))


def robots_allows(url):
    rp = urllib.robotparser.RobotFileParser()
    rp.set_url(urljoin(BASE, "/robots.txt"))
    try:
        rp.read()
    except Exception:
        return True
    return rp.can_fetch(USER_AGENT, url)


def fetch(url, tries=3):
    for attempt in range(1, tries + 1):
        try:
            r = SESSION.get(url, timeout=TIMEOUT)
            if r.status_code == 200:
                return r.text
            if r.status_code == 404:
                return None
            if r.status_code == 429:
                print("[warn] 429 rate-limited — raise MIN_DELAY if this repeats.")
            print(f"[warn] {r.status_code} on {url} (try {attempt})")
        except requests.RequestException as e:
            print(f"[warn] {e} on {url} (try {attempt})")
        time.sleep(random.uniform(MIN_DELAY, MAX_DELAY) * attempt)
    return None


def load_done_urls(path):
    if not os.path.exists(path):
        return set()
    with open(path, newline="", encoding="utf-8") as f:
        return {r["url"] for r in csv.DictReader(f) if r.get("url")}


def append_rows(rows, path):
    new_file = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        if new_file:
            w.writeheader()
        for row in rows:
            w.writerow({c: row.get(c, "") for c in COLUMNS})


def scrape_one(url):
    """Fetch + parse a single URL. Raises on any failure so the caller can retry."""
    html = fetch(url)
    if html is None:
        raise RuntimeError("fetch failed")
    row = parse_product(html, url)
    if row is None:
        raise RuntimeError("not a product page")
    return row


def run(links, out_csv, limit=None):
    if links and not robots_allows(links[0]):
        print("[stop] robots.txt disallows these product URLs. Aborting.")
        return

    done = load_done_urls(out_csv)
    todo = [u for u in links if u not in done]
    if limit:
        todo = todo[:limit]
    print(f"[start] {len(links)} links, {len(done)} already done, {len(todo)} to fetch.")

    pending = todo
    for rnd in range(RETRY_ROUNDS + 1):        # 1 main pass + RETRY_ROUNDS retries
        if not pending:
            break
        if rnd > 0:
            print(f"[retry] round {rnd}: {len(pending)} failed link(s).")
        failures = []
        for i, url in enumerate(pending, 1):
            print(f"  ({i}/{len(pending)}) {url}")
            try:
                row = scrape_one(url)
                append_rows([row], out_csv)     # write as we go (crash-safe)
            except Exception as e:
                print(f"      [fail] {e}")
                failures.append(url)
            polite_sleep()
        pending = failures

    # whatever is still unresolved -> failed_links.txt for a manual look
    if pending:
        with open(FAILED_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(pending) + "\n")
        print(f"[done] {len(pending)} link(s) still failing -> {FAILED_FILE}")
    else:
        print("[done] all links scraped, no failures.")


# ---------------------------------------------------------------- selftest ---
# A FRENCH product page in DIRHAMS, with a ON-SALE price (del/ins) and a decoy
# related-products price — to prove we read MAD, French text, the sale price, and
# only the main summary. Also tests two price-format edge cases via _num below.
SELFTEST_HTML = """
<div class="product product-type-variable">
  <div class="summary entry-summary">
    <h1 class="product_title">Sac panier – Mistral</h1>
    <div class="woocommerce-product-rating">
      <div class="star-rating" title="Noté 5,00 sur 5"></div>
      <span>basé sur 2 notations client</span>
      <a href="#reviews" class="woocommerce-review-link">(<span class="count">2</span> avis client)</a>
    </div>
    <p class="price">
      <del><span class="woocommerce-Price-amount amount">495DH</span></del>
      <ins><span class="woocommerce-Price-amount amount">315DH</span></ins>
    </p>
    <div class="product_meta">
      <span class="sku_wrapper">UGS : <span class="sku">ND</span></span>
      <span class="posted_in">Catégories : <a href="#">Sacs et paniers marocains</a>, <a href="#">Accessoires mode</a></span>
      <span class="tagged_as">Étiquettes : <a href="#">osier</a>, <a href="#">rotin</a></span>
    </div>
  </div>
  <table class="woocommerce-product-attributes shop_attributes">
    <tr><th>Dimensions</th><td>env. 30x50xh28 cm</td></tr>
  </table>
  <div class="woocommerce-product-gallery__image"></div>
  <div class="woocommerce-product-gallery__image"></div>
  <div class="woocommerce-product-gallery__image"></div>
  <meta property="product:availability" content="instock">
  <section class="related products">
    <p class="price"><span class="amount">9999DH</span></p>  <!-- decoy, must be ignored -->
  </section>
</div>
"""

def selftest():
    # number-format edge cases
    assert _num("405") == 405.0
    assert _num("1 990") == 1990.0
    assert _num("1.990") == 1990.0
    assert _num("2,00") == 2.0

    row = parse_product(SELFTEST_HTML, "https://www.latitude31n.com/fr/mode-et-accessoires/sacs-paniers/sac-panier/")
    assert row["product_name"] == "Sac panier – Mistral"
    # on sale -> reads the <ins> (315), not the <del> (495); currency detected as MAD
    assert row["price_min"] == 315.0 and row["price_max"] == 315.0, row
    assert row["currency"] == "MAD", row["currency"]
    assert row["on_sale"] is True
    assert row["rating"] == 5.0                    # "Noté 5,00 sur 5" -> 5.0
    assert row["review_count"] == 2, row["review_count"]
    assert row["type"] == "variable"
    assert row["in_stock"] is True
    assert row["sku"] == ""                        # "ND" -> blank
    assert row["categories"] == "Sacs et paniers marocains | Accessoires mode"
    assert row["tags"] == "osier | rotin"
    assert row["n_images"] == 3
    assert "Dimensions: env. 30x50" in row["attributes"]
    print("selftest OK — MAD prices, French text, sale price (315 not 495), "
          "ignored the 9999DH decoy, review_count, ND->blank SKU, dimensions.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--links", default="links.txt")
    ap.add_argument("--out", default=OUT_CSV)
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    if args.selftest:
        selftest()
        return

    if UA_CONTACT == "youremail@example.com":
        print("[note] set UA_CONTACT to a real email before a full run.\n")

    with open(args.links, encoding="utf-8") as f:
        links = [ln.strip() for ln in f if ln.strip()]
    run(links, args.out, limit=args.limit)


if __name__ == "__main__":
    main()
