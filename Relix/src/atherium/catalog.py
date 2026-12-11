"""Versioned aggregate ZIP reader. Fetch only the selected catalog entries."""

from pathlib import Path
from urllib.parse import urlsplit
import hashlib, io, json, re, struct, zipfile, threading
from functools import wraps


def serialized(method):
    @wraps(method)
    def run(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)

    return run


import requests

LIMIT = 32 * 1024 * 1024
SEED_SUFFIXES = (".geometry-seed_v1.txt", ".geometry-seed_v2.txt")


def secure_url(url):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Use an HTTPS catalog endpoint without embedded credentials.")
    return url


def bounded_get(url, *, headers=None, limit=LIMIT, timeout=(10, 45)):
    with requests.get(
        secure_url(url),
        headers=headers,
        stream=True,
        timeout=timeout,
        allow_redirects=False,
    ) as response:
        try:
            from sdk.api_response import checked
        except ImportError:
            if not 200 <= response.status_code < 300:
                raise RuntimeError(response.text)
        else:
            checked(response)
        if response.is_redirect:
            raise ValueError("The catalog endpoint must use its final HTTPS address.")
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError("Catalog response exceeds its size limit.")
        return response, bytes(data)


class RangeFile(io.RawIOBase):
    def __init__(self, url, size, *, base=0, length=None, cache=None, headers=None):
        self.url = secure_url(url)
        self.headers = headers
        self.total = int(size)
        self.base = base
        self.size = self.total if length is None else length
        self.pos = 0
        self.cache = Path(cache) if cache else None
        if self.cache:
            self.cache.mkdir(parents=True, exist_ok=True)

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, n, whence=0):
        value = n + (self.pos if whence == 1 else self.size if whence == 2 else 0)
        if value < 0 or value > self.size:
            raise ValueError("Invalid archive seek.")
        self.pos = value
        return value

    def read(self, n=-1):
        n = min(n if n >= 0 else self.size - self.pos, self.size - self.pos)
        if n <= 0:
            return b""
        if n > LIMIT:
            if n > 256 * 1024 * 1024:
                raise ValueError("Archive entry exceeds the download limit.")
            parts = []
            remaining = n
            while remaining:
                part = self.read(min(LIMIT, remaining))
                parts.append(part)
                remaining -= len(part)
            return b"".join(parts)
        start = self.base + self.pos
        end = start + n - 1
        cached = (
            self.cache / (str(start) + "-" + str(end) + ".bin") if self.cache else None
        )
        if cached and cached.exists():
            data = cached.read_bytes()
            if len(data) == n:
                self.pos += n
                return data
        response, data = bounded_get(
            self.url,
            headers={
                **(self.headers() if callable(self.headers) else self.headers or {}),
                "Range": f"bytes={start}-{end}",
                "Accept-Encoding": "identity",
            },
            limit=n,
        )
        expected = f"bytes {start}-{end}/{self.total}"
        if (
            response.status_code != 206
            or response.headers.get("Content-Range") != expected
            or len(data) != n
        ):
            raise ValueError("The release server must honor exact byte ranges.")
        if cached:
            temp = cached.with_suffix(".tmp")
            temp.write_bytes(data)
            temp.replace(cached)
        self.pos += n
        return data


class Catalog:
    def __init__(self, root, token_provider=None, auth_origin=None):
        self.token_provider = token_provider or (lambda: "")
        self.auth_origin = auth_origin
        self.endpoint_origin = None
        self.lock = threading.RLock()
        self.root = Path(root) / "catalog"
        self.root.mkdir(parents=True, exist_ok=True)
        self.pointer = self.root / "current.json"
        self.descriptor = None
        self.archives = []
        self.entries = {}
        self.products = []
        self.version = "starter"
        if self.pointer.exists():
            try:
                self.descriptor = json.loads(self.pointer.read_text())
            except (OSError, ValueError):
                pass
        self.open_archive()

    @staticmethod
    def origin(url):
        parsed = urlsplit(url)
        return parsed.scheme, parsed.hostname, parsed.port or 443

    def auth_headers(self, url):
        if not self.auth_origin or self.origin(url) != self.origin(self.auth_origin):
            return {}
        token = self.token_provider()
        return {"Authorization": "Bearer " + token} if token else {}

    def _register(self, archive, depth=0):
        self.archives.append(archive)
        if len(archive.infolist()) > 10000:
            raise ValueError("Too many catalog entries.")
        for item in archive.infolist():
            if item.is_dir():
                continue
            if item.filename.lower().endswith(".zip") and depth < 2:
                if isinstance(archive.fp, RangeFile):
                    if item.compress_type != zipfile.ZIP_STORED:
                        raise ValueError(
                            "Nested release ZIPs must use stored transport entries."
                        )
                    stream = archive.fp
                    stream.seek(item.header_offset)
                    header = stream.read(30)
                    name_len, extra_len = struct.unpack_from("<HH", header, 26)
                    base = stream.base + item.header_offset + 30 + name_len + extra_len
                    nested = RangeFile(
                        stream.url,
                        stream.total,
                        base=base,
                        length=item.file_size,
                        cache=stream.cache,
                        headers=stream.headers,
                    )
                else:
                    if item.file_size > LIMIT:
                        continue
                    nested = io.BytesIO(archive.read(item))
                self._register(zipfile.ZipFile(nested), depth + 1)
            elif item.filename.endswith(("index.json", *SEED_SUFFIXES, ".json")):
                self.entries[item.filename] = (archive, item)

    def open_archive(self):
        self.entries = {}
        self.archives = []
        if self.descriptor:
            self.version = str(self.descriptor["version"])
            self.endpoint_origin = (
                self.descriptor.get("origin") or self.descriptor["url"]
            )
            stream = RangeFile(
                self.descriptor["url"],
                self.descriptor["size"],
                headers=lambda: self.auth_headers(self.descriptor["url"]),
                cache=self.root
                / "ranges"
                / hashlib.sha256(self.descriptor["url"].encode()).hexdigest()[:24],
            )
        else:
            stream = Path(__file__).with_name("starter-catalog.zip")
        self._register(zipfile.ZipFile(stream))
        name = next(
            (
                n
                for n in self.entries
                if n.endswith("index.json")
                and ("printful" in n.lower() or n == "index.json")
            ),
            None,
        )
        if not name:
            raise ValueError("Release contains no Printful index.")
        self.products = json.loads(self.read(name)).get("products", [])
        if not isinstance(self.products, list) or len(self.products) > 10000:
            raise ValueError("Invalid product index.")

    @serialized
    def read(self, name):
        archive, item = self.entries[name]
        if item.file_size > 256 * 1024 * 1024 or item.compress_size > 256 * 1024 * 1024:
            raise ValueError("Catalog entry exceeds its size limit.")
        folder = (
            self.root
            / hashlib.sha256(
                (self.version + json.dumps(self.descriptor, sort_keys=True)).encode()
            ).hexdigest()[:24]
        )
        folder.mkdir(exist_ok=True)
        cache = folder / (hashlib.sha256(name.encode()).hexdigest() + ".bin")
        if cache.exists():
            return cache.read_bytes()
        value = archive.read(item)  # ZipFile verifies CRC before anything is committed.
        temp = cache.with_suffix(".tmp")
        temp.write_bytes(value)
        temp.replace(cache)
        return value

    @serialized
    def model_manifest(self, supplier):
        paths = {
            "google": ("models/google/index.json", "atheria.google-managed-models.v1"),
            "on_demand": ("models/on-demand/index.json", "atheria.on-demand-models.v1"),
        }
        if supplier not in paths:
            raise ValueError("Unknown model supplier.")
        name, schema = paths[supplier]
        if name not in self.entries:
            raise ValueError("This model catalog is awaiting an aggregate release.")
        _, item = self.entries[name]
        if item.file_size > 16 * 1024 * 1024:
            raise ValueError("Model catalog exceeds its size limit.")
        value = json.loads(self.read(name))
        if (not isinstance(value, dict) or value.get("schema") != schema
                or not isinstance(value.get("models"), list) or value.get("model_count") != len(value["models"])):
            raise ValueError("Invalid model catalog.")
        return value

    @serialized
    def update(self, endpoint):
        self.endpoint_origin = secure_url(endpoint)
        _, raw = bounded_get(endpoint, headers=self.auth_headers(endpoint), limit=65536)
        descriptor = json.loads(raw)
        if descriptor.get("schema") != "atherial-app-release-v1":
            raise ValueError("Unsupported release descriptor.")
        secure_url(descriptor["url"])
        if self.origin(descriptor["url"]) != self.origin(endpoint):
            raise ValueError(
                "Release URLs must stay on the authenticated catalog origin."
            )
        descriptor["origin"] = endpoint
        size = int(descriptor["size"])
        if not 22 <= size <= 16 * 1024**3:
            raise ValueError("Invalid release size.")
        if self.descriptor and all(
            str(descriptor.get(k)) == str(self.descriptor.get(k))
            for k in ("version", "generation", "url")
        ):
            return False
        old = self.descriptor
        try:
            self.descriptor = descriptor
            self.open_archive()
        except Exception:
            self.descriptor = old
            self.open_archive()
            raise
        temp = self.pointer.with_suffix(".tmp")
        temp.write_text(json.dumps(descriptor))
        temp.replace(self.pointer)
        return True

    def search(self, query):
        tokens = re.findall(r"[a-z0-9]+", query.lower())
        matches = [
            p
            for p in self.products
            if all(
                t
                in re.findall(
                    r"[a-z0-9]+", p.get("name", "").lower().replace("tshirt", "t shirt")
                )
                for t in tokens
            )
        ]
        available = {
            Path(n).name.split("_")[0]
            for n in self.entries
            if n.endswith(SEED_SUFFIXES)
        }
        return sorted(matches, key=lambda p: str(p["id"]) not in available)

    @serialized
    def product(self, pid):
        name = next(
            (
                n
                for n in self.entries
                if n.endswith("/products/" + str(pid) + ".json")
                or n == "products/" + str(pid) + ".json"
            ),
            None,
        )
        if not name:
            raise ValueError(
                "Product details are unavailable in this preview; connect the release endpoint."
            )
        return json.loads(self.read(name))

    @serialized
    def asset(self, pid):
        name = next(
            (
                n
                for n in sorted(
                    self.entries,
                    key=lambda name: (not name.endswith(".geometry-seed_v2.txt"), name),
                )
                if Path(n).name.startswith(str(pid) + "_") and n.endswith(SEED_SUFFIXES)
            ),
            None,
        )
        if not name:
            raise ValueError(
                "No compatible geometry for this product in the current release."
            )
        from .seeds import decode_seed

        data = self.read(name)
        mesh = decode_seed(data)
        identity = hashlib.sha256(data).hexdigest()
        out = self.root / (identity + ".geometry-seed.txt")
        if not out.exists():
            out.write_bytes(data)
        return (
            dict(
                id=identity,
                title=mesh.title,
                product_id=mesh.product_id,
                path=str(out),
                vertices=len(mesh.positions),
                triangles=len(mesh.indices) // 3,
            ),
            mesh.payload(),
            {
                "product": next(
                    (dict(row) for row in self.products if str(row["id"]) == str(pid)),
                    {"id": pid},
                )
            },
        )
