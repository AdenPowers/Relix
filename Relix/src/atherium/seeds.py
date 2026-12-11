"""Python counterpart of SeedViewer v27's quantized geometry and liquid UVs."""

from dataclasses import dataclass
from pathlib import Path
import base64, gzip, io, json, re, zipfile
import numpy as np

MAX_FILE = 32 * 1024 * 1024
MAX_VERTICES = 1_000_000
MAX_TRIANGLES = 2_000_000


@dataclass
class Mesh:
    title: str
    product_id: str
    positions: np.ndarray
    normals: np.ndarray
    uv: np.ndarray
    indices: np.ndarray
    blob: bool = False

    def payload(self):
        def encoded(a):
            return base64.b64encode(a.tobytes()).decode("ascii")

        return dict(
            title=self.title,
            product_id=self.product_id,
            positions=encoded(self.positions.astype("<f4")),
            normals=encoded(self.normals.astype("<f4")),
            uv=encoded(self.uv.astype("<f4")),
            indices=encoded(self.indices.astype("<u4")),
            blob=self.blob,
        )


def _unpack(block, expected):
    compressed = base64.b64decode(block["data_base64"], validate=True)
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
        data = stream.read(expected + 1)
    if len(data) != expected:
        raise ValueError("Geometry buffer size does not match its metadata.")
    return data


def decode_seed(data):
    if isinstance(data, (str, Path)):
        data = Path(data).read_bytes()
    if len(data) > MAX_FILE:
        raise ValueError("Seed is too large.")
    s = json.loads(data)
    if (s.get("format"), s.get("version"), s.get("generator")) != (
        "atherium_geometry_seed",
        1,
        "quantized_triangle_mesh_v1",
    ):
        raise ValueError("Unsupported Atherium seed format.")
    n, t = s["vertex_count"], s["triangle_count"]
    if (
        not isinstance(n, int)
        or not isinstance(t, int)
        or not 3 <= n <= MAX_VERTICES
        or not 1 <= t <= MAX_TRIANGLES
    ):
        raise ValueError("Invalid vertex or triangle count.")
    p, i = s["position_encoding"], s["index_encoding"]
    for block, kind, components in ((p, "uint16_quantized", 3), (i, "uint32", 1)):
        if (
            block.get("type"),
            block.get("components"),
            block.get("compression"),
            block.get("byte_order"),
        ) != (kind, components, "gzip", "little"):
            raise ValueError("Unsupported geometry encoding.")
    lo, hi = (
        np.array(p["bounds_min"], dtype=np.float32),
        np.array(p["bounds_max"], dtype=np.float32),
    )
    if (
        lo.shape != (3,)
        or hi.shape != (3,)
        or not np.isfinite([lo, hi]).all()
        or (hi < lo).any()
    ):
        raise ValueError("Invalid bounds.")
    v = (
        np.frombuffer(_unpack(p, n * 6), dtype="<u2").reshape(n, 3).astype(np.float32)
        / 65535
        * (hi - lo)
        + lo
    )
    idx = np.frombuffer(_unpack(i, t * 12), dtype="<u4").copy()
    if idx.max() >= n:
        raise ValueError("Triangle index exceeds vertex count.")
    faces = idx.reshape(-1, 3)
    normal = np.zeros_like(v)
    cross = np.cross(v[faces[:, 1]] - v[faces[:, 0]], v[faces[:, 2]] - v[faces[:, 0]])
    for axis in range(3):
        np.add.at(normal, faces[:, axis], cross)
    length = np.linalg.norm(normal, axis=1)
    zero = length < 1e-9
    normal[zero] = [0, 1, 0]
    length[zero] = 1
    normal /= length[:, None]
    span = v.max(axis=0) - v.min(axis=0)
    minimum = v.min(axis=0)
    center = (v.max(axis=0) + minimum) / 2
    largest = max(float(span.max()), 0.1)
    if span.min() < largest * 0.12:
        axes = [a for a in range(3) if a != int(span.argmin())]
        uv = (v - minimum)[:, axes]
    else:
        angle = np.arctan2(v[:, 2] - center[2], v[:, 0] - center[0]) + np.pi
        uv = np.column_stack((angle * max(span[0], span[2]) / 2, v[:, 1] - minimum[1]))
    # Same camera fit for all products; UVs retain original model-space tile sizes.
    v = (v - center) * (2.2 / largest)
    source = Path(str(s.get("source_asset", "Asset"))).stem
    matched = re.match(r"(\d+)_(.+)", source)
    title = str(
        s.get("product_title") or (matched[2].replace("_", " ") if matched else source)
    )
    product_id = str(s.get("product_id") or (matched[1] if matched else ""))
    return Mesh(
        title,
        product_id,
        v.astype(np.float32),
        normal.astype(np.float32),
        uv.astype(np.float32),
        idx,
    )


def import_assets(path, destination):
    """Validate before copying; never extract ZIP paths into the filesystem."""
    path = Path(path)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    candidates = []
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            files = [
                f
                for f in z.infolist()
                if not f.is_dir()
                and f.filename.lower().endswith((".txt", ".json"))
                and not f.filename.startswith("__MACOSX/")
            ]
            if len(files) > 100:
                raise ValueError("Import at most 100 seeds per archive.")
            for f in files:
                if f.file_size > MAX_FILE:
                    raise ValueError("Seed archive contains an oversized file.")
                candidates.append((Path(f.filename).name, z.read(f)))
    else:
        if path.stat().st_size > MAX_FILE:
            raise ValueError("Seed is too large.")
        candidates = [(path.name, path.read_bytes())]
    decoded = []
    errors = []
    for name, data in candidates:
        try:
            mesh = decode_seed(data)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            errors.append(name + ": " + str(exc))
            continue
        decoded.append((name, data, mesh))
    if not decoded:
        raise ValueError(
            "No compatible geometry seeds found. " + ("; ".join(errors[:2]))
        )
    import hashlib

    result = []
    for name, data, mesh in decoded:
        identity = hashlib.sha256(data).hexdigest()[:20]
        out = destination / (identity + ".geometry-seed.txt")
        out.write_bytes(data)
        result.append(
            dict(
                id=identity,
                title=mesh.title,
                product_id=mesh.product_id,
                path=str(out),
                vertices=len(mesh.positions),
                triangles=len(mesh.indices) // 3,
            )
        )
    return result


def blob_mesh():
    rows, cols = 30, 44
    v = []
    uv = []
    indices = []
    for row in range(rows + 1):
        theta = row / rows * np.pi
        for col in range(cols + 1):
            phi = col / cols * np.pi * 2
            v.append(
                [
                    np.sin(theta) * np.cos(phi),
                    np.cos(theta),
                    np.sin(theta) * np.sin(phi),
                ]
            )
            uv.append([col / cols, 1 - row / rows])
    for row in range(rows):
        for col in range(cols):
            a = row * (cols + 1) + col
            b = a + cols + 1
            indices.extend([a, a + 1, b, a + 1, b + 1, b])
    v = np.array(v, dtype=np.float32)
    return Mesh(
        "Atherium",
        "",
        v,
        v.copy(),
        np.array(uv, dtype=np.float32),
        np.array(indices, dtype=np.uint32),
        True,
    )


def search_assets(assets, query):
    tokens = re.findall(r"[a-z0-9]+", query.lower())
    return [
        a
        for a in assets
        if all(t in re.sub(r"[^a-z0-9]+", " ", a["title"].lower()) for t in tokens)
    ]
