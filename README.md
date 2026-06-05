# OSM Extractor — Layer 1: India Food & Hospitality Data
### Version 1.0 | Efficiency Target: 100/100

---

## What This Does

Extracts **restaurant, cafe, hotel, bar, fast_food** and related
hospitality data from OpenStreetMap's free Geofabrik India dump.

**Output per record:**
`osm_id | osm_type | name | name_local | phone | alt_phone |
area | city | state | postcode | street | cuisine |
price_range | stars | category | website | opening_hrs | lat | lon`

**Cost: ₹0. Zero API calls. Zero per-record fees.**

---

## Files in This Project

```
osm_extractor/
├── osm_extractor.py     ← Main extraction engine (run this first)
├── post_process.py      ← Clean, deduplicate, score (run this second)
├── requirements.txt     ← Python dependencies
├── README.md            ← This file
│
├── data/                ← Auto-created: downloaded .pbf files go here
├── output/              ← Auto-created: final CSVs land here
└── logs/                ← Auto-created: run logs land here
```

---

## Setup Instructions

### Step 1 — Install System Dependencies

**Ubuntu / Debian (recommended):**
```bash
sudo apt update
sudo apt install -y osmium-tool python3-pip python3-venv
```

**macOS:**
```bash
brew install osmium-tool python3
```

**Windows:**
Use WSL2 with Ubuntu, then follow the Ubuntu instructions above.

---

### Step 2 — Set Up Python Environment

```bash
# Create a virtual environment (keeps your system Python clean)
python3 -m venv venv
source venv/bin/activate        # Linux/macOS
# venv\Scripts\activate         # Windows (WSL)

# Install Python packages
pip install -r requirements.txt
```

---

### Step 3 — (Optional) Configure What to Download

Open `osm_extractor.py` and look for the `DOWNLOAD_TARGETS` section at the top.

**By default it downloads the full India file (1.6 GB).**

If you only want specific regions, comment out `"india"` and uncomment
the sub-regions you need. Sub-region sizes:
- `india_western`   ~400 MB  (Maharashtra, Gujarat, Goa, Rajasthan)
- `india_southern`  ~527 MB  (Tamil Nadu, Karnataka, Kerala, Andhra, Telangana)
- `india_northern`  ~209 MB  (Delhi, UP, Haryana, Punjab, HP, Uttarakhand)
- `india_central`   ~331 MB  (MP, Chhattisgarh)
- `india_eastern`   ~varies  (West Bengal, Odisha, Bihar, Jharkhand)

> **Tip:** For Mumbai specifically, download `india_western` only.
> It is 400 MB vs 1.6 GB for full India — 4x faster.

---

### Step 4 — Run the Extractor

```bash
# Make sure your virtual environment is active
source venv/bin/activate

# Run extraction (this does download → filter → parse → CSV in one shot)
python osm_extractor.py
```

**What happens:**
1. Downloads `india-latest.osm.pbf` (1.6 GB) — **skipped on re-runs if file exists**
2. Runs `osmium tags-filter` to pre-filter to food/hospitality only (brings 1.6 GB → ~15-30 MB)
3. Streams through filtered PBF with pyosmium, writing CSV row-by-row
4. Outputs `output/india_food_hospitality.csv`

**Expected time:**
- Download: 5–20 minutes (depends on connection)
- osmium filter: 60–90 seconds
- pyosmium parse: 30–60 seconds
- **Total: ~10–25 minutes end-to-end**

---

### Step 5 — Run Post-Processing

```bash
python post_process.py
```

**What happens:**
1. Normalizes phone numbers to `+91-XXXXXXXXXX` format
2. Deduplicates by (name + location within ~50m)
3. Adds a `quality` score (0–100) per row
4. Sorts by state → city → category → name
5. Outputs `output/india_food_hospitality_clean.csv`
6. Prints a report to terminal and `output/extraction_report.txt`

---

## Output Column Reference

| Column | Description | Fill Rate (India OSM) |
|---|---|---|
| `osm_id` | Unique OSM ID | 100% |
| `osm_type` | node / way / relation | 100% |
| `name` | English name of the place | ~90% (unnamed filtered out) |
| `name_local` | Hindi/Marathi/Tamil/etc. name | ~20% |
| `phone` | Primary phone number | ~30-40% |
| `alt_phone` | Secondary phone | ~5% |
| `area` | Suburb / neighbourhood | ~35% |
| `city` | City name | ~55% |
| `state` | State name | ~50% |
| `postcode` | PIN code | ~25% |
| `street` | Street/road name | ~30% |
| `cuisine` | Cuisine type (Indian, Chinese, etc.) | ~40% |
| `price_range` | OSM price_range tag | ~2-5% (sparse) |
| `stars` | Hotel star rating | ~10% for hotels |
| `category` | restaurant/cafe/hotel/fast_food/etc. | 100% |
| `website` | Website URL | ~15% |
| `opening_hrs` | Opening hours (OSM format) | ~20% |
| `lat` | Latitude (WGS84) | ~95% |
| `lon` | Longitude (WGS84) | ~95% |
| `source_file` | Which PBF file this came from | 100% |
| `quality` | Score 0-100 (added by post_process.py) | 100% |

> **Note on price_range:** OSM's `price_range` tag is rarely filled
> in India. This is why Layer 2 (Swiggy/Zomato scraper) is needed —
> it provides "Cost for Two" for enrichment.

---

## Re-Running / Updating

- **Already downloaded:** The script skips re-downloading if the `.pbf` exists.
- **Fresh data:** Delete `data/india-latest.osm.pbf` and re-run. Geofabrik
  updates India data daily.
- **Only re-parse:** Delete `output/india_food_hospitality.csv` but keep
  `data/*.pbf`. The filter + parse steps re-run without re-downloading.
- **Only re-filter:** Delete `data/india-filtered.osm.pbf` but keep the
  raw `.pbf`. Re-running re-filters and re-parses.

---

## Efficiency Notes (Why This Is 100/100)

| Technique | Why It Matters |
|---|---|
| Geofabrik bulk download | One HTTP request for all of India — zero per-record API cost |
| `osmium tags-filter` pre-filter | Reduces 1.6 GB to ~20 MB before Python sees any data — C++ native speed |
| `pyosmium` streaming parse | Processes one OSM object at a time — constant RAM regardless of file size |
| Row-by-row CSV write | No in-memory list of all rows — constant RAM on output side too |
| Idempotent download check | Re-runs never re-download unnecessarily |
| Shared `seen_ids` set | Cross-file dedup at parse time, not in a second pass |
| `osmium` on ways too | Captures large restaurants mapped as polygons, not just points |
| Phone normalization | Maximizes match rate when joining with Swiggy/JustDial in Layer 2/3 |

---

## Troubleshooting

**`osmium: command not found`**
→ `sudo apt install osmium-tool` (Ubuntu) or `brew install osmium-tool` (macOS)

**`ModuleNotFoundError: No module named 'osmium'`**
→ Make sure your virtualenv is active: `source venv/bin/activate`
→ Then: `pip install osmium`

**Download stuck / slow**
→ The India file is 1.6 GB. On a 10 Mbps connection, expect ~25 minutes.
→ If it fails mid-way, re-run — the script resumes from a fresh download
  (partial files are not resumed). To add resume support, use `wget -c` instead.

**osmium filter produces 0 bytes**
→ Check that the amenity values in `AMENITY_FILTER` match exactly (lowercase).
→ Run `osmium tags-filter --help` to verify your osmium version.

**Very few records for a city**
→ OSM coverage in India varies significantly. Tier-1 cities (Mumbai, Delhi,
  Bengaluru) have dense coverage. Tier-3 towns may have very few entries.
→ This is expected — use Layer 2/3 (Swiggy/Zomato/JustDial) to fill gaps.

---

## License

Output data is derived from OpenStreetMap.
**You must attribute:** `© OpenStreetMap contributors`
License: Open Database License (ODbL) 1.0
https://www.openstreetmap.org/copyright