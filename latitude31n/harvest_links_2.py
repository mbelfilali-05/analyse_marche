#!/usr/bin/env python3
"""
harvest_links.py  —  PHASE 1 of 2
=================================
Walk the paginated WooCommerce shop and collect EVERY product URL into links.txt.
This replaces copying links by hand. You use Inspect once to confirm the selector;
the script does the page-to-page stepping for you.

The pattern (this is "crawling"):
    fetch page -> pull product links -> find the "next page" link ->
    if it exists, go there and repeat -> if not, stop.

USAGE:
    pip install requests beautifulsoup4
    python harvest_links.py --selftest      # verify link extraction, no network
    python harvest_links.py --limit 1       # test on the first shop page only
    python harvest_links.py                  # full run -> links.txt

Politeness (keep it): robots.txt gate, honest User-Agent, random 3-8s delay,
one request at a time.
"""

import argparse
import random
import time
import urllib.robotparser
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE = "https://www.latitude31n.com"
# IMPORTANT — robots.txt: the site disallows /fr/mode-et-accessoires/ (all bags &
# fashion) for non-Google bots, so the sacs-paniers category and its product pages
# are OFF-LIMITS to this scraper. Also blocked: cushions, rugs, cacti, sales,
# custom orders, mirrors. For the bag data (the Morazon overlap), collect it by
# hand in your browser or ask the owner — do NOT scrape a disallowed path.
#
# Default below is an ALLOWED category (storage baskets). Other allowed starts:
#   /fr/paniers-rangements/            (storage baskets)
#   /fr/table-cuisine/                 (tableware)
#   /fr/decoration-maison/vases-cache-pots/  (vases & planters)
# The robots.txt gate in harvest() will still verify before crawling.
START_URL = f"{BASE}/fr/paniers-rangements/"
OUT_FILE = "links.txt"
MIN_DELAY, MAX_DELAY = 3, 8          # random gap between requests (seconds)
TIMEOUT = 20
MAX_PAGES = 60                        # safety stop
UA_CONTACT = "mbelfilali14@gmail.com"  # <-- put a real email here before a full run
USER_AGENT = (
    f"MorazonResearchBot/1.0 (student market research; contact {UA_CONTACT}) "
    "python-requests"
)

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": USER_AGENT})


def polite_sleep():
    time.sleep(random.uniform(MIN_DELAY, MAX_DELAY))


def robots_allows(url):
    rp = urllib.robotparser.RobotFileParser()
    rp.set_url(urljoin(BASE, "/robots.txt"))
    try:
        rp.read()
    except Exception as e:
        print(f"[warn] could not read robots.txt ({e}); proceeding cautiously.")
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
            # 429 = "you're going too fast" -> back off hard and slow down.
            if r.status_code == 429:
                print("[warn] 429 rate-limited — backing off. Consider raising MIN_DELAY.")
            print(f"[warn] {r.status_code} on {url} (try {attempt})")
        except requests.RequestException as e:
            print(f"[warn] {e} on {url} (try {attempt})")
        time.sleep(random.uniform(MIN_DELAY, MAX_DELAY) * attempt)
    return None


def product_link(card):
    """
    The <li class="product"> holds several <a> tags: the thumbnail link (the one
    we want), a wishlist button (href="#"), and title/action links. We target the
    thumbnail link by its class, then fall back to WooCommerce's standard class,
    then to the first <a> with a REAL href (never href="#").
    """
    a = (card.select_one("a.nm-shop-loop-thumbnail-link")
         or card.select_one("a.woocommerce-LoopProduct-link"))
    if a and a.get("href"):
        return a
    for a in card.select("a[href]"):
        href = a.get("href", "")
        if href and href != "#" and "add-to-cart" not in href:
            return a
    return None


def extract_links(html):
    """Return (product_urls_on_this_page, has_next_page)."""
    soup = BeautifulSoup(html, "html.parser")
    urls = []
    for card in soup.select("li.product"):
        a = product_link(card)
        if not a:
            continue
        clean = urljoin(BASE, a["href"].split("?")[0])  # drop query strings
        urls.append(clean)
    has_next = soup.select_one("a.next.page-numbers, .next.page-numbers") is not None
    return urls, has_next


def harvest(start_url=START_URL, limit=None):
    """
    Walk `start_url` and its /page/N/ pages, collecting product links.

    Stop rule (robust): we keep advancing pages until a page adds ZERO new
    product links. That reliably catches your 2-page category and stops at the
    (empty/nonexistent) page 3 — without trusting the theme's 'next' arrow markup,
    which is customized here (nm-* classes) and may not use the standard class.
    """
    if not start_url.endswith("/"):
        start_url += "/"
    if not robots_allows(start_url):
        print(f"[stop] robots.txt disallows {start_url}. Aborting.")
        return []

    seen = []          # keep insertion order, dedupe
    seen_set = set()
    page = 1
    while page <= MAX_PAGES:
        page_url = start_url if page == 1 else f"{start_url}page/{page}/"
        print(f"[fetch] page {page}: {page_url}")
        html = fetch(page_url)
        if html is None:                       # 404 or repeated failure -> done
            print("        no page here — stopping.")
            break

        urls, has_next = extract_links(html)
        if not urls:                           # empty listing -> done
            print("        no products on this page — stopping.")
            break

        new = 0
        for u in urls:
            if u not in seen_set:
                seen_set.add(u)
                seen.append(u)
                new += 1
        print(f"        {len(urls)} cards (+{new} new, {len(seen)} total) "
              f"[next-arrow seen: {has_next}]")

        if new == 0:                           # page just repeated earlier products
            print("        no NEW products — reached the end.")
            break
        if limit and page >= limit:
            break

        page += 1
        polite_sleep()
    return seen


# --- self test: no network, using the REAL theme DOM you inspected -----------
# The wishlist <a href="#"> is a decoy — the scraper must skip it and take the
# thumbnail link. /fr/ URLs (French pages -> MAD prices from your Morocco IP).
SELFTEST_HTML = """
<ul class="products">
  <li class="product type-product post-37734 status-publish first instock
             product_cat-mode-et-accessoires product_cat-sacs-paniers
             product-type-variable" data-product-id="37734">
    <div class="nm-shop-loop-product-wrap">
      <div class="nm-shop-loop-thumbnail">
        <a href="https://www.latitude31n.com/fr/mode-et-accessoires/panier-franges/?src=grid"
           class="nm-shop-loop-thumbnail-link woocommerce-LoopProduct-link"></a>
      </div>
      <div class="nm-shop-loop-details">
        <a href="#" id="nm-wishlist-item-37734-button" class="nm-wishlist-button"
           title="Ajouter à la wishlist"></a>
        <div class="nm-shop-loop-title-price">
          <a href="https://www.latitude31n.com/fr/mode-et-accessoires/panier-franges/">Titre</a>
        </div>
      </div>
    </div>
  </li>
</ul>
"""

def selftest():
    urls, has_next = extract_links(SELFTEST_HTML)
    # one product -> one deduped URL; wishlist href="#" ignored; query string stripped
    assert urls == [
        "https://www.latitude31n.com/fr/mode-et-accessoires/panier-franges/",
    ], urls
    print("selftest OK — grabs the thumbnail link, skips the wishlist href='#', "
          "strips query strings. Pagination stops when a page adds no new products.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--start", default=START_URL,
                    help="category or shop URL to start from (stay on /fr/ for MAD)")
    ap.add_argument("--limit", type=int, default=None, help="max pages to crawl")
    ap.add_argument("--out", default=OUT_FILE)
    args = ap.parse_args()

    if args.selftest:
        selftest()
        return

    if UA_CONTACT == "mbelfilali14@gmail.com":
        print("[note] set UA_CONTACT to a real email before a full run.\n")

    print(f"[start] {args.start}")
    links = harvest(start_url=args.start, limit=args.limit)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(links) + ("\n" if links else ""))
    print(f"[done] wrote {len(links)} links -> {args.out}")


if __name__ == "__main__":
    main()
