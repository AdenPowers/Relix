"""Search the exported Relix catalog with Atherium's original search logic."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from atherium.catalog import Catalog

with TemporaryDirectory() as cache:
    catalog = Catalog(cache)
    rows = catalog.search(" ".join(sys.argv[1:]))
    for row in rows:
        print(row["id"], row["name"], sep="  ")
