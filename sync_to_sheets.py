#!/usr/bin/env python3
import os
import argparse
from google_sync import (
    get_google_credentials,
    get_drive_service,
    get_sheets_service,
    sync_all_csvs_to_sheet
)

DRIVE_FOLDER_ID = os.environ.get("CHESS_DRIVE_FOLDER_ID", "1NNcfp7gtlDkYtnyF_r28_3BPKSgtdeAx")


def load_gem_environment():
    """Loads GEMINI_API_KEY, GOOGLE_BOOKS_API_KEY, and CHESS_DRIVE_FOLDER_ID from
    the GEM file (default: ~/.config/chess-label-pipeline/GEM; override with
    CHESS_GEM_FILE). Returns the resolved Drive folder ID (env var wins over
    GEM file wins over the hardcoded fallback)."""
    gem_file = os.environ.get("CHESS_GEM_FILE", os.path.expanduser("~/.config/chess-label-pipeline/GEM"))
    if os.path.exists(gem_file):
        with open(gem_file, "r") as f:
            for line in f:
                if line.startswith("export GEMINI_API_KEY="):
                    os.environ["GEMINI_API_KEY"] = line.split("=")[1].strip().strip('"')
                elif line.startswith("export GOOGLE_BOOKS_API_KEY="):
                    os.environ["GOOGLE_BOOKS_API_KEY"] = line.split("=")[1].strip().strip('"')
                elif line.startswith("export CHESS_DRIVE_FOLDER_ID="):
                    if not os.environ.get("CHESS_DRIVE_FOLDER_ID"):
                        os.environ["CHESS_DRIVE_FOLDER_ID"] = line.split("=")[1].strip().strip('"')
    return os.environ.get("CHESS_DRIVE_FOLDER_ID", DRIVE_FOLDER_ID)


def main():
    # Load GEM before building argparse defaults so --folder-id's default
    # reflects CHESS_DRIVE_FOLDER_ID even when it's only set in the GEM file.
    folder_id_default = load_gem_environment()

    parser = argparse.ArgumentParser(
        description="Syncs books_verified.csv and books_needs_review.csv to Google Sheets catalog."
    )
    parser.add_argument(
        "--folder-id",
        default=folder_id_default,
        help=f"Google Drive folder ID (default: {folder_id_default})"
    )
    parser.add_argument(
        "--verified-csv",
        default="books_verified.csv",
        help="Path to verified CSV file"
    )
    parser.add_argument(
        "--review-csv",
        default="books_needs_review.csv",
        help="Path to review CSV file"
    )
    args = parser.parse_args()

    print("=" * 65)
    print(" Google Sheets Catalog Sync")
    print(f" Target Drive Folder ID: {args.folder_id}")
    print("=" * 65)

    creds = get_google_credentials()
    drive_svc = get_drive_service(creds)
    sheets_svc = get_sheets_service(creds)

    sheet_id = sync_all_csvs_to_sheet(
        drive_svc,
        sheets_svc,
        args.folder_id,
        verified_csv=args.verified_csv,
        review_csv=args.review_csv
    )

    print("\n[SUCCESS] Sync completed successfully!")
    print(f"Spreadsheet Link: https://docs.google.com/spreadsheets/d/{sheet_id}\n")


if __name__ == "__main__":
    main()
