import json
import os
import re
import time
import requests

from bs4 import BeautifulSoup
from urllib.parse import quote, urljoin


CONFIG_PATH = "config.json"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8"
}


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as file:
        return json.load(file)


def extract_price(text):
    if not text:
        return None

    text = text.replace("\xa0", " ").replace(",", ".")
    matches = re.findall(r"\d[\d\s.]*", text)

    if not matches:
        return None

    for match in matches:
        cleaned = re.sub(r"[^\d]", "", match)

        if cleaned:
            try:
                return float(cleaned)
            except ValueError:
                continue

    return None


def extract_listing_id(url, card):
    for attribute in ("data-id", "data-listing-id"):
        value = card.get(attribute)
        if value:
            return str(value)

    match = re.search(r"ID([a-zA-Z0-9]+)", url)

    if match:
        return match.group(1)

    return url.rstrip("/").split("/")[-1]


def parse_card(card, base_url):
    link = card.select_one("a[href]")

    if not link:
        return None

    url = urljoin(base_url, link.get("href", ""))

    if "/oferta/" not in url and "/d/oferta/" not in url:
        return None

    title_element = (
        card.select_one("h6")
        or card.select_one("[data-cy='ad-card-title']")
        or card.select_one("h4")
    )

    if not title_element:
        return None

    title = title_element.get_text(" ", strip=True)

    if not title:
        return None

    price_element = (
        card.select_one("[data-testid='ad-price']")
        or card.select_one("[data-testid='adPrice']")
        or card.select_one("[data-cy='ad-card-price']")
    )

    price_text = price_element.get_text(" ", strip=True) if price_element else ""
    price_pln = extract_price(price_text)

    image_element = card.select_one("img")
    image_url = None

    if image_element:
        image_url = (
            image_element.get("src")
            or image_element.get("data-src")
            or image_element.get("srcset")
        )

        if image_url and "," in image_url:
            image_url = image_url.split(",")[0].strip().split(" ")[0]

        if image_url and image_url.startswith("//"):
            image_url = "https:" + image_url

    listing_id = extract_listing_id(url, card)

    return {
        "id": listing_id,
        "title": title,
        "url": url,
        "price_text": price_text,
        "price_pln": price_pln,
        "currency": "PLN",
        "image_url": image_url,
        "source": "OLX Poland"
    }


def build_search_url(base_url, keyword):
    slug = quote(keyword, safe="")
    return (
        f"{base_url}/oferty/q-{slug}/"
        "?search%5Border%5D=created_at:desc"
    )


def scrape_keyword(session, base_url, keyword, max_pages):
    results = []

    for page in range(1, max_pages + 1):
        url = build_search_url(base_url, keyword)

        if page > 1:
            url += f"&page={page}"

        print(f"[SEARCH] {keyword} | page {page}")

        try:
            response = session.get(
                url,
                headers=HEADERS,
                timeout=25
            )

            if response.status_code != 200:
                print(
                    f"[WARNING] HTTP {response.status_code} "
                    f"for keyword: {keyword}"
                )
                break

            soup = BeautifulSoup(response.text, "html.parser")

            cards = soup.select(
                "div[data-testid='l-card'], "
                "div[data-cy='l-card']"
            )

            if not cards:
                print(f"[WARNING] No listing cards found for {keyword}")
                break

            page_results = 0

            for card in cards:
                listing = parse_card(card, base_url)

                if listing:
                    results.append(listing)
                    page_results += 1

            print(f"[PAGE] {page_results} listings extracted")

            if page_results == 0:
                break

        except requests.RequestException as error:
            print(f"[ERROR] {keyword}: {error}")
            break

    return results


def main():
    config = load_config()

    base_url = config["base_url"]
    keywords = config["keywords"]
    max_pages = int(config.get("max_pages_per_keyword", 2))
    delay = float(config.get("request_delay_seconds", 0.8))

    session = requests.Session()
    all_listings = {}
    successful = 0
    failed = 0

    print("=" * 55)
    print("OLX POLAND LISTING SCANNER")
    print("=" * 55)

    for keyword in keywords:
        try:
            listings = scrape_keyword(
                session,
                base_url,
                keyword,
                max_pages
            )

            successful += 1

            for listing in listings:
                all_listings[listing["id"]] = listing

        except Exception as error:
            failed += 1
            print(f"[ERROR] Keyword {keyword}: {error}")

        time.sleep(delay)

    output_path = config["incoming_file"]
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    final_listings = list(all_listings.values())

    with open(output_path, "w", encoding="utf-8") as file:
        json.dump(
            final_listings,
            file,
            ensure_ascii=False,
            indent=2
        )

    print("=" * 55)
    print(f"KEYWORDS SUCCESSFUL: {successful}")
    print(f"KEYWORDS FAILED: {failed}")
    print(f"UNIQUE LISTINGS FOUND: {len(final_listings)}")
    print(f"OUTPUT: {output_path}")
    print("=" * 55)


if __name__ == "__main__":
    main()
