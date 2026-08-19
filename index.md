---
title: Chess Library Ingestion & Label Pipeline
---

# Chess Library Ingestion & Label Pipeline

Wiki home for the `chess-label-pipeline` project — an automated pipeline that turns
photos of chess book covers into a live, searchable Google Sheets catalog and
ready-to-print thermal barcode labels.

Source repository: [git.sr.ht/~aacero/chess-label-pipeline](https://git.sr.ht/~aacero/chess-label-pipeline)

## Pages

- **[README](README.md)** — Full workflow guide: architecture, step-by-step
  operating instructions, and the file reference table. Start here.
- **[WORKFLOW](WORKFLOW.md)** — Same content as the README (kept as a
  symlink for anyone who lands on the older name).
- **[ROADMAP](ROADMAP.md)** — Ideas for future additions: live Google Sheets
  sync, Drive auto-filing, and a fully automated background pipeline.

## At a glance

1. Photograph book covers and upload them to a Google Drive folder.
2. Run `drive_book_pipeline.py` — Gemini Vision OCR extracts title/author/publisher,
   then a tiered lookup (Google Books → Open Library → Gemini Search Grounding)
   resolves an ISBN.
3. Verified matches land in `books_verified.csv`; unresolved items go to
   `books_needs_review.csv` with a `CHESS-000xx` placeholder ID.
4. `generate_labels.py` renders print-ready 2.25"×1.25" thermal labels
   (EAN-13 / Code 128) for the iDPRT SP420 printer.

Credentials (`credentials.json`, `token.json`, `GEM`) are kept outside the repo
at `~/.config/chess-label-pipeline/` — see the README's setup section and the
checked-in `GEM.template` for a fresh-environment starting point.

Licensed under the [MIT License](https://git.sr.ht/~aacero/chess-label-pipeline/tree/main/item/LICENSE).
