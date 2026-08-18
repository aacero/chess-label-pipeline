import os
import io
import re
import json
import csv
import time
import random
from pydantic import BaseModel, Field
from googleapiclient.http import MediaIoBaseDownload
from google import genai
from google.genai import types

from isbn_lookup import resolve_book_metadata, normalize_isbn
from google_sync import (
    get_google_credentials,
    get_drive_service,
    get_sheets_service,
    get_or_create_processed_folder,
    move_file_to_processed,
    get_or_create_catalog_sheet,
    append_or_update_sheet_records
)

# --- CONFIGURATION ---
# Drive folder can be overridden via CHESS_DRIVE_FOLDER_ID (set in
# ~/.config/chess-label-pipeline/GEM); falls back to the original default
# below if unset.
DRIVE_FOLDER_ID = os.environ.get("CHESS_DRIVE_FOLDER_ID", "1NNcfp7gtlDkYtnyF_r28_3BPKSgtdeAx")
CSV_VERIFIED_FILE = "books_verified.csv"
CSV_REVIEW_FILE = "books_needs_review.csv"
TRACKER_FILE = "processed_drive_ids.json"


GEM_FILE = os.environ.get("CHESS_GEM_FILE", os.path.expanduser("~/.config/chess-label-pipeline/GEM"))


def auto_load_environment():
    """Auto-loads GEMINI_API_KEY, GOOGLE_BOOKS_API_KEY, and CHESS_DRIVE_FOLDER_ID
    from the GEM file if present.

    GEM lives at ~/.config/chess-label-pipeline/GEM (outside the repo tree) by
    default; override the location with CHESS_GEM_FILE.
    """
    if os.path.exists(GEM_FILE):
        with open(GEM_FILE, "r") as f:
            for line in f:
                if line.startswith("export GEMINI_API_KEY="):
                    val = line.split("=")[1].strip().strip('"')
                    if not os.environ.get("GEMINI_API_KEY"):
                        os.environ["GEMINI_API_KEY"] = val
                elif line.startswith("export GOOGLE_BOOKS_API_KEY="):
                    val = line.split("=")[1].strip().strip('"')
                    if not os.environ.get("GOOGLE_BOOKS_API_KEY"):
                        os.environ["GOOGLE_BOOKS_API_KEY"] = val
                elif line.startswith("export CHESS_DRIVE_FOLDER_ID="):
                    val = line.split("=")[1].strip().strip('"')
                    if not os.environ.get("CHESS_DRIVE_FOLDER_ID"):
                        os.environ["CHESS_DRIVE_FOLDER_ID"] = val


# --- 1. SCHEMA DEFINITION ---
class BookCover(BaseModel):
    title: str = Field(description="Full title and subtitle of the book")
    author: str = Field(description="Primary author or authors")
    publisher: str | None = Field(default="", description="Publisher or imprint if visible on the cover")


# --- 2. DRIVE FILE FETCHING ---
def load_processed_ids() -> set:
    if os.path.exists(TRACKER_FILE):
        with open(TRACKER_FILE, "r") as f:
            return set(json.load(f))
    return set()


def save_processed_ids(processed_ids: set):
    with open(TRACKER_FILE, "w") as f:
        json.dump(list(processed_ids), f, indent=2)


def fetch_unprocessed_images(service, folder_id: str, processed_ids: set) -> list[dict]:
    query = (
        f"'{folder_id}' in parents and trashed = false and "
        f"(mimeType contains 'image/' or name contains '.jpg' or name contains '.jpeg' or name contains '.png')"
    )
    results = service.files().list(
        q=query,
        fields="files(id, name, mimeType)",
        pageSize=100
    ).execute()
    
    files = results.get("files", [])
    unprocessed = [f for f in files if f["id"] not in processed_ids]
    return unprocessed


def download_file_bytes(service, file_id: str) -> bytes:
    request = service.files().get_media(fileId=file_id)
    fh = io.BytesIO()
    downloader = MediaIoBaseDownload(fh, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    return fh.getvalue()


# --- 3. METADATA EXTRACTION (SCHEMA-ENFORCED OCR WITH EXPONENTIAL RETRY) ---
def extract_metadata_from_bytes(image_bytes: bytes, mime_type: str, max_retries: int = 4) -> list[dict]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise ValueError("GEMINI_API_KEY environment variable is missing or empty.")
        
    client = genai.Client(api_key=api_key)
    
    prompt = """
    Identify all distinct chess book covers shown in this photo.
    For each book:
    - Extract the full title and subtitle.
    - Extract the author(s).
    - Extract the publisher name or imprint if visible (e.g. Dover, Batsford, McKay, RHM Press, Collier, Pergamon).
    DO NOT guess, predict, or lookup ISBNs.
    """
    
    for attempt in range(max_retries):
        try:
            response = client.models.generate_content(
                model="gemini-3.5-flash",
                contents=[
                    types.Part.from_bytes(data=image_bytes, mime_type=mime_type or "image/jpeg"),
                    prompt
                ],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=list[BookCover]
                )
            )
            
            raw_text = response.text.strip()
            if raw_text.startswith("```json"):
                raw_text = raw_text[7:]
            if raw_text.startswith("```"):
                raw_text = raw_text[3:]
            if raw_text.endswith("```"):
                raw_text = raw_text[:-3]
                
            data = json.loads(raw_text.strip())
            return data if isinstance(data, list) else []
        except Exception as e:
            wait = 2.0 * (2 ** attempt) + random.uniform(0.5, 1.5)
            print(f"  [!] Vision OCR error ({type(e).__name__}: {e}). Retrying in {wait:.1f}s (attempt {attempt+1}/{max_retries})...")
            time.sleep(wait)

    return []


# --- 4. BOOK RECORD RESOLUTION VIA MULTI-PROVIDER ENGINE ---
def resolve_book_record(title: str, author: str, publisher: str, asset_counter: int) -> tuple[dict, int]:
    """
    Resolves book metadata against Google Books, Open Library, and Gemini Grounded Search.
    Falls back to a sequential Code 128 Asset ID for pre-ISBN / unindexed items.
    """
    match = resolve_book_metadata(title, author, publisher=publisher, enable_gemini=True)

    if match:
        score_pct = int(match["score"] * 100)
        return {
            "title": title,
            "author": author,
            "isbn": match["isbn"],
            "verified": "Y",
            "notes": f"Matched '{match['matched_title']}' by {match['matched_author']} ({score_pct}% via {match['source']})"
        }, asset_counter
    else:
        asset_id = f"CHESS-{asset_counter:05d}"
        return {
            "title": title,
            "author": author,
            "isbn": asset_id,
            "verified": "N",
            "notes": "Pre-ISBN / Unindexed (Auto-assigned Code 128 Asset ID)"
        }, asset_counter + 1


def get_next_asset_counter(review_file: str) -> int:
    """Reads existing review CSV to maintain sequential CHESS-000xx IDs."""
    if not os.path.exists(review_file):
        return 1
    max_id = 0
    with open(review_file, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            isbn = (row.get("isbn") or "").strip()
            if isbn.startswith("CHESS-"):
                try:
                    num = int(isbn.replace("CHESS-", ""))
                    if num > max_id:
                        max_id = num
                except ValueError:
                    pass
    return max_id + 1


def append_to_csv(records: list[dict], output_file: str):
    file_exists = os.path.exists(output_file)
    with open(output_file, "a", newline="", encoding="utf-8") as f:
        fieldnames = ["title", "author", "isbn", "verified", "notes"]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerows(records)


# --- MAIN PIPELINE EXECUTION ---
def run_pipeline():
    global DRIVE_FOLDER_ID
    auto_load_environment()
    # Re-read after auto_load_environment() in case CHESS_DRIVE_FOLDER_ID was
    # only set via the GEM file (module-level default was evaluated at import,
    # before GEM was loaded).
    DRIVE_FOLDER_ID = os.environ.get("CHESS_DRIVE_FOLDER_ID", DRIVE_FOLDER_ID)

    if DRIVE_FOLDER_ID == "YOUR_GOOGLE_DRIVE_FOLDER_ID_HERE":
        print("[ERROR] Please replace DRIVE_FOLDER_ID with your actual Google Drive folder ID.")
        return

    gb_key = os.environ.get("GOOGLE_BOOKS_API_KEY", "").strip()
    if gb_key:
        print(f"1. Authenticated Google Books API key detected: {gb_key[:6]}...{gb_key[-4:]}")
    else:
        print("1. [WARNING] No GOOGLE_BOOKS_API_KEY set. Requests may be rate-limited.")

    print("2. Connecting to Google Services (Drive & Sheets)...")
    creds = get_google_credentials()
    drive_service = get_drive_service(creds)
    sheets_service = get_sheets_service(creds)

    # Initialize / Locate Processed folder and Google Sheets catalog
    processed_folder_id = get_or_create_processed_folder(drive_service, DRIVE_FOLDER_ID)
    catalog_sheet_id = get_or_create_catalog_sheet(drive_service, sheets_service, DRIVE_FOLDER_ID)
    
    processed_ids = load_processed_ids()
    new_files = fetch_unprocessed_images(drive_service, DRIVE_FOLDER_ID, processed_ids)
    
    if not new_files:
        print("No new photos found in your Google Drive folder.")
        return

    print(f"Found {len(new_files)} new photo(s) to process.\n")
    verified_records = []
    review_records = []
    all_new_records = []
    asset_counter = get_next_asset_counter(CSV_REVIEW_FILE)

    for idx, file_meta in enumerate(new_files, start=1):
        file_id = file_meta["id"]
        file_name = file_meta["name"]
        mime_type = file_meta.get("mimeType", "image/jpeg")
        
        print(f"[{idx}/{len(new_files)}] Downloading: {file_name}...")
        img_bytes = download_file_bytes(drive_service, file_id)
        
        print("       Extracting book covers via Vision model (OCR only)...")
        books = extract_metadata_from_bytes(img_bytes, mime_type)
        print(f"       Found {len(books)} book(s) in this photo.")
        
        photo_book_titles = []
        for b in books:
            t = (b.get("title") or "").strip()
            a = (b.get("author") or "").strip()
            p = (b.get("publisher") or "").strip()
            
            print(f"         - Looking up: '{t}' by {a}...")
            record, asset_counter = resolve_book_record(t, a, p, asset_counter)
            
            if record["verified"] == "Y":
                print(f"           --> Verified ISBN: {record['isbn']} [{record['notes']}]")
                verified_records.append(record)
            else:
                print(f"           --> [!] Needs Review -> Assigned: {record['isbn']}")
                review_records.append(record)

            all_new_records.append(record)
            photo_book_titles.append(f"'{t}' ({record['isbn']})")

        # Auto-file image into /Processed folder and update description
        desc_text = "Contains: " + "; ".join(photo_book_titles) if photo_book_titles else "Processed cover photo."
        move_file_to_processed(drive_service, file_id, DRIVE_FOLDER_ID, processed_folder_id, desc_text)
        print(f"       -> Moved '{file_name}' to '/Processed' in Drive.")

        processed_ids.add(file_id)
        time.sleep(1.0)  # Pacing between Drive image processing

    # Save to local CSVs
    if verified_records:
        append_to_csv(verified_records, CSV_VERIFIED_FILE)
        print(f"\n[+] Appended {len(verified_records)} verified book(s) to '{CSV_VERIFIED_FILE}'.")
    if review_records:
        append_to_csv(review_records, CSV_REVIEW_FILE)
        print(f"[!] Appended {len(review_records)} unindexed/pre-ISBN book(s) to '{CSV_REVIEW_FILE}'.")

    # Sync new records to live Google Sheets Catalog
    if all_new_records:
        print(f"[Sheets] Syncing {len(all_new_records)} book(s) to Google Sheets catalog...")
        append_or_update_sheet_records(sheets_service, catalog_sheet_id, all_new_records)
        print(f"[Sheets] Live Catalog URL: https://docs.google.com/spreadsheets/d/{catalog_sheet_id}")

    save_processed_ids(processed_ids)
    print("\nPipeline execution complete.")


if __name__ == "__main__":
    run_pipeline()
