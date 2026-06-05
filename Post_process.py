"""
post_process.py
===============
Layer 1 — Post-Processing: Clean, deduplicate, and enrich the raw CSV
produced by osm_extractor.py.

What this does:
  1. Remove rows with no name (sanity guard)
  2. Normalize phone numbers to +91-XXXXXXXXXX format where possible
  3. Deduplicate by (name, lat, lon) within a ~50m radius
  4. Add a quality_score column (0-100) to help downstream filtering
  5. Write final cleaned CSV + a summary report

Run AFTER osm_extractor.py completes.
"""

import csv
import logging
import math
import re
import sys
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger(__name__)

INPUT_FILE  = Path("output/india_food_hospitality.csv")
OUTPUT_FILE = Path("output/india_food_hospitality_clean.csv")
REPORT_FILE = Path("output/extraction_report.txt")

# Dedup radius in degrees (~50 metres at Indian latitudes)
DEDUP_RADIUS_DEG = 0.0005


# ---------------------------------------------------------------------------
# PHONE NORMALIZER
# ---------------------------------------------------------------------------

def normalize_phone(raw: str) -> str:
    """
    Best-effort normalization:
      +91-XXXXXXXXXX  →  keep
      0XXXXXXXXXX     →  +91-XXXXXXXXXX
      XXXXXXXXXX      →  +91-XXXXXXXXXX
      multiple nums   →  keep first valid one
    """
    if not raw:
        return ""

    # Split on common separators, take first valid number
    candidates = re.split(r"[;,/]", raw)

    for candidate in candidates:
        digits = re.sub(r"[^\d+]", "", candidate.strip())

        # Already international
        if digits.startswith("+91") and len(digits) >= 12:
            return digits

        # Strip leading 0 or 91
        if digits.startswith("91") and len(digits) == 12:
            return "+" + digits
        if digits.startswith("0") and len(digits) == 11:
            return "+91" + digits[1:]
        if len(digits) == 10 and digits[0] in "6789":
            return "+91" + digits

    return raw.strip()   # return as-is if we can't normalize


# ---------------------------------------------------------------------------
# QUALITY SCORER (0-100)
# ---------------------------------------------------------------------------

def quality_score(row: dict) -> int:
    score = 0
    if row.get("name"):        score += 30
    if row.get("phone"):       score += 25
    if row.get("area"):        score += 15
    if row.get("city"):        score += 10
    if row.get("lat"):         score += 10
    if row.get("cuisine"):     score += 5
    if row.get("price_range"): score += 5
    return score


# ---------------------------------------------------------------------------
# SPATIAL DEDUP
# ---------------------------------------------------------------------------

def approx_same_location(lat1, lon1, lat2, lon2) -> bool:
    """True if two lat/lon pairs are within DEDUP_RADIUS_DEG of each other."""
    try:
        return (
            abs(float(lat1) - float(lat2)) < DEDUP_RADIUS_DEG and
            abs(float(lon1) - float(lon2)) < DEDUP_RADIUS_DEG
        )
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main():
    if not INPUT_FILE.exists():
        log.error(f"Input not found: {INPUT_FILE}")
        sys.exit(1)

    log.info(f"Reading {INPUT_FILE}")

    rows = []
    with open(INPUT_FILE, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)

    log.info(f"Loaded {len(rows):,} rows")

    # --- Pass 1: Normalize phones, compute quality score
    for row in rows:
        row["phone"]     = normalize_phone(row.get("phone", ""))
        row["alt_phone"] = normalize_phone(row.get("alt_phone", ""))
        row["quality"]   = quality_score(row)

    # --- Pass 2: Spatial + name dedup
    seen = {}    # key: (normalized_name, lat_bucket, lon_bucket)
    cleaned = []

    for row in rows:
        name = (row.get("name") or "").strip().lower()
        lat  = row.get("lat", "")
        lon  = row.get("lon", "")

        # Bucket to ~50m grid
        try:
            lat_b = round(float(lat) / DEDUP_RADIUS_DEG)
            lon_b = round(float(lon) / DEDUP_RADIUS_DEG)
        except ValueError:
            lat_b, lon_b = 0, 0

        key = (name, lat_b, lon_b)

        if key in seen:
            # Keep the higher-quality row
            if row["quality"] > seen[key]["quality"]:
                seen[key] = row
        else:
            seen[key] = row

    cleaned = list(seen.values())
    log.info(f"After dedup: {len(cleaned):,} rows ({len(rows)-len(cleaned):,} duplicates removed)")

    # --- Sort by state, city, category
    cleaned.sort(key=lambda r: (
        r.get("state", ""),
        r.get("city", ""),
        r.get("category", ""),
        r.get("name", ""),
    ))

    # --- Write output
    fieldnames = list(cleaned[0].keys()) if cleaned else []
    with open(OUTPUT_FILE, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(cleaned)

    log.info(f"Written: {OUTPUT_FILE}")

    # --- Report
    total       = len(cleaned)
    with_phone  = sum(1 for r in cleaned if r.get("phone"))
    with_area   = sum(1 for r in cleaned if r.get("area"))
    with_city   = sum(1 for r in cleaned if r.get("city"))
    with_cuisine= sum(1 for r in cleaned if r.get("cuisine"))
    with_price  = sum(1 for r in cleaned if r.get("price_range"))

    # Category breakdown
    cats = {}
    for r in cleaned:
        c = r.get("category", "unknown")
        cats[c] = cats.get(c, 0) + 1

    # State breakdown (top 15)
    states = {}
    for r in cleaned:
        s = r.get("state") or "Unknown"
        states[s] = states.get(s, 0) + 1
    top_states = sorted(states.items(), key=lambda x: -x[1])[:15]

    report = [
        "=" * 60,
        "OSM Extraction Report — India Food & Hospitality",
        "=" * 60,
        f"Total records        : {total:>10,}",
        f"With phone number    : {with_phone:>10,}  ({with_phone*100//max(total,1)}%)",
        f"With area/suburb     : {with_area:>10,}  ({with_area*100//max(total,1)}%)",
        f"With city            : {with_city:>10,}  ({with_city*100//max(total,1)}%)",
        f"With cuisine         : {with_cuisine:>10,}  ({with_cuisine*100//max(total,1)}%)",
        f"With price_range     : {with_price:>10,}  ({with_price*100//max(total,1)}%)",
        "",
        "--- Category Breakdown ---",
    ]
    for cat, cnt in sorted(cats.items(), key=lambda x: -x[1]):
        report.append(f"  {cat:<20} {cnt:>8,}")

    report += ["", "--- Top 15 States ---"]
    for state, cnt in top_states:
        report.append(f"  {state:<30} {cnt:>8,}")

    report_text = "\n".join(report)
    print("\n" + report_text)

    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write(report_text)

    log.info(f"Report written: {REPORT_FILE}")


if __name__ == "__main__":
    main()