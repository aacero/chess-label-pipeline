<div align="center">
  <a href="https://aacero.github.io/blog/">
    <img src="docs/media/la-owl.png" alt="The Lapsed Academic's Workbench" width="200">
  </a>

  <h1>Chess Library Ingestion &amp; Label Pipeline</h1>

  <p>Automated chess book cover Vision OCR, multi-source ISBN verification, Google Sheets catalog sync &amp; thermal barcode label printing</p>

  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
    <a href="https://aacero.github.io/blog/"><img src="https://img.shields.io/badge/Blog-The%20Lapsed%20Academic's%20Workbench-58a6ff" alt="Blog"></a>
  </p>
</div>

An automated pipeline to ingest chess book covers from Google Drive, perform OCR and multi-source ISBN verification, maintain a live Google Sheets catalog, auto-file processed images, and generate ready-to-print thermal barcode labels.

---

## Architecture & Workflow Overview

```mermaid
flowchart TD
    A["1. Photo Capture<br/>(2x2 grid or single covers)"] --> B["2. Upload to Google Drive Upload Folder"]
    B --> C["3. Run drive_book_pipeline.py"]
    C -->|Gemini Vision OCR| D["Extract Title, Author, Publisher"]
    D -->|Tiered Lookup: GB + OL + Gemini Search| E{"Valid ISBN Found?"}
    E -->|"Yes (Score >= 75%)"| F["books_verified.csv"]
    E -->|"No (Pre-ISBN / Unindexed)"| G["books_needs_review.csv<br/>(Assigned CHESS-000xx ID)"]
    C -->|Auto-File Photo| H["Move to Drive /Processed Folder<br/>& Tag File Description"]
    C -->|Auto-Sync| I["Live Google Sheets Catalog<br/>(Chess Club Library Catalog)"]
    G -->|Optional: resolve_review_books.py| F
    F --> J["4. Generate PDF: python generate_labels.py"]
    G -->|--review flag| J
    J --> K["labels_latest.pdf<br/>(203 DPI, 2.25x1.25' Monochrome)"]
    K --> L["5. Print to iDPRT SP420 via lp"]
```

---

## Step-by-Step Operating Workflow

### 1. Photograph Book Covers
- Place books on a flat surface and take clear, well-lit photos.
- **2×2 grid array** (4 books per photo) or single covers work best.

### 2. Upload to Google Drive
- Upload the photos to your designated Google Drive folder, configured via `CHESS_DRIVE_FOLDER_ID` in `~/.config/chess-label-pipeline/GEM` (falls back to a hardcoded default in each script if unset).

### 3. Activate Environment & Load Credentials
Open a terminal and activate the project virtual environment:
```bash
cd ~/src/chess-label-pipeline
source .venv/bin/activate
source ~/.config/chess-label-pipeline/GEM
```

**Credentials live outside the repo**, at `~/.config/chess-label-pipeline/` (not under `~/src/chess-label-pipeline/`):
- `credentials.json` — Google OAuth client secret (downloaded from Google Cloud Console)
- `token.json` — OAuth token, generated/refreshed automatically on first Drive/Sheets auth
- `GEM` — shell file exporting `GEMINI_API_KEY`, `GOOGLE_BOOKS_API_KEY`, and `CHESS_DRIVE_FOLDER_ID`, plus the printer command reference

The scripts default to this location automatically; override with the `CHESS_CREDS_FILE`, `CHESS_TOKEN_FILE`, and `CHESS_GEM_FILE` environment variables if you keep them elsewhere.

**First-time setup:** copy the checked-in `GEM.template` and fill in your real keys/folder ID:
```bash
mkdir -p ~/.config/chess-label-pipeline
cp GEM.template ~/.config/chess-label-pipeline/GEM
chmod 600 ~/.config/chess-label-pipeline/GEM
# then edit ~/.config/chess-label-pipeline/GEM with your actual values
```

### 4. Run Ingestion Pipeline
```bash
python drive_book_pipeline.py
```
**What happens automatically:**
1. **Download:** Fetches only new, unprocessed photos from Google Drive (tracked in `processed_drive_ids.json`).
2. **Vision OCR:** Extracts book titles, authors, and publishers using Gemini Vision (`gemini-3.5-flash`) with exponential retry backoff.
3. **Multi-Source ISBN Lookup:**
   - **Tier 1 (Google Books):** Queries title, author, and subtitle variations with backoff on HTTP 503/429.
   - **Tier 2 (Open Library):** Projected metadata lookup across works and editions.
   - **Tier 3 (Gemini Search Grounding):** Bibliographic search agent for rare, vintage, or out-of-print editions.
   - **Validation:** Enforces mathematical checksums (modulo 10/11) and converts ISBN-10 to EAN-13.
4. **Local CSV Storage:** Appends verified matches to `books_verified.csv` and genuine pre-ISBN/unindexed items with `CHESS-000xx` IDs to `books_needs_review.csv`.
5. **Live Google Sheets Sync:** Automatically writes and updates records in your [Chess Club Library Catalog](https://docs.google.com/spreadsheets/d/1D4u1Nn4nE83u_itnKkFHw5gq2GzcvkR2JPyao2k6XVo).
6. **Drive Auto-Filing:** Moves processed photos into the `/Processed` subfolder in Google Drive and updates each photo's description with the recognized book titles.

---

### 5. (Optional) Re-evaluate Review Queue
If you want to re-run deep search resolution on any items in `books_needs_review.csv`:
```bash
# Dry-run preview (simulates lookup without altering files):
python resolve_review_books.py --dry-run

# Live resolution (promotes matches to verified CSV & updates Google Sheets):
python resolve_review_books.py
```

---

### 6. (Optional) Manual Full Google Sheets Sync
If you ever edit the local CSV files manually and want to sync all rows to the cloud spreadsheet:
```bash
python sync_to_sheets.py
```
* **Live Catalog URL:** [https://docs.google.com/spreadsheets/d/1D4u1Nn4nE83u_itnKkFHw5gq2GzcvkR2JPyao2k6XVo](https://docs.google.com/spreadsheets/d/1D4u1Nn4nE83u_itnKkFHw5gq2GzcvkR2JPyao2k6XVo)

---

### 7. Generate Printable Thermal Labels
```bash
# Generate labels for all NEW verified books:
python generate_labels.py

# (Optional) Generate labels for pre-ISBN / review items (Code 128 asset barcodes):
python generate_labels.py --review

# (Optional) Force reprint of ALL verified books:
python generate_labels.py --all
```
- **Output:** Updates `labels_latest.pdf` and generates a timestamped batch backup (`labels_batch_YYYYMMDD_HHMMSS.pdf`).
- **De-duplication:** Tracks printed items in `printed_labels.json` so you never accidentally print duplicates.
- **Label Specs:** Formatted for 2.25" × 1.25" thermal labels at 203 DPI (456 × 254 px) with 1-bit binary monochrome thresholding.

---

### 8. Physical Thermal Printing
When the iDPRT SP420 thermal printer is powered on and loaded with 2.25" × 1.25" labels:
```bash
# lpstat -p lists configured printers and their queue names (use this to
# confirm/find the -d target if it's not iDPRTSP420 on your system)
lpstat -p
lp -d iDPRTSP420 -o media=Custom.2.25x1.25in labels_latest.pdf
```

---

## File Reference & Purpose

| File | Purpose |
| :--- | :--- |
| **`drive_book_pipeline.py`** | Main ingestion script: Drive download → Vision OCR → Multi-tier lookup → Auto-filing → Sheets sync. |
| **`isbn_lookup.py`** | Reusable lookup engine (Google Books, Open Library, Gemini Search Grounding, checksum validation). |
| **`google_sync.py`** | Google Drive auto-filing, photo tagging, and Google Sheets live catalog integration. |
| **`resolve_review_books.py`** | CLI tool to re-evaluate `books_needs_review.csv` and promote matches to `books_verified.csv`. |
| **`sync_to_sheets.py`** | Standalone utility to push all local CSV records to the Google Sheets cloud catalog. |
| **`generate_labels.py`** | Generates 203 DPI 1-bit monochrome PDF labels for thermal printing (EAN-13 & Code 128). |
| **`books_verified.csv`** | Verified books database with standard ISBNs and lookup match sources. |
| **`books_needs_review.csv`** | Pre-ISBN / unindexed items with sequential `CHESS-000xx` asset IDs. |
| **`printed_labels.json`** | Tracker preventing duplicate printing of already-printed barcodes. |
| **`processed_drive_ids.json`** | Tracker preventing re-downloading of already-processed Drive photos. |
| **`GEM`** | Shell environment file storing API keys and printer command reference. Lives at `~/.config/chess-label-pipeline/GEM`, not in this repo. |
| **`GEM.template`** | Checked-in placeholder template — copy to `~/.config/chess-label-pipeline/GEM` and fill in real values to set up a new environment. |

**Not in this repo (stored under `~/.config/chess-label-pipeline/` instead):** `credentials.json` (Google OAuth client secret), `token.json` (OAuth token), `GEM` (API keys). Keeping these out of the project directory means they're never at risk of being committed if this repo is put under version control.

# --- AAA NOTES ---
# Fix broken URLs in Gemini-generated script
# sed -i 's/\[https:\/\/[^]]*\](\(https:\/\/[^)]*\))/\1/g' drive_book_pipeline.py
# Render graphical (mermaid) flow chart
# npx -y @mermaid-js/mermaid-cli -i WORKFLOW.md -o workflow.png
