"""
Marrakeche.com catalog scraper.
Run on your OWN machine (not in the browser):

    pip install requests pandas
    python scrape_marrakeche.py

It fetches EVERY product page from the WooCommerce Store API,
writes two files next to this script:
    marrakeche_all_products.csv          <- full catalog
    marrakeche_bags_and_poufs.csv        <- filtered: leather bags + poufs
"""

import time
import html
import re
import json
from datetime import date

import requests
import pandas as pd

API = "https://www.marrakeche.com/wp-json/wc/store/v1/products"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.marrakeche.com/",
}

def clean(s):
    """Strip HTML tags and decode entities (&#8243; -> ", etc.)."""
    return html.unescape(html.unescape(re.sub(r"<[^>]+>", "", s or ""))).strip()


def get_attr(product, attr_name):
    for a in product.get("attributes", []):
        if a["name"] == attr_name:
            return " | ".join(clean(t["name"]) for t in a["terms"])
    return None


def fetch_all():
    """Page through the API until it returns an empty batch."""
    all_products = []
    page = 1
    while True:
        r = requests.get(
            API,
            params={"per_page": 100, "page": page},
            headers=HEADERS,
            timeout=30,
        )
        r.raise_for_status()
        batch = r.json()
        if not batch:                       # empty = no more pages
            break
        all_products.extend(batch)
        total = r.headers.get("X-WP-Total", "?")
        print(f"  page {page}: +{len(batch)} (running total {len(all_products)} of {total})")
        if len(batch) < 100:                # short page = last page
            break
        page += 1
        time.sleep(2)                       # be polite to their server
    return all_products


def to_row(p):
    pr = p["prices"]
    unit = 10 ** pr.get("currency_minor_unit", 2)
    if pr.get("price_range"):
        pmin = int(pr["price_range"]["min_amount"]) / unit
        pmax = int(pr["price_range"]["max_amount"]) / unit
    else:
        pmin = pmax = int(pr["price"]) / unit
    return {
        "sku": p.get("sku"),
        "product_name": clean(p["name"]),
        "type": p.get("type"),
        "categories": " | ".join(clean(c["name"]) for c in p.get("categories", [])),
        "primary_category": clean(p["categories"][0]["name"]) if p.get("categories") else None,
        "price_min_usd": pmin,
        "price_max_usd": pmax,
        "on_sale": p.get("on_sale"),
        "rating": float(p.get("average_rating") or 0),
        "review_count": p.get("review_count", 0),
        "in_stock": p.get("is_in_stock"),
        "material": get_attr(p, "Material"),
        "color": get_attr(p, "Color"),
        "shape": get_attr(p, "Shape"),
        "craft_technique": get_attr(p, "Craft Technique"),
        "n_images": len(p.get("images", [])),
        "tags": " | ".join(clean(t["name"]) for t in p.get("tags", [])),
        "url": p.get("permalink"),
        "scraped_at": str(date.today()),
    }


def main():
    print("Fetching full catalog...")
    products = fetch_all()
    df = pd.DataFrame(to_row(p) for p in products)
    df.to_csv("marrakeche_all_products.csv", index=False)
    print(f"\nSaved marrakeche_all_products.csv  ({len(df)} products)")

    # --- Filter: leather bags + poufs ---
    # Match on category OR material, so we catch products tagged either way.
    text = (df["categories"].fillna("") + " " + df["material"].fillna("")).str.lower()
    is_bag = text.str.contains("bag")
    is_pouf = text.str.contains("pouf") | text.str.contains("ottoman")
    is_leather = text.str.contains("leather")
    subset = df[(is_bag | is_pouf) & (is_leather | is_bag | is_pouf)].copy()
    subset.to_csv("marrakeche_bags_and_poufs.csv", index=False)
    print(f"Saved marrakeche_bags_and_poufs.csv  ({len(subset)} products)")

    print("\nBreakdown of the filtered subset by category:")
    print(subset["primary_category"].value_counts().to_string())


if __name__ == "__main__":
    main()