import json
import os
import io
import re
import requests
import torch
import torch.nn.functional as F

from PIL import Image
from transformers import CLIPModel, CLIPProcessor


CONFIG_PATH = "config.json"


def load_json(path, default):
    if not os.path.exists(path):
        return default

    try:
        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)
    except Exception:
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)

    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)


def detect_brand(title):
    title_lower = title.lower()

    has_nike = bool(re.search(r"\bnike\b", title_lower))
    has_ua = "under armour" in title_lower or "underarmour" in title_lower

    if has_nike and not has_ua:
        return "nike"

    if has_ua and not has_nike:
        return "under_armour"

    return None


def is_apparel(title, config):
    title_lower = title.lower()

    excluded = config.get("excluded_keywords", [])
    apparel = config.get("apparel_keywords", [])

    if any(word.lower() in title_lower for word in excluded):
        return False

    return any(word.lower() in title_lower for word in apparel)


def get_exchange_rate(config):
    fallback = float(config.get("pln_per_eur_fallback", 4.3))

    try:
        response = requests.get(
            "https://api.frankfurter.app/latest",
            params={"from": "EUR", "to": "PLN"},
            timeout=10
        )
        response.raise_for_status()

        rate = response.json()["rates"]["PLN"]

        if rate > 0:
            print(f"[CURRENCY] 1 EUR = {rate} PLN")
            return float(rate)

    except Exception as error:
        print(f"[WARNING] Exchange rate unavailable: {error}")

    print(f"[CURRENCY] Using fallback rate: {fallback}")
    return fallback


def download_image(url):
    if not url:
        return None

    try:
        response = requests.get(
            url,
            headers={
                "User-Agent": "Mozilla/5.0"
            },
            timeout=20
        )
        response.raise_for_status()

        image = Image.open(io.BytesIO(response.content)).convert("RGB")
        return image

    except Exception as error:
        print(f"[IMAGE ERROR] {error}")
        return None


def load_references(references_dir):
    references = {
        "nike": [],
        "under_armour": []
    }

    extensions = (".jpg", ".jpeg", ".png", ".webp")

    for brand in references:
        folder = os.path.join(references_dir, brand)

        if not os.path.isdir(folder):
            print(f"[WARNING] Missing reference folder: {folder}")
            continue

        for filename in os.listdir(folder):
            if not filename.lower().endswith(extensions):
                continue

            path = os.path.join(folder, filename)

            try:
                image = Image.open(path).convert("RGB")
                references[brand].append((filename, image))
            except Exception as error:
                print(f"[REFERENCE ERROR] {path}: {error}")

        print(
            f"[REFERENCES] {brand}: "
            f"{len(references[brand])} images loaded"
        )

    return references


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

        image_embedding = model.visual_projection(
            vision_output.pooler_output
        )

        image_embedding = F.normalize(
            image_embedding,
            p=2,
            dim=-1
        )

    return image_embedding


def compare_image(image, brand, references, model, processor, device):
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

    for filename, reference_image in brand_references:
        try:
            reference_embedding = get_image_embedding(
                reference_image,
                model,
                processor,
                device
            )

            score = torch.matmul(
                listing_embedding,
                reference_embedding.T
            ).item()

            if score > best_score:
                best_score = score
                best_reference = filename

        except Exception as error:
            print(f"[COMPARE ERROR] {filename}: {error}")

    return best_score, best_reference


def send_discord(webhook_url, listing, brand, score, price_eur, reference):
    title = listing.get("title", "OLX listing")
    url = listing.get("url", "")
    image_url = listing.get("image_url")

    brand_name = "Nike" if brand == "nike" else "Under Armour"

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
                "name": "CLIP cosine score",
                "value": f"{score:.4f}",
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


def main():
    with open(CONFIG_PATH, "r", encoding="utf-8") as file:
        config = json.load(file)

    webhook_url = os.getenv("DISCORD_WEBHOOK_URL")

    if not webhook_url:
        raise RuntimeError("Missing DISCORD_WEBHOOK_URL secret")

    incoming_path = config["incoming_file"]
    seen_path = config["seen_file"]

    listings = load_json(incoming_path, [])
    seen_data = load_json(seen_path, [])

    if isinstance(seen_data, dict):
        seen = set(seen_data.keys())
    else:
        seen = set(str(item) for item in seen_data)

    threshold = float(config["visual_threshold"])
    max_price_eur = float(config["max_price_eur"])

    print("=" * 55)
    print("OLX POLAND VISUAL SCANNER")
    print(f"Visual threshold: {threshold:.2f}")
    print(f"Maximum price: €{max_price_eur:.2f}")
    print("Alert limit: NONE")
    print("=" * 55)

    exchange_rate = get_exchange_rate(config)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"[DEVICE] {device}")

    model_name = config["clip_model"]

    print(f"[MODEL] Loading {model_name}")

    processor = CLIPProcessor.from_pretrained(model_name)
    model = CLIPModel.from_pretrained(model_name)
    model.to(device)
    model.eval()

    references = load_references(config["references_dir"])

    if not references["nike"] and not references["under_armour"]:
        raise RuntimeError("No reference images found")

    processed = 0
    alerted = 0
    rejected = 0
    new_seen = set(seen)

    for listing in listings:
        listing_id = str(listing.get("id", ""))

        if not listing_id or listing_id in seen:
            continue

        processed += 1
        title = listing.get("title", "")

        print(f"\n[LISTING] {title}")

        brand = detect_brand(title)

        if not brand:
            print("[REJECTED] Brand not clearly identified in title")
            rejected += 1
            new_seen.add(listing_id)
            continue

        if not is_apparel(title, config):
            print("[REJECTED] Not identified as apparel")
            rejected += 1
            new_seen.add(listing_id)
            continue

        price_pln = listing.get("price_pln")

        if price_pln is None:
            print("[REJECTED] No usable price")
            rejected += 1
            new_seen.add(listing_id)
            continue

        price_eur = float(price_pln) / exchange_rate

        if price_eur > max_price_eur:
            print(f"[REJECTED] Price too high: €{price_eur:.2f}")
            rejected += 1
            new_seen.add(listing_id)
            continue

        image = download_image(listing.get("image_url"))

        if image is None:
            print("[REJECTED] Image unavailable")
            rejected += 1
            new_seen.add(listing_id)
            continue

        score, reference = compare_image(
            image,
            brand,
            references,
            model,
            processor,
            device
        )

        print(
            f"[VISUAL] Score: {score:.4f} | "
            f"Threshold: {threshold:.2f}"
        )

        if score < threshold:
            print("[REJECTED] Visual score below threshold")
            rejected += 1
            new_seen.add(listing_id)
            continue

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
            print("[WARNING] Listing will be retried next scan")

    save_json(seen_path, sorted(new_seen))

    print("\n" + "=" * 55)
    print("SCAN FINISHED")
    print(f"New listings processed: {processed}")
    print(f"Alerts sent: {alerted}")
    print(f"Rejected listings: {rejected}")
    print(f"Total seen listings: {len(new_seen)}")
    print("=" * 55)


if __name__ == "__main__":
    main()
