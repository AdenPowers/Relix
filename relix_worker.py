"""Run a single Relix job outside the window process."""

import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys

from PIL import Image

from relix_preview import ROOT, glb_scene, image_payload, open_image
from atherium.catalog import Catalog, SEED_SUFFIXES

PRODUCT_IMAGES = ROOT / "Relix" / "library" / "images"
CREATE_SWEEPS = {"Input": 1, "Isolation": -1, "Depth": 1, "Mesh": -1}


def write_json(path, value):
    path.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")


def tell(**event):
    print(json.dumps(event), flush=True)


def create(folder, job):
    source = Path(job["source"])
    def show(title, png, preview):
        name = title.lower()
        scene = image_payload(title, preview)
        scene["createSweep"] = CREATE_SWEEPS[title]
        write_json(folder / (name + ".json"), scene)
        if png is not None:
            (folder / (name + ".png")).write_bytes(png)
        tell(phase=title, scene=name + ".json", image=name + ".png" if png is not None else None)

    def progress(title, encoded):
        png = base64.b64decode(encoded)
        with Image.open(BytesIO(png)) as frame:
            show(title, png, frame)

    from pipeline import DepthToMeshPipeline

    with open_image(source) as image:
        show("Input", None, image)
        result = DepthToMeshPipeline().compile_mesh(image, progress=progress, **job["settings"])
    binary = result["mesh"].export(file_type="glb")
    (folder / "asset.glb").write_bytes(binary)
    with Image.open(folder / "isolation.png") as cutout:
        scene = glb_scene(binary, source.stem, backing_mask=cutout.getchannel("A"))
    scene["createSweep"] = CREATE_SWEEPS["Mesh"]
    write_json(folder / "asset.json", scene)
    return {"scene": "asset.json", "title": source.stem, "glb": "asset.glb"}


def cached_image(product):
    url = product.get("image") or ""
    return PRODUCT_IMAGES / (sha256(url.encode()).hexdigest() + ".png")


def search(folder, job):
    catalog = Catalog(folder)
    seeded = {Path(name).name.split("_")[0] for name in catalog.entries if name.endswith(SEED_SUFFIXES)}
    rows = []
    for product in catalog.search(job["query"]):
        has_mesh = str(product["id"]) in seeded
        image = cached_image(product)
        rows.append({**product, "has_mesh": has_mesh, "has_image": image.is_file()})
    write_json(folder / "rows.json", rows)
    return {"rows": "rows.json"}


def relic(folder, job):
    product = job["product"]
    if product["has_mesh"]:
        _asset, scene, _details = Catalog(folder).asset(product["id"])
    else:
        scene = image_payload(product["name"], open_image(cached_image(product)))
    write_json(folder / "asset.json", scene)
    return {"scene": "asset.json", "title": scene["title"]}


def main():
    job_path = Path(sys.argv[1])
    folder = job_path.parent
    job = json.loads(job_path.read_text(encoding="utf-8"))
    try:
        operation = {"create": create, "search": search, "relic": relic}[job["kind"]]
        tell(result=operation(folder, job))
    except Exception as error:
        tell(error=str(error) or type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
