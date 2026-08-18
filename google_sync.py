import os
import csv
import datetime
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/spreadsheets"
]

CATALOG_SHEET_NAME = "Chess Club Library Catalog"
PROCESSED_FOLDER_NAME = "Processed"

# Credentials live outside the repo tree. Override with CHESS_CREDS_FILE /
# CHESS_TOKEN_FILE env vars if you want a different location.
CONFIG_DIR = os.path.expanduser("~/.config/chess-label-pipeline")
DEFAULT_CREDS_FILE = os.environ.get("CHESS_CREDS_FILE", os.path.join(CONFIG_DIR, "credentials.json"))
DEFAULT_TOKEN_FILE = os.environ.get("CHESS_TOKEN_FILE", os.path.join(CONFIG_DIR, "token.json"))


# --- 1. AUTHENTICATION ---
def get_google_credentials(token_file: str = DEFAULT_TOKEN_FILE, creds_file: str = DEFAULT_CREDS_FILE) -> Credentials:
    """
    Loads or refreshes Google OAuth credentials with full Drive & Sheets scopes.
    Triggers local browser authorization if scopes have changed or token is missing/expired.
    """
    creds = None
    if os.path.exists(token_file):
        creds = Credentials.from_authorized_user_file(token_file, SCOPES)

    # Check if creds are valid and cover all required scopes
    scopes_match = bool(creds and creds.scopes and set(SCOPES).issubset(set(creds.scopes)))

    if creds and creds.valid and scopes_match:
        return creds

    if creds and creds.expired and creds.refresh_token and scopes_match:
        try:
            creds.refresh(Request())
            with open(token_file, "w") as token:
                token.write(creds.to_json())
            return creds
        except Exception:
            creds = None

    if not os.path.exists(creds_file):
        raise FileNotFoundError(
            f"Missing '{creds_file}'. Please download your OAuth client credentials from Google Cloud Console."
        )

    flow = InstalledAppFlow.from_client_secrets_file(creds_file, SCOPES)
    print("\n[OAuth] New permissions required for Google Drive & Google Sheets.")
    print("Opening browser for one-time Google authentication...\n")
    creds = flow.run_local_server(port=0)

    with open(token_file, "w") as token:
        token.write(creds.to_json())

    return creds


def get_drive_service(creds=None):
    if creds is None:
        creds = get_google_credentials()
    return build("drive", "v3", credentials=creds)


def get_sheets_service(creds=None):
    if creds is None:
        creds = get_google_credentials()
    return build("sheets", "v4", credentials=creds)


# --- 2. GOOGLE DRIVE AUTO-FILING & DESCRIPTION TAGGING ---
def get_or_create_processed_folder(drive_service, parent_folder_id: str) -> str:
    """
    Finds or creates a 'Processed' subfolder inside the main upload folder.
    Returns the processed folder ID.
    """
    query = (
        f"'{parent_folder_id}' in parents and "
        f"name = '{PROCESSED_FOLDER_NAME}' and "
        f"mimeType = 'application/vnd.google-apps.folder' and "
        f"trashed = false"
    )
    results = drive_service.files().list(q=query, fields="files(id, name)").execute()
    files = results.get("files", [])
    if files:
        return files[0]["id"]

    # Create the folder if it does not exist
    folder_metadata = {
        "name": PROCESSED_FOLDER_NAME,
        "mimeType": "application/vnd.google-apps.folder",
        "parents": [parent_folder_id]
    }
    folder = drive_service.files().create(body=folder_metadata, fields="id").execute()
    print(f"[Drive] Created subfolder '{PROCESSED_FOLDER_NAME}' (ID: {folder.get('id')})")
    return folder.get("id")


def move_file_to_processed(drive_service, file_id: str, current_parent_id: str,
                           processed_folder_id: str, description_text: str = None):
    """
    Moves an image from the root upload folder to the Processed subfolder
    and attaches a searchable metadata description.
    """
    try:
        body = {}
        if description_text:
            body["description"] = description_text

        drive_service.files().update(
            fileId=file_id,
            addParents=processed_folder_id,
            removeParents=current_parent_id,
            body=body,
            fields="id, parents, description"
        ).execute()
    except Exception as e:
        print(f"  [!] Failed to move file {file_id} to Processed folder: {e}")


# --- 3. GOOGLE SHEETS LIVE CATALOG MANAGEMENT ---
SHEET_HEADERS = [
    "Title",
    "Author",
    "ISBN / Asset ID",
    "Status",
    "Match Details / Notes",
    "Shelf Location",
    "Borrower / Checked Out By",
    "Date Added"
]


def get_or_create_catalog_sheet(drive_service, sheets_service, parent_folder_id: str) -> str:
    """
    Finds or creates the 'Chess Club Library Catalog' spreadsheet in the Drive folder.
    Returns the spreadsheet ID.
    """
    query = (
        f"'{parent_folder_id}' in parents and "
        f"name = '{CATALOG_SHEET_NAME}' and "
        f"mimeType = 'application/vnd.google-apps.spreadsheet' and "
        f"trashed = false"
    )
    results = drive_service.files().list(q=query, fields="files(id, name)").execute()
    files = results.get("files", [])
    if files:
        return files[0]["id"]

    # Create new Spreadsheet directly inside the Drive folder
    file_metadata = {
        "name": CATALOG_SHEET_NAME,
        "mimeType": "application/vnd.google-apps.spreadsheet",
        "parents": [parent_folder_id]
    }
    sheet_file = drive_service.files().create(body=file_metadata, fields="id").execute()
    spreadsheet_id = sheet_file.get("id")

    try:
        sheets_service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range="A1:H1",
            valueInputOption="RAW",
            body={"values": header_values}
        ).execute()
    except Exception as e:
        if "SERVICE_DISABLED" in str(e) or "has not been used in project" in str(e):
            print("\n" + "!" * 70)
            print("[ACTION REQUIRED] Google Sheets API is not yet enabled in your Google Cloud project.")
            print("Please enable it with one click here:")
            print("https://console.developers.google.com/apis/api/sheets.googleapis.com/overview?project=705959878174")
            print("!" * 70 + "\n")
        raise e

    # Apply formatting (freeze row 1, bold header, blue accent)
    requests_body = [
        {
            "updateSheetProperties": {
                "properties": {
                    "sheetId": 0,
                    "gridProperties": {"frozenRowCount": 1}
                },
                "fields": "gridProperties.frozenRowCount"
            }
        },
        {
            "repeatCell": {
                "range": {"sheetId": 0, "startRowIndex": 0, "endRowIndex": 1},
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColor": {"red": 0.15, "green": 0.35, "blue": 0.6},
                        "textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}}
                    }
                },
                "fields": "userEnteredFormat(backgroundColor,textFormat)"
            }
        },
        {
            "autoResizeDimensions": {
                "dimensions": {
                    "sheetId": 0,
                    "dimension": "COLUMNS",
                    "startIndex": 0,
                    "endIndex": 8
                }
            }
        }
    ]

    try:
        sheets_service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"requests": requests_body}
        ).execute()
    except Exception:
        pass

    print(f"[Sheets] Created new catalog spreadsheet '{CATALOG_SHEET_NAME}' (ID: {spreadsheet_id})")
    return spreadsheet_id


def get_existing_sheet_isbns(sheets_service, spreadsheet_id: str) -> dict[str, int]:
    """
    Returns a dict mapping ISBN/Asset ID -> row_number (1-indexed) in the sheet.
    """
    res = sheets_service.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id,
        range="C:C"
    ).execute()
    values = res.get("values", [])
    isbn_map = {}
    for idx, row in enumerate(values, start=1):
        if row and row[0].strip():
            isbn_map[row[0].strip()] = idx
    return isbn_map


def append_or_update_sheet_records(sheets_service, spreadsheet_id: str, records: list[dict]):
    """
    Inserts new records or updates existing rows if already present (matched by ISBN).
    """
    if not records:
        return

    today_str = datetime.date.today().strftime("%Y-%m-%d")
    existing_map = get_existing_sheet_isbns(sheets_service, spreadsheet_id)

    rows_to_append = []
    for r in records:
        isbn = (r.get("isbn") or "").strip()
        title = (r.get("title") or "").strip()
        author = (r.get("author") or "").strip()
        verified = (r.get("verified") or "N").strip()
        status_str = "Verified" if verified == "Y" else "Needs Review"
        notes = (r.get("notes") or "").strip()

        row_data = [
            title,
            author,
            isbn,
            status_str,
            notes,
            r.get("shelf_location", ""),
            r.get("borrower", ""),
            r.get("date_added", today_str)
        ]

        if isbn in existing_map:
            row_idx = existing_map[isbn]
            # Update the existing row
            try:
                sheets_service.spreadsheets().values().update(
                    spreadsheetId=spreadsheet_id,
                    range=f"A{row_idx}:H{row_idx}",
                    valueInputOption="USER_ENTERED",
                    body={"values": [row_data]}
                ).execute()
            except Exception as e:
                print(f"  [!] Sheets update error on row {row_idx}: {e}")
        else:
            rows_to_append.append(row_data)

    if rows_to_append:
        try:
            sheets_service.spreadsheets().values().append(
                spreadsheetId=spreadsheet_id,
                range="A:H",
                valueInputOption="USER_ENTERED",
                insertDataOption="INSERT_ROWS",
                body={"values": rows_to_append}
            ).execute()
            print(f"[Sheets] Appended {len(rows_to_append)} record(s) to '{CATALOG_SHEET_NAME}'.")
        except Exception as e:
            print(f"  [!] Sheets append error: {e}")


def sync_all_csvs_to_sheet(drive_service, sheets_service, parent_folder_id: str,
                           verified_csv: str = "books_verified.csv",
                           review_csv: str = "books_needs_review.csv"):
    """
    Full sync of both verified and review CSVs into the Google Sheet.
    """
    spreadsheet_id = get_or_create_catalog_sheet(drive_service, sheets_service, parent_folder_id)

    all_records = []
    if os.path.exists(verified_csv):
        with open(verified_csv, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if any(r.values()):
                    r["verified"] = "Y"
                    all_records.append(r)

    if os.path.exists(review_csv):
        with open(review_csv, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if any(r.values()):
                    r["verified"] = "N"
                    all_records.append(r)

    print(f"\n[Sheets Sync] Syncing {len(all_records)} total books to Google Sheets catalog...")
    append_or_update_sheet_records(sheets_service, spreadsheet_id, all_records)
    print(f"[Sheets Sync] Live Sheet URL: https://docs.google.com/spreadsheets/d/{spreadsheet_id}")
    return spreadsheet_id
