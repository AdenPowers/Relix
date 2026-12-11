"""Bounded, deduplicated media loading and reusable prepared catalog search sets."""

import hashlib
import io
import json
import threading
from functools import lru_cache
from zipfile import ZipFile
from .jobs import HTTP_POOL
from pathlib import Path
from PIL import Image
from .catalog import bounded_get, SEED_SUFFIXES


class ImageCache:
    def __init__(self, root):
        self.root = Path(root) / "images"
        self.root.mkdir(parents=True, exist_ok=True)
        self.guard = threading.Lock()
        self.locks = {}

    def get(self, url):
        if not url:
            raise ValueError("This product has no image in the release.")
        key = hashlib.sha256(url.encode()).hexdigest()
        target = self.root / (key + ".png")
        with self.guard:
            lock = self.locks.setdefault(key, threading.Lock())
        with lock:
            if target.exists():
                return target.read_bytes()
            import zipfile

            archive = Path(__file__).with_name("starter-media.zip")
            if archive.exists():
                with zipfile.ZipFile(archive) as bundled:
                    if key + ".png" in bundled.namelist():
                        data = bundled.read(key + ".png")
                        target.write_bytes(data)
                        return data
            _, data = bounded_get(url, limit=18 * 1024 * 1024, timeout=(6, 18))
            with Image.open(io.BytesIO(data)) as image:
                if image.width * image.height > 36_000_000:
                    raise ValueError("Image dimensions exceed the preview limit.")
                image.thumbnail((1024, 1024))
                output = io.BytesIO()
                image.convert("RGBA").save(output, "PNG")
                result = output.getvalue()
            temporary = target.with_suffix(".tmp")
            temporary.write_bytes(result)
            temporary.replace(target)
            return result


def templates(detail):
    data = detail.get("mockup_data", {}).get("mockup_templates", {})
    return (
        data.get("data", [])
        if isinstance(data, dict)
        else data
        if isinstance(data, list)
        else []
    )


@lru_cache(maxsize=1)
def bundled_product_galleries():
    try:
        with ZipFile(Path(__file__).with_name("starter-catalog.zip")) as bundle:
            return json.loads(bundle.read("product-gallery.json"))
    except (OSError, KeyError, ValueError):
        return {}


def gallery_images(detail, variant_id):
    """Return the published catalog images for the selected variant."""
    variant = next((v for v in detail.get("variants", ()) if str(v["id"]) == str(variant_id)), {})
    published = detail.get("product_images") or detail.get("mockup_data", {}).get("product_images") or {}
    rows = published.get("data", ()) if isinstance(published, dict) else published
    primary = detail.get("product", {})
    urls = [variant.get("image"), primary.get("image")]
    urls.extend(bundled_product_galleries().get(str(primary.get("id")), {}).get(str(variant_id), ()))
    for row in rows:
        if str(row.get("catalog_variant_id")) == str(variant_id):
            urls.extend(image.get("image_url") for image in row.get("images", ()))
    for template in templates(detail):
        if variant_id in template.get("catalog_variant_ids", template.get("variant_ids", ())):
            urls.append(template.get("image_url"))
    return list(dict.fromkeys(url for url in urls if isinstance(url, str) and url.startswith("https://")))


def find_template(detail, variant_id, placement="front"):
    candidates = [
        t
        for t in templates(detail)
        if int(variant_id) in t.get("catalog_variant_ids", t.get("variant_ids", []))
        and t.get("placement") == placement
    ]
    if not candidates:
        candidates = [
            t
            for t in templates(detail)
            if int(variant_id) in t.get("catalog_variant_ids", t.get("variant_ids", []))
        ]
    return (
        sorted(
            candidates,
            key=lambda t: (t.get("technique") != "dtg", t.get("role") != "primary"),
        )[0]
        if candidates
        else None
    )


class VaelLoader:
    def __init__(self, catalog, root):
        self.catalog = catalog
        self.images = ImageCache(root)
        self.prepared = {}

    def available(self, query="", category=None):
        products = self.catalog.search(query)
        return [p for p in products if category is None or product_category(p) == category]

    def categories(self):
        from collections import Counter
        counts = Counter(product_category(p) for p in self.catalog.products)
        return sorted(counts.items())

    def product(self, pid):
        detail = self.catalog.product(pid)
        url = detail.get("product", {}).get("image") or next(
            (v.get("image") for v in detail.get("variants", []) if v.get("image")), ""
        )
        try:
            image = self.images.get(url)
        except (OSError, ValueError):
            image = b""
        return {"detail": detail, "image": image, "image_loader": self.images.get}

    def product_asset(self, pid):
        try:
            asset, payload, _ = self.catalog.asset(pid)
        except (OSError, ValueError):
            return None, None
        return asset, payload

    def first_asset(self, query="", category=None):
        ids = {Path(n).name.split("_")[0] for n in self.catalog.entries if n.endswith(SEED_SUFFIXES)}
        first = next((p for p in self.available(query, category) if str(p["id"]) in ids), None)
        return self.product_asset(first["id"]) if first else (None, None)

    def preview(self, row):
        try:
            image = self.images.get(row["image"]) if row.get("image") else b""
        except (ValueError, OSError):
            image = b""
        return {
                "detail": {
                    "product": dict(row),
                    "lowest_variant_price": row.get("lowest_variant_price"),
                    "price_currency": row.get("price_currency", ""),
                },
                "image": image,
                "summary_only": True,
            }

    def catalog_page(self, category=None, query="", offset=0, limit=24):
        products = self.available(query, category)[offset:offset + limit]
        jobs = [HTTP_POOL.submit(self.preview, row) for row in products]
        return [job.result() for job in jobs]

    def search(self, query="", category=None):
        matches = self.available(query, category)
        if not matches:
            raise ValueError("No matching products are available in this release.")
        key = (self.catalog.version, tuple(p["id"] for p in matches))
        if key in self.prepared:
            return self.prepared[key]
        jobs = [HTTP_POOL.submit(self.preview, row) for row in matches[:24]]
        products = [job.result() for job in jobs]
        ids = {Path(n).name.split("_")[0] for n in self.catalog.entries if n.endswith(SEED_SUFFIXES)}
        first = next((p for p in matches if str(p["id"]) in ids), None)
        asset, payload = None, None
        if first:
            asset, payload, _ = self.catalog.asset(first["id"])
            payload["_script"] = "setMesh(" + json.dumps(payload, separators=(",", ":")) + ")"
        result = {"products": products, "asset": asset, "payload": payload, "total": len(matches)}
        self.prepared = {key: result}
        return result

    def editor(self, detail, variant_id, placement="front"):
        template = find_template(detail, variant_id, placement)
        if not template:
            raise ValueError(
                "This release does not contain a matching Printful template for that variant."
            )
        data = self.images.get(template["image_url"])
        background = (
            self.images.get(template["background_url"])
            if template.get("background_url")
            else None
        )
        return template, data, background


def product_category(product):
    """Browse groups derived from published names, without downloading product bodies."""
    name = product.get("name", "").casefold()
    groups = (
        ("Shoes", ("shoe", "sneaker", "slide", "flip-flop")),
        ("Sweatshirts & hoodies", ("sweatshirt", "hoodie", "hooded")),
        ("Hats", ("hat", "cap", "beanie", "visor")),
        ("Bags", ("bag", "backpack", "fanny pack")),
        ("Drinkware", ("mug", "tumbler", "bottle", "glass", "cup")),
        ("Wall art", ("poster", "canvas print", "framed", "metal print", "wall art", "flag")),
        ("Bottoms & activewear", ("pants", "jogger", "shorts", "legging", "skirt", "swim", "sports bra", "bikini")),
        ("T-shirts & tops", ("shirt", "tank", "crop top", "polo", "jersey", "dress", "jacket")),
    )
    return next((label for label, words in groups if any(w in name for w in words)), "Home & accessories")
