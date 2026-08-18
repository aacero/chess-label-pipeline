#!/usr/bin/env python3
import os
import sys
import csv
import argparse
from isbn_lookup import resolve_book_metadata, normalize_isbn
from google_sync import (
    get_google_credentials,
    get_drive_service,
    get_sheets_service,
    get_or_create_catalog_sheet,
    append_or_update_sheet_records
)

DRIVE_FOLDER_ID = os.environ.get("CHESS_DRIVE_FOLDER_ID", "1NNcfp7gtlDkYtnyF_r28_3BPKSgtdeAx")
CSV_REVIEW_FILE = "books_needs_review.csv"
CSV_VERIFIED_FILE = "books_verified.csv"


def load_csv_records(filepath: str) -> list[dict]:
    if not os.path.exists(filepath):
        return []
    with open(filepath, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return [row for row in reader if any(row.values())]


def save_csv_records(filepath: str, records: list[dict]):
    fieldnames = ["title", "author", "isbn", "verified", "notes"]
    with open(filepath, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)


def resolve_review_file(review_file: str = CSV_REVIEW_FILE,
                        verified_file: str = CSV_VERIFIED_FILE,
                        dry_run: bool = False,
                        enable_gemini: bool = True,
                        sync_sheets: bool = True):
    print("=" * 70)
    print(f" Chess Library Pipeline: Supplementary ISBN Resolver")
    print(f" Target Review File:   {review_file}")
    print(f" Verified Books File:  {verified_file}")
    print(f" Dry Run Mode:         {'ENABLED (no files will be written)' if dry_run else 'DISABLED'}")
    print(f" Gemini Search Agent:  {'ENABLED' if enable_gemini else 'DISABLED'}")
    print("=" * 70)

    review_records = load_csv_records(review_file)
    if not review_records:
        print(f"\n[INFO] No records found in '{review_file}'. Nothing to resolve.")
        return

    verified_records = load_csv_records(verified_file)
    existing_verified_isbns = {r.get("isbn", "").strip() for r in verified_records}

    print(f"\nLoaded {len(review_records)} review record(s) and {len(verified_records)} existing verified record(s).\n")

    promoted = []
    remaining_review = []

    for idx, row in enumerate(review_records, start=1):
        title = (row.get("title") or "").strip()
        author = (row.get("author") or "").strip()
        current_id = (row.get("isbn") or "").strip()

        print(f"[{idx:02d}/{len(review_records):02d}] Resolving: \"{title}\" by \"{author}\"")

        # Check if already a valid ISBN that was previously miscategorized
        existing_norm = normalize_isbn(current_id)
        if existing_norm:
            print(f"       -> Valid ISBN already present ({existing_norm}). Promoting to verified.")
            row["isbn"] = existing_norm
            row["verified"] = "Y"
            row["notes"] = f"Promoted existing verified ISBN ({row.get('notes', '')})"
            promoted.append(row)
            continue

        # Run multi-tier supplementary lookup
        match = resolve_book_metadata(title, author, enable_gemini=enable_gemini)

        if match:
            isbn = match["isbn"]
            source = match["source"]
            score = int(match["score"] * 100)
            print(f"       ==> SUCCESS: ISBN {isbn} ({source}) | \"{match['matched_title']}\" by {match['matched_author']} [{score}%]")

            promoted_record = {
                "title": title,
                "author": author,
                "isbn": isbn,
                "verified": "Y",
                "notes": f"Resolved via {source}: '{match['matched_title']}' by {match['matched_author']} ({score}%)"
            }
            promoted.append(promoted_record)
        else:
            print(f"       ==> NO ISBN FOUND (Pre-ISBN / Unindexed). Retaining Asset ID: {current_id}")
            remaining_review.append(row)

    print("\n" + "=" * 70)
    print(" RESOLUTION SUMMARY")
    print("=" * 70)
    print(f"Total Reviewed:          {len(review_records)}")
    print(f"Successfully Resolved:   {len(promoted)} (Promoted to Verified)")
    print(f"Remaining in Review:     {len(remaining_review)} (Confirmed Pre-ISBN / Asset ID)")

    if promoted:
        print("\n--- Promoted Books ---")
        for p in promoted:
            print(f" [+] {p['isbn']} | \"{p['title']}\" by {p['author']} -> {p['notes']}")

    if remaining_review:
        print("\n--- Remaining Unindexed Books ---")
        for r in remaining_review:
            print(f" [!] {r['isbn']} | \"{r['title']}\" by {r['author']}")

    if not dry_run:
        # Append promoted records to verified list (avoiding exact duplicates)
        new_verified_count = 0
        for p in promoted:
            if p["isbn"] not in existing_verified_isbns:
                verified_records.append(p)
                existing_verified_isbns.add(p["isbn"])
                new_verified_count += 1
            else:
                for v in verified_records:
                    if v.get("isbn") == p["isbn"]:
                        v["notes"] = p["notes"]
                        break

        save_csv_records(verified_file, verified_records)
        save_csv_records(review_file, remaining_review)

        print(f"\n[+] Updated '{verified_file}' with {new_verified_count} newly promoted book(s).")
        print(f"[+] Updated '{review_file}' with {len(remaining_review)} remaining book(s).")

        # Sync promoted records to live Google Sheets Catalog
        if sync_sheets and promoted:
            try:
                creds = get_google_credentials()
                drive_svc = get_drive_service(creds)
                sheets_svc = get_sheets_service(creds)
                sheet_id = get_or_create_catalog_sheet(drive_svc, sheets_svc, DRIVE_FOLDER_ID)
                append_or_update_sheet_records(sheets_svc, sheet_id, promoted)
                print(f"[Sheets] Synced {len(promoted)} promoted book(s) to Google Sheets catalog.")
                print(f"[Sheets] Live Catalog URL: https://docs.google.com/spreadsheets/d/{sheet_id}")
            except Exception as e:
                print(f"[!] Could not sync to Google Sheets: {e}")
    else:
        print("\n[DRY RUN] No files were modified.")


def main():
    global DRIVE_FOLDER_ID
    parser = argparse.ArgumentParser(
        description="Automates supplementary ISBN lookups for books in books_needs_review.csv."
    )
    parser.add_argument(
        "--review-file",
        default=CSV_REVIEW_FILE,
        help=f"Path to review CSV file (default: {CSV_REVIEW_FILE})"
    )
    parser.add_argument(
        "--verified-file",
        default=CSV_VERIFIED_FILE,
        help=f"Path to verified CSV file (default: {CSV_VERIFIED_FILE})"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate resolution without modifying CSV files"
    )
    parser.add_argument(
        "--no-gemini",
        action="store_true",
        help="Disable Gemini Search Grounding agent fallback"
    )
    parser.add_argument(
        "--no-sheets",
        action="store_true",
        help="Disable automatic Google Sheets synchronization"
    )

    args = parser.parse_args()

    # Load environment keys from GEM file (default: ~/.config/chess-label-pipeline/GEM)
    gem_file = os.environ.get("CHESS_GEM_FILE", os.path.expanduser("~/.config/chess-label-pipeline/GEM"))
    if os.path.exists(gem_file):
        with open(gem_file, "r") as f:
            for line in f:
                if line.startswith("export GEMINI_API_KEY="):
                    os.environ["GEMINI_API_KEY"] = line.split("=")[1].strip().strip('"')
                elif line.startswith("export GOOGLE_BOOKS_API_KEY="):
                    os.environ["GOOGLE_BOOKS_API_KEY"] = line.split("=")[1].strip().strip('"')
                elif line.startswith("export CHESS_DRIVE_FOLDER_ID="):
                    os.environ["CHESS_DRIVE_FOLDER_ID"] = line.split("=")[1].strip().strip('"')

    DRIVE_FOLDER_ID = os.environ.get("CHESS_DRIVE_FOLDER_ID", DRIVE_FOLDER_ID)

    resolve_review_file(
        review_file=args.review_file,
        verified_file=args.verified_file,
        dry_run=args.dry_run,
        enable_gemini=not args.no_gemini,
        sync_sheets=not args.no_sheets
    )


if __name__ == "__main__":
    main()
