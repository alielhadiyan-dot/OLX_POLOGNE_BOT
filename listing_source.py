
import json
import os
import re
import time
import html
import requests

from bs4 import BeautifulSoup
from urllib.parse import quote, urljoin, urlsplit, urlunsplit


CONFIG_PATH = "config.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
}

IMAGE_ATTRIBUTES = (
    "src",
    "data-src",
    "data-original",
    "data-lazy-src",
    "data-image",
    "data-img",
    "data-original-src",
    "data-lazy",
    "data-url"
)


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as file:
        return json.load(file)


def normalize_url(url):
    parts = urlsplit(url)

    return urlunsplit((
        parts.scheme,
        parts.netloc,
        parts.path.rstrip("/"),
        "",
        ""
    ))


def extract_price(text):
    if not text:
        return None

    text = text.replace("\xa0", " ").replace(",", ".")
    matches = re.findall(r"\d[\d\s.]*", text)

    if not matches:
        return None

    cleaned = re.sub(r"[^\d]", "", matches[0])

    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


def is_valid_image_url(url, base_url):
    if not url:
        return False

    url = html.unescape(str(url)).strip().strip("\"'")

    if url.startswith("//"):
        url = "https:" + url

    url = urljoin(base_url, url)

    if not url.startswith(("http://", "https://")):
        return False

    lower_url = url.lower()

    invalid_terms = (
        "no_thumbnail",
        "placeholder",
        "no-image",
        "no_image",
        "default-image",
        "blank.gif",
        "data:image",
        ".svg"
    )

    if any(term in lower_url for term in invalid_terms):
        return False

    return True


def extract_srcset(srcset, base_url):
    if not srcset:
        return []

    candidates = []

    for item in srcset.split(","):
        parts = item.strip().split()

        if not parts:
            continue

        url = parts[0]
        quality = 0

        if len(parts) > 1:
            match = re.search(r"(\d+)(?:w|x)", parts[1])

            if match:
                quality = int(match.group(1))

        if is_valid_image_url(url, base_url):
            candidates.append((quality, urljoin(base_url, url)))

    return candidates


def extract_image_from_element(element, base_url):
    candidates = []

    for attribute in IMAGE_ATTRIBUTES:
        value = element.get(attribute)

        if value and is_valid_image_url(value, base_url):
            candidates.append((0, urljoin(base_url, value)))

    for attribute in ("srcset", "data-srcset", "data-lazy-srcset"):
        candidates.extend(
            extract_srcset(element.get(attribute), base_url)
        )

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def extract_card_image(card, base_url):
    candidates = []

    # Images classiques et lazy loading.
    for image in card.select("img"):
        image_url = extract_image_from_element(image, base_url)

        if image_url:
            candidates.append((0, image_url))

    # Sources des balises picture.
    for source in card.select("source"):
        image_url = extract_image_from_element(source, base_url)

        if image_url:
            candidates.append((0, image_url))

    # Images en arrière-plan.
    for element in card.select("[style]"):
        style = element.get("style", "")

        matches = re.findall(
            r"background-image\s*:\s*url\(['\"]?(.*?)['\"]?\)",
            style,
            re.IGNORECASE
        )

        for value in matches:
            if is_valid_image_url(value, base_url):
                candidates.append(
                    (0, urljoin(base_url, value))
                )

    # URLs intégrées dans les attributs data-*.
    for element in card.select("*"):
        for attribute, value in element.attrs.items():
            if not attribute.startswith("data-"):
                continue

            if isinstance(value, list):
                value = " ".join(value)

            if not isinstance(value, str):
                continue

            if "srcset" in attribute:
                candidates.extend(
                    extract_srcset(value, base_url)
                )

            elif any(word in attribute for word in (
                "image", "img", "photo", "src", "url"
            )):
                if is_valid_image_url(value, base_url):
                    candidates.append(
                        (0, urljoin(base_url, value))
                    )

    # Dernier recours : URLs présentes dans le HTML de la carte.
    raw_html = html.unescape(str(card))

    for value in re.findall(
        r'https?://[^"\'\s<>]+',
        raw_html
    ):
        value = value.rstrip("\\),;")

        if re.search(r"\.(?:jpg|jpeg|png|webp)(?:\?|$)", value, re.I):
            if is_valid_image_url(value, base_url):
                candidates.append((0, value))

    if not candidates:
        return None

    unique = list(dict.fromkeys(url for _, url in candidates))
    return unique[0]


def extract_json_images(data, results):
    if isinstance(data, dict):
        for key, value in data.items():
            if key.lower() in (
                "image",
                "images",
                "contenturl",
                "thumbnailurl"
            ):
                if isinstance(value, str):
                    results.append(value)

                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, str):
                            results.append(item)

                        elif isinstance(item, dict):
                            for subkey in ("url", "contentUrl", "src"):
                                if item.get(subkey):
                                    results.append(item[subkey])

                elif isinstance(value, dict):
                    for subkey in ("url", "contentUrl", "src"):
                        if value.get(subkey):
                            results.append(value[subkey])

            else:
                extract_json_images(value, results)

    elif isinstance(data, list):
        for item in data:
            extract_json_images(item, results)


def extract_image_from_detail(session, listing_url, base_url):
    try:
        response = session.get(
            listing_url,
            timeout=20
        )

        if response.status_code != 200:
            print(f"[IMAGE FALLBACK] HTTP {response.status_code}")
            return None

        soup = BeautifulSoup(response.text, "html.parser")

        # 1. Open Graph / Twitter.
        for selector in (
            'meta[property="og:image"]',
            'meta[name="twitter:image"]',
            'meta[property="twitter:image"]'
        ):
            element = soup.select_one(selector)

            if element:
                image_url = element.get("content")

                if is_valid_image_url(image_url, base_url):
                    return urljoin(base_url, image_url)

        # 2. JSON-LD.
        json_images = []

        for script in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(script.string or script.get_text())
                extract_json_images(data, json_images)
            except Exception:
                continue

        for image_url in json_images:
            if is_valid_image_url(image_url, base_url):
                return urljoin(base_url, image_url)

        # 3. Galerie et images de la page.
        for element in soup.select("img, source"):
            image_url = extract_image_from_element(
                element,
                base_url
            )

            if image_url:
                return image_url

        return None

    except requests.RequestException as error:
        print(f"[IMAGE FALLBACK ERROR] {error}")
        return None


def parse_card(card, base_url):
    link = card.select_one('a[href*="/oferta/"]')

    if not link:
        link = card.select_one("a[href]")

    if not link:
        return None

    href = link.get("href", "").strip()

    if not href:
        return None

    url = normalize_url(urljoin(base_url, href))

    if urlsplit(url).netloc != urlsplit(base_url).netloc:
        return None

    if "/oferta/" not in url:
        return None

    title_element = (
        card.select_one("h6")
        or card.select_one("[data-cy='ad-card-title']")
        or card.select_one("h4")
        or card.select_one("h3")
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

    price_text = (
        price_element.get_text(" ", strip=True)
        if price_element else ""
    )

    price_pln = extract_price(price_text)
    image_url = extract_card_image(card, base_url)

    return {
        "id": url,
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


def scrape_keyword(session, base_url, keyword, max_pages, delay):
    results = []

    for page in range(1, max_pages + 1):
        url = build_search_url(base_url, keyword)

        if page > 1:
            url += f"&page={page}"

        print(f"[SEARCH] {keyword} | page {page}")

        try:
            response = session.get(
                url,
                timeout=25
            )

            if response.status_code != 200:
                print(f"[WARNING] HTTP {response.status_code}")
                break

            soup = BeautifulSoup(response.text, "html.parser")

            cards = soup.select(
                "div[data-testid='l-card'], "
                "div[data-cy='l-card']"
            )

            if not cards:
                cards = soup.select(
                    '[data-testid="listing-grid"] article'
                )

            if not cards:
                print(f"[WARNING] No cards found for {keyword}")
                break

            page_results = 0
            images_found = 0

            for card in cards:
                listing = parse_card(card, base_url)

                if listing:
                    results.append(listing)
                    page_results += 1

                    if listing.get("image_url"):
                        images_found += 1

            print(
                f"[PAGE] {page_results} listings | "
                f"{images_found} with images"
            )

            if page_results == 0:
                break

            time.sleep(delay)

        except requests.RequestException as error:
            print(f"[ERROR] {keyword}: {error}")
            break

    return results


def main():
    config = load_config()

    base_url = config["base_url"].rstrip("/")
    keywords = config["keywords"]

    max_pages = int(config.get("max_pages_per_keyword", 2))
    delay = float(config.get("request_delay_seconds", 0.8))

    detail_fallback_limit = int(
        config.get("max_detail_image_fallbacks", 250)
    )

    session = requests.Session()
    session.headers.update(HEADERS)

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
                max_pages,
                delay
            )

            successful += 1

            for listing in listings:
                all_listings[listing["id"]] = listing

        except Exception as error:
            failed += 1
            print(f"[ERROR] Keyword {keyword}: {error}")

        time.sleep(delay)

    final_listings = list(all_listings.values())

    missing_images = [
        listing for listing in final_listings
        if not listing.get("image_url")
    ]

    print("=" * 55)
    print(f"[IMAGE] Listings without image: {len(missing_images)}")
    print(f"[IMAGE] Detail-page fallback limit: {detail_fallback_limit}")

    recovered = 0
    attempted = 0

    for listing in missing_images[:detail_fallback_limit]:
        attempted += 1

        print(
            f"[IMAGE FALLBACK] {attempted}/"
            f"{min(len(missing_images), detail_fallback_limit)} "
            f"| {listing['title'][:70]}"
        )

        image_url = extract_image_from_detail(
            session,
            listing["url"],
            base_url
        )

        if image_url:
            listing["image_url"] = image_url
            recovered += 1
            print("[IMAGE RECOVERED]")
        else:
            print("[IMAGE NOT FOUND]")

        time.sleep(0.25)

    output_path = config["incoming_file"]
    output_directory = os.path.dirname(output_path)

    if output_directory:
        os.makedirs(output_directory, exist_ok=True)

    with open(output_path, "w", encoding="utf-8") as file:
        json.dump(
            final_listings,
            file,
            ensure_ascii=False,
            indent=2
        )

    total = len(final_listings)
    with_images = sum(
        1 for listing in final_listings
        if listing.get("image_url")
    )

    print("=" * 55)
    print(f"KEYWORDS SUCCESSFUL: {successful}")
    print(f"KEYWORDS FAILED: {failed}")
    print(f"UNIQUE LISTINGS FOUND: {total}")
    print(f"LISTINGS WITH IMAGES: {with_images}")
    print(f"DETAIL PAGES OPENED: {attempted}")
    print(f"IMAGES RECOVERED: {recovered}")
    print(f"LISTINGS STILL WITHOUT IMAGE: {total - with_images}")
    print(f"OUTPUT: {output_path}")
    print("=" * 55)


if __name__ == "__main__":
    main()
