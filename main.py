
import json
import os
import io
import re
import time
import requests
import torch
import torch.nn.functional as F

from PIL import Image
from transformers import CLIPModel, CLIPProcessor


CONFIG_PATH = "config.json"


# ============================================================
# JSON
# ============================================================

def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    directory = os.path.dirname(path)

    if directory:
        os.makedirs(directory, exist_ok=True)

    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)


# ============================================================
# NORMALISATION
# ============================================================

def normalize_text(value):
    text = str(value or "").lower()

    replacements = {
        "ą": "a", "ć": "c", "ę": "e",
        "ł": "l", "ń": "n", "ó": "o",
        "ś": "s", "ź": "z", "ż": "z"
    }

    for old, new in replacements.items():
        text = text.replace(old, new)

    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def contains_term(text, terms):
    normalized = f" {normalize_text(text)} "

    return any(
        f" {normalize_text(term)} " in normalized
        for term in terms
    )


# ============================================================
# MARQUES
# ============================================================

def detect_brand(title):
    text = normalize_text(title)

    has_nike = re.search(r"\bnike\b", text) is not None

    has_ua = any(
        phrase in text
        for phrase in (
            "under armour",
            "under armor",
            "underarmour",
            "underarmor"
        )
    )

    if has_nike and has_ua:
        return None

    if has_nike:
        return "nike"

    if has_ua:
        return "under_armour"

    return None


# ============================================================
# CATEGORIES
# ============================================================

EXCLUDED_CATEGORIES = [
    "short", "shorts", "shorty",
    "spodenki", "sort", "sorty",
    "leggins", "leggings", "legging",
    "leginsy", "legginsy",
    "colant", "colanti", "tights",
    "getry", "pantaloni scurti"
]

ALLOWED_CATEGORIES = [
    "pants", "pant", "trousers",
    "jogger", "joggers",
    "spodnie", "pantaloni",

    "jacket", "jackets", "windbreaker",
    "kurtka",

    "hoodie", "sweatshirt", "sweater",
    "bluza", "hanorac",

    "vest", "kamizelka", "bezrekawnik",
    "tracksuit", "dres", "dresowy",

    "fleece", "polar",
    "coldgear", "cold gear",
    "therma fit", "therma-fit",
    "longsleeve"
]


def is_apparel(title):
    text = normalize_text(title)

    if contains_term(text, EXCLUDED_CATEGORIES):
        return False

    return contains_term(text, ALLOWED_CATEGORIES)


# ============================================================
# DEVISE
# ============================================================

def get_exchange_rate(config):
    fallback = float(
        config.get("pln_per_eur_fallback", 4.3)
    )

    try:
        response = requests.get(
            "https://api.frankfurter.app/latest",
            params={"from": "EUR", "to": "PLN"},
            timeout=10
        )
        response.raise_for_status()

        rate = float(response.json()["rates"]["PLN"])

        if rate > 0:
            print(f"[CURRENCY] 1 EUR = {rate:.4f} PLN")
            return rate

    except Exception as error:
        print(f"[WARNING] Exchange rate unavailable: {error}")

    print(f"[CURRENCY] Using fallback: {fallback}")
    return fallback


# ============================================================
# IMAGES
# ============================================================

def download_image(url, max_bytes):
    if not url:
        return None

    for attempt in range(1, 4):
        try:
            response = requests.get(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Referer": "https://www.olx.pl/"
                },
                timeout=20
            )

            response.raise_for_status()

            content = response.content

            if not content or len(content) > max_bytes:
                print("[IMAGE ERROR] Invalid image size")
                return None

            image = Image.open(io.BytesIO(content))
            image.verify()

            image = Image.open(io.BytesIO(content)).convert("RGB")

            if image.width < 50 or image.height < 50:
                print("[IMAGE ERROR] Image too small")
                return None

            return image

        except Exception as error:
            print(
                f"[IMAGE ERROR] Attempt {attempt}/3: {error}"
            )

            if attempt < 3:
                time.sleep(1)

    return None


# ============================================================
# REFERENCES
# ============================================================

def load_references(references_dir):
    references = {
        "nike": [],
        "under_armour": []
    }

    extensions = (".jpg", ".jpeg", ".png", ".webp")

    for brand in references:
        folder = os.path.join(references_dir, brand)

        if not os.path.isdir(folder):
            print(f"[WARNING] Missing folder: {folder}")
            continue

        for root, _, files in os.walk(folder):
            for filename in files:
                if not filename.lower().endswith(extensions):
                    continue

                path = os.path.join(root, filename)

                try:
                    image = Image.open(path).convert("RGB")
                    references[brand].append((filename, image))

                except Exception as error:
                    print(f"[REFERENCE ERROR] {path}: {error}")

        print(
            f"[REFERENCES] {brand}: "
            f"{len(references[brand])} images"
        )

    return references


# ============================================================
# CLIP
# ============================================================

def get_image_embedding(image, model, processor, device):
    inputs = processor(
        images=image,
        return_tensors="pt"
    )

    pixel_values = inputs["pixel_values"].to(device)

    with torch.no_grad():
        vision_output = model.vision_model(
            pixel_values=pixel_values
        )

        embedding = model.visual_projection(
            vision_output.pooler_output
        )

        embedding = F.normalize(
            embedding,
            p=2,
            dim=-1
        )

    return embedding


def prepare_reference_embeddings(
    references,
    model,
    processor,
    device
):
    prepared = {
        "nike": [],
        "under_armour": []
    }

    for brand, images in references.items():
        for filename, image in images:
            try:
                embedding = get_image_embedding(
                    image,
                    model,
                    processor,
                    device
                )

                prepared[brand].append(
                    (filename, embedding)
                )

            except Exception as error:
                print(
                    f"[REFERENCE ERROR] {filename}: {error}"
                )

    return prepared


def compare_image(
    image,
    brand,
    references,
    model,
    processor,
    device
):
    brand_references = references.get(brand, [])

    if not brand_references:
        return 0.0, None

    listing_embedding = get_image_embedding(
        image,
        model,
        processor,
        device
    )

    best_score = -1.0
    best_reference = None

    for filename, reference_embedding in brand_references:
        score = torch.matmul(
            listing_embedding,
            reference_embedding.T
        ).item()

        if score > best_score:
            best_score = score
            best_reference = filename

    return best_score, best_reference


# ============================================================
# DISCORD
# ============================================================

def send_discord(
    webhook_url,
    listing,
    brand,
    score,
    price_eur,
    reference
):
    title = listing.get("title", "OLX listing")
    url = listing.get("url", "")
    image_url = listing.get("image_url")

    brand_name = (
        "Nike" if brand == "nike" else "Under Armour"
    )

    embed = {
        "title": title[:250],
        "url": url,
        "color": 3447003,
        "fields": [
            {
                "name": "Brand",
                "value": brand_name,
                "inline": True
            },
            {
                "name": "Price",
                "value": f"€{price_eur:.2f}",
                "inline": True
            },
            {
                "name": "Visual similarity score",
                "value": f"{score * 100:.1f}%",
                "inline": True
            },
            {
                "name": "Reference matched",
                "value": reference or "Unknown",
                "inline": False
            }
        ],
        "footer": {
            "text": "OLX POLAND VISUAL SCANNER"
        }
    }

    if image_url:
        embed["image"] = {"url": image_url}

    response = requests.post(
        webhook_url,
        json={"embeds": [embed]},
        timeout=20
    )

    response.raise_for_status()


# ============================================================
# PROGRAMME PRINCIPAL
# ============================================================

def main():
    with open(CONFIG_PATH, "r", encoding="utf-8") as file:
        config = json.load(file)

    webhook_url = os.getenv("DISCORD_WEBHOOK_URL")

    if not webhook_url:
        raise RuntimeError(
            "Missing DISCORD_WEBHOOK_URL secret"
        )

    incoming_path = config["incoming_file"]
    seen_path = config["seen_file"]

    listings = load_json(incoming_path, [])
    seen_data = load_json(seen_path, [])

    if isinstance(seen_data, dict):
        seen = set(seen_data.keys())
    else:
        seen = set(str(item) for item in seen_data)

    sniper_threshold = float(
        config.get("visual_threshold", 0.90)
    )

    max_price_eur = float(
        config.get("max_price_eur", 60)
    )

    max_image_bytes = 12 * 1024 * 1024

    print("=" * 55)
    print("OLX POLAND VISUAL SCANNER")
    print(f"Visual threshold: {sniper_threshold * 100:.1f}%")
    print(f"Maximum price: €{max_price_eur:.2f}")
    print("Shorts and leggings: EXCLUDED")
    print("Alert limit: NONE")
    print("=" * 55)

    if not listings:
        print("[WARNING] No listings received")
        return

    exchange_rate = get_exchange_rate(config)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"[DEVICE] {device}")

    model_name = config["clip_model"]

    print(f"[MODEL] Loading {model_name}")

    processor = CLIPProcessor.from_pretrained(model_name)
    model = CLIPModel.from_pretrained(model_name)

    model.to(device)
    model.eval()

    references = load_references(
        config["references_dir"]
    )

    if not references["nike"] and not references["under_armour"]:
        raise RuntimeError("No reference images found")

    reference_embeddings = prepare_reference_embeddings(
        references,
        model,
        processor,
        device
    )

    processed = 0
    alerted = 0
    rejected = 0
    missing_images = 0
    failed = 0

    new_seen = set(seen)

    for listing in listings:
        listing_id = str(
            listing.get("id") or listing.get("url") or ""
        )

        if not listing_id or listing_id in seen:
            continue

        processed += 1
        title = listing.get("title", "")

        print(f"\n[LISTING] {title}")

        # 1. Marque obligatoire.
        brand = detect_brand(title)

        if not brand:
            print("[REJECTED] Brand not identified")
            rejected += 1
            new_seen.add(listing_id)
            continue

        # 2. Catégorie obligatoire.
        if not is_apparel(title):
            print("[REJECTED] Excluded or unsupported category")
            rejected += 1
            new_seen.add(listing_id)
            continue

        # 3. Prix maximum.
        price_pln = listing.get("price_pln")

        if price_pln is None:
            print("[REJECTED] No usable price")
            rejected += 1
            new_seen.add(listing_id)
            continue

        try:
            price_eur = float(price_pln) / exchange_rate
        except (ValueError, TypeError):
            print("[REJECTED] Invalid price")
            rejected += 1
            new_seen.add(listing_id)
            continue

        if price_eur > max_price_eur:
            print(f"[REJECTED] Price too high: €{price_eur:.2f}")
            rejected += 1
            new_seen.add(listing_id)
            continue

        # 4. Image obligatoire.
        image_url = listing.get("image_url")

        if not image_url:
            print("[RETRY] Image unavailable: not marked as seen")
            missing_images += 1
            continue

        image = download_image(
            image_url,
            max_image_bytes
        )

        if image is None:
            print("[RETRY] Image download failed: not marked as seen")
            missing_images += 1
            continue

        # 5. Comparaison CLIP.
        try:
            score, reference = compare_image(
                image,
                brand,
                reference_embeddings,
                model,
                processor,
                device
            )

        except Exception as error:
            print(f"[ANALYSIS ERROR] {error}")
            failed += 1
            continue

        print(
            f"[VISUAL] Score: {score * 100:.1f}% | "
            f"Threshold: {sniper_threshold * 100:.1f}%"
        )

        if score < sniper_threshold:
            print("[REJECTED] Visual score below threshold")
            rejected += 1
            new_seen.add(listing_id)
            continue

        # 6. Notification Discord.
        try:
            send_discord(
                webhook_url,
                listing,
                brand,
                score,
                price_eur,
                reference
            )

            alerted += 1
            new_seen.add(listing_id)

            print("[ALERT SENT]")

        except Exception as error:
            print(f"[DISCORD ERROR] {error}")
            print("[RETRY] Listing not marked as seen")

        time.sleep(0.2)

    save_json(seen_path, sorted(new_seen))

    print("\n" + "=" * 55)
    print("SCAN FINISHED")
    print(f"New listings processed: {processed}")
    print(f"Alerts sent: {alerted}")
    print(f"Rejected listings: {rejected}")
    print(f"Missing images: {missing_images}")
    print(f"Analysis failures: {failed}")
    print(f"Total seen listings: {len(new_seen)}")
    print("=" * 55)


if __name__ == "__main__":
    main()
