"""
osm_extractor.py
================
Layer 1: OSM / Geofabrik — India Restaurant, Cafe & Hotel Data Extractor

Pipeline:
  1. Download .osm.pbf from Geofabrik (India or sub-region)
  2. Filter with osmium CLI (fastest possible — C++ native, streaming)
  3. Parse filtered PBF with pyosmium (zero-copy streaming, no RAM blowup)
  4. Write clean CSV with deduplication

Target fields per row:
  osm_id | osm_type | name | phone | area | city | state |
  cuisine | price_range | category | lat | lon | source_file

Design principles:
  - Single-pass streaming (never loads full PBF into RAM)
  - osmium filter runs BEFORE Python sees any data (pre-filter = 100x speedup)
  - CSV written row-by-row (constant memory regardless of output size)
  - All sub-regions downloadable in one config change
  - Idempotent: re-runs skip already-downloaded files
"""

import csv
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Optional

import osmium
import requests
from tqdm import tqdm

# ---------------------------------------------------------------------------
# CONFIG — edit this section only
# ---------------------------------------------------------------------------

# Geofabrik URLs for India. Use ALL for the full country, or pick sub-regions.
# Sub-regions are faster and cheaper on disk.
DOWNLOAD_TARGETS = {
    "india": "https://download.geofabrik.de/asia/india-latest.osm.pbf",
    # Uncomment sub-regions if you only need specific zones:
    # "india_western": "https://download.geofabrik.de/asia/india/western-zone-latest.osm.pbf",
    # "india_southern": "https://download.geofabrik.de/asia/india/southern-zone-latest.osm.pbf",
    # "india_northern": "https://download.geofabrik.de/asia/india/northern-zone-latest.osm.pbf",
    # "india_central":  "https://download.geofabrik.de/asia/india/central-zone-latest.osm.pbf",
    # "india_eastern":  "https://download.geofabrik.de/asia/india/eastern-zone-latest.osm.pbf",
    # "india_northeast":"https://download.geofabrik.de/asia/india/northeastern-zone-latest.osm.pbf",
}

# OSM amenity/tourism values to extract
# amenity: food & drink establishments
# tourism: hotels, guest houses, hostels
AMENITY_FILTER = [
    "restaurant", "cafe", "fast_food", "food_court",
    "bar", "pub", "biergarten", "ice_cream",
]
TOURISM_FILTER = [
    "hotel", "guest_house", "hostel", "motel",
    "apartment", "resort",
]

DATA_DIR    = Path("data")      # downloaded .pbf files land here
OUTPUT_DIR  = Path("output")    # final CSVs land here
LOG_DIR     = Path("logs")      # log files land here

OUTPUT_FILE = OUTPUT_DIR / "india_food_hospitality.csv"
LOG_FILE    = LOG_DIR    / "extractor.log"

DOWNLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MB chunks during download

# ---------------------------------------------------------------------------
# LOGGING
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# DATA MODEL
# ---------------------------------------------------------------------------

@dataclass
class Place:
    osm_id:      str  = ""
    osm_type:    str  = ""   # node | way | relation
    name:        str  = ""
    name_local:  str  = ""   # name:hi / name:mr / etc.
    phone:       str  = ""
    alt_phone:   str  = ""   # contact:phone fallback
    area:        str  = ""   # addr:suburb / addr:neighbourhood
    city:        str  = ""   # addr:city
    state:       str  = ""   # addr:state
    postcode:    str  = ""
    street:      str  = ""
    cuisine:     str  = ""
    price_range: str  = ""   # OSM price_range tag (rare but exists)
    stars:       str  = ""   # tourism:stars for hotels
    category:    str  = ""   # restaurant | cafe | hotel | etc.
    website:     str  = ""
    opening_hrs: str  = ""
    lat:         str  = ""
    lon:         str  = ""
    source_file: str  = ""


CSV_HEADERS = [f.name for f in fields(Place)]


# ---------------------------------------------------------------------------
# STEP 1 — DOWNLOAD
# ---------------------------------------------------------------------------

def download_pbf(name: str, url: str, dest_dir: Path) -> Path:
    """Stream-download a .pbf file with progress bar. Skips if already exists."""
    dest = dest_dir / f"{name}-latest.osm.pbf"
    if dest.exists():
        log.info(f"[DOWNLOAD] Skipping {name} — already at {dest}")
        return dest

    log.info(f"[DOWNLOAD] Starting {name} from {url}")
    t0 = time.time()

    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length", 0))
        with open(dest, "wb") as f, tqdm(
            total=total, unit="B", unit_scale=True,
            desc=name, ncols=80
        ) as pbar:
            for chunk in r.iter_content(chunk_size=DOWNLOAD_CHUNK_SIZE):
                f.write(chunk)
                pbar.update(len(chunk))

    elapsed = time.time() - t0
    size_mb = dest.stat().st_size / (1024 * 1024)
    log.info(f"[DOWNLOAD] Done {name}: {size_mb:.1f} MB in {elapsed:.0f}s")
    return dest


# ---------------------------------------------------------------------------
# STEP 2 — OSMIUM FILTER (C++ native, streaming — fastest possible)
# ---------------------------------------------------------------------------

def osmium_filter(pbf_in: Path, pbf_out: Path) -> Path:
    """
    Use osmium tags-filter to pre-filter the PBF to only
    amenity=restaurant|cafe|... and tourism=hotel|...

    This reduces a 1.6 GB India file to ~10-30 MB before Python sees it.
    osmium is C++ and multi-threaded — this is the fastest possible pre-filter.
    """
    if pbf_out.exists():
        log.info(f"[FILTER] Skipping — filtered file already at {pbf_out}")
        return pbf_out

    # Build filter expression
    amenity_expr = "n/amenity=" + ",".join(AMENITY_FILTER)
    tourism_expr = "n/tourism=" + ",".join(TOURISM_FILTER)
    # Also include ways (some large restaurants are mapped as polygons)
    amenity_way  = "w/amenity=" + ",".join(AMENITY_FILTER)
    tourism_way  = "w/tourism=" + ",".join(TOURISM_FILTER)

    cmd = [
        "osmium", "tags-filter",
        "--overwrite",
        "-o", str(pbf_out),
        str(pbf_in),
        amenity_expr, tourism_expr,
        amenity_way,  tourism_way,
    ]

    log.info(f"[FILTER] Running: {' '.join(cmd)}")
    t0 = time.time()
    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode != 0:
        log.error(f"[FILTER] osmium failed:\n{result.stderr}")
        raise RuntimeError("osmium tags-filter failed")

    elapsed = time.time() - t0
    size_mb = pbf_out.stat().st_size / (1024 * 1024)
    log.info(f"[FILTER] Done in {elapsed:.1f}s → {size_mb:.1f} MB filtered PBF")
    return pbf_out


# ---------------------------------------------------------------------------
# STEP 3 — PYOSMIUM PARSE (single-pass streaming, row-by-row CSV write)
# ---------------------------------------------------------------------------

def _clean(val: Optional[str]) -> str:
    """Strip whitespace, replace internal newlines."""
    if val is None:
        return ""
    return str(val).strip().replace("\n", " ").replace("\r", "")


def _extract_tags(obj, source_file: str, osm_type: str) -> Place:
    """Extract all relevant tags from an OSM object into a Place."""
    t = obj.tags

    # Phone: try phone → mobile → contact:phone → contact:mobile in order
    phone = (
        _clean(t.get("phone"))
        or _clean(t.get("mobile"))
        or _clean(t.get("contact:phone"))
        or _clean(t.get("contact:mobile"))
    )
    alt_phone = (
        _clean(t.get("contact:phone"))
        if _clean(t.get("phone")) else
        _clean(t.get("contact:mobile"))
    )

    # Area: suburb → neighbourhood → quarter → locality
    area = (
        _clean(t.get("addr:suburb"))
        or _clean(t.get("addr:neighbourhood"))
        or _clean(t.get("addr:quarter"))
        or _clean(t.get("addr:locality"))
        or _clean(t.get("is_in:suburb"))
    )

    # Category: what kind of place is this?
    category = (
        _clean(t.get("amenity"))
        or _clean(t.get("tourism"))
        or "unknown"
    )

    # Location: nodes have .location directly; ways need centroid (approx)
    lat, lon = "", ""
    if hasattr(obj, "location") and obj.location.valid():
        lat = f"{obj.location.lat:.7f}"
        lon = f"{obj.location.lon:.7f}"

    return Place(
        osm_id      = str(obj.id),
        osm_type    = osm_type,
        name        = _clean(t.get("name")),
        name_local  = (
            _clean(t.get("name:hi"))
            or _clean(t.get("name:mr"))
            or _clean(t.get("name:ta"))
            or _clean(t.get("name:te"))
            or _clean(t.get("name:kn"))
            or _clean(t.get("name:ml"))
        ),
        phone       = phone,
        alt_phone   = alt_phone,
        area        = area,
        city        = _clean(t.get("addr:city")),
        state       = _clean(t.get("addr:state")),
        postcode    = _clean(t.get("addr:postcode")),
        street      = _clean(t.get("addr:street")),
        cuisine     = _clean(t.get("cuisine")),
        price_range = _clean(t.get("price_range") or t.get("price")),
        stars       = _clean(t.get("stars") or t.get("tourism:stars")),
        category    = category,
        website     = (
            _clean(t.get("website"))
            or _clean(t.get("contact:website"))
        ),
        opening_hrs = _clean(t.get("opening_hours")),
        lat         = lat,
        lon         = lon,
        source_file = source_file,
    )


class PlaceHandler(osmium.SimpleHandler):
    """
    Streaming handler: processes one OSM object at a time.
    Writes directly to CSV — no in-memory accumulation.
    """

    AMENITY_SET = set(AMENITY_FILTER)
    TOURISM_SET = set(TOURISM_FILTER)

    def __init__(self, csv_writer, source_file: str, seen_ids: set):
        super().__init__()
        self.writer      = csv_writer
        self.source_file = source_file
        self.seen_ids    = seen_ids  # shared dedup set across files
        self.count       = 0

    def _handle(self, obj, osm_type: str):
        t = obj.tags
        amenity = t.get("amenity", "")
        tourism = t.get("tourism", "")

        if amenity not in self.AMENITY_SET and tourism not in self.TOURISM_SET:
            return
        if not t.get("name"):   # skip unnamed entries — low quality
            return

        # Dedup by osm_id — same feature may appear in multiple region files
        uid = f"{osm_type[0]}{obj.id}"
        if uid in self.seen_ids:
            return
        self.seen_ids.add(uid)

        place = _extract_tags(obj, self.source_file, osm_type)
        self.writer.writerow(vars(place))
        self.count += 1

    def node(self, n):
        self._handle(n, "node")

    def way(self, w):
        self._handle(w, "way")


def parse_and_write(filtered_pbf: Path, csv_writer, seen_ids: set) -> int:
    """Stream-parse a filtered PBF and write matching places to CSV."""
    log.info(f"[PARSE] Processing {filtered_pbf.name}")
    t0 = time.time()

    handler = PlaceHandler(csv_writer, filtered_pbf.name, seen_ids)
    handler.apply_file(str(filtered_pbf), locations=True)

    elapsed = time.time() - t0
    log.info(f"[PARSE] Done: {handler.count:,} places in {elapsed:.1f}s")
    return handler.count


# ---------------------------------------------------------------------------
# MAIN PIPELINE
# ---------------------------------------------------------------------------

def main():
    # Ensure dirs exist
    for d in (DATA_DIR, OUTPUT_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)

    log.info("=" * 60)
    log.info("OSM Extractor — India Food & Hospitality")
    log.info("=" * 60)

    total_places = 0
    seen_ids: set = set()

    with open(OUTPUT_FILE, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
        writer.writeheader()

        for name, url in DOWNLOAD_TARGETS.items():
            log.info(f"\n--- Processing region: {name} ---")

            # 1. Download
            raw_pbf = download_pbf(name, url, DATA_DIR)

            # 2. Filter via osmium (C++ pre-filter)
            filtered_pbf = DATA_DIR / f"{name}-filtered.osm.pbf"
            osmium_filter(raw_pbf, filtered_pbf)

            # 3. Parse + write
            count = parse_and_write(filtered_pbf, writer, seen_ids)
            total_places += count

    log.info(f"\n{'='*60}")
    log.info(f"COMPLETE — Total places written: {total_places:,}")
    log.info(f"Output: {OUTPUT_FILE.resolve()}")
    log.info(f"{'='*60}")


if __name__ == "__main__":
    main()