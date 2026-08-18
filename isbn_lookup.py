import os
import re
import json
import time
import random
import difflib
import requests
from google import genai
from google.genai import types

# Default User-Agent for web requests
USER_AGENT = "ChessLibraryPipeline/2.0 (contact@chessclub.local; +https://github.com/chess-club)"

# Shared persistent session with connection pooling
_session = None

def get_http_session() -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update({"User-Agent": USER_AGENT})
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=10,
            pool_maxsize=20,
            max_retries=1
        )
        _session.mount("https://", adapter)
        _session.mount("http://", adapter)
    return _session


# --- 1. ISBN VALIDATION & NORMALIZATION ---
def is_valid_isbn10(isbn: str) -> bool:
    """Validates 10-digit ISBN using modulo-11 checksum."""
    digits = isbn.replace("-", "").replace(" ", "").upper()
    if len(digits) != 10:
        return False
    try:
        total = sum(int(digits[i]) * (10 - i) for i in range(9))
        check = 10 if digits[9] == "X" else int(digits[9])
        total += check
        return total % 11 == 0
    except ValueError:
        return False


def is_valid_isbn13(isbn: str) -> bool:
    """Validates 13-digit ISBN using standard EAN-13 modulo-10 checksum."""
    digits = isbn.replace("-", "").replace(" ", "")
    if len(digits) != 13 or not digits.isdigit():
        return False
    if not digits.startswith(("978", "979")):
        return False
    try:
        total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(digits))
        return total % 10 == 0
    except ValueError:
        return False


def isbn10_to_isbn13(isbn10: str) -> str | None:
    """Converts a valid ISBN-10 to standard 13-digit EAN-13."""
    digits = isbn10.replace("-", "").replace(" ", "").upper()
    if not is_valid_isbn10(digits):
        return None
    core = "978" + digits[:9]
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(core))
    check = (10 - (total % 10)) % 10
    return core + str(check)


def normalize_isbn(code: str) -> str | None:
    """
    Cleans, validates, and normalizes an ISBN string to a 13-digit ISBN.
    Returns standard 13-digit string or None if invalid.
    """
    if not code:
        return None
    clean = code.replace("-", "").replace(" ", "").strip()
    if is_valid_isbn13(clean):
        return clean
    if is_valid_isbn10(clean):
        return isbn10_to_isbn13(clean)
    return None


# --- 2. QUERY CLEANING & VARIATIONS ---
CONTRIBUTOR_PATTERNS = [
    r"\bwith\s+the\s+collaboration\s+of\b.*",
    r"\bwith\s+contributions?\s+(by|from)\b.*",
    r"\bannotated\s+by\b.*",
    r"\bedited\s+by\b.*",
    r"\btranslated\s+by\b.*",
    r"\bforeword\s+by\b.*",
    r"\bintroduction\s+by\b.*",
]

HONORIFIC_PATTERNS = [
    r"\bGrandmaster\b",
    r"\bGM\b",
    r"\bInternational Master\b",
    r"\bIM\b",
    r"\bWoman Grandmaster\b",
    r"\bWGM\b",
    r"\bFIDE Master\b",
    r"\bFM\b",
    r"\bDr\.\b",
    r"\bProf\.\b"
]


def clean_query_variations(title: str, author: str) -> list[tuple[str, str]]:
    """
    Generates intelligent title & author variations to maximize lookup hit rates
    across different cataloging standards.
    """
    clean_t = title.strip()
    for pat in CONTRIBUTOR_PATTERNS:
        clean_t = re.sub(pat, "", clean_t, flags=re.IGNORECASE).strip(" ,-:")
    
    clean_a = author.strip()
    for hon in HONORIFIC_PATTERNS:
        clean_a = re.sub(hon, "", clean_a, flags=re.IGNORECASE).strip(" ,")
    
    # Extract primary author's surname
    primary_author = clean_a.split(",")[0].split("&")[0].strip()
    author_last = primary_author.split()[-1] if primary_author else ""

    variations = [(clean_t, author_last)]
    
    # Split on subtitles: ':', '—', ' - ', '('
    for sep in [":", "—", " - ", "("]:
        if sep in clean_t:
            main_t = clean_t.split(sep)[0].strip()
            sub_t = clean_t.split(sep)[1].strip(" )")
            if main_t and len(main_t) >= 4 and (main_t, author_last) not in variations:
                variations.append((main_t, author_last))
            if sub_t and len(sub_t) >= 5 and (sub_t, author_last) not in variations:
                variations.append((sub_t, author_last))

    # British vs American spelling variation (Defence <-> Defense)
    def switch_spelling(s: str) -> str | None:
        if "defence" in s.lower():
            return re.sub(r"defence", "defense", s, flags=re.IGNORECASE)
        if "defense" in s.lower():
            return re.sub(r"defense", "defence", s, flags=re.IGNORECASE)
        return None

    for t, a in list(variations):
        alt = switch_spelling(t)
        if alt and (alt, a) not in variations:
            variations.append((alt, a))

    return variations


# --- 3. FUZZY SIMILARITY SCORING ---
def compute_similarity(clean_title: str, clean_author: str, cand_title: str, cand_authors: list[str]) -> float:
    """Calculates weighted similarity score between queried and candidate metadata."""
    clean_t = clean_title.lower().strip()
    cand_t = cand_title.lower().strip()
    
    t_ratio = difflib.SequenceMatcher(None, clean_t, cand_t).ratio()
    if clean_t in cand_t or cand_t in clean_t:
        t_score = max(t_ratio, 0.88)
    else:
        t_score = t_ratio

    cand_a = " ".join(cand_authors).lower() if isinstance(cand_authors, list) else str(cand_authors).lower()
    clean_a = clean_author.lower().strip()
    author_surname = clean_a.split()[-1] if clean_a else ""

    if clean_a in cand_a or cand_a in clean_a:
        a_score = 1.0
    elif author_surname and author_surname in cand_a:
        a_score = 0.95
    else:
        a_score = difflib.SequenceMatcher(None, clean_a, cand_a).ratio()

    return (t_score * 0.7) + (a_score * 0.3)


# --- 4. ROBUST HTTP REQUEST WITH EXPONENTIAL BACKOFF ---
def robust_http_get(url: str, params: dict = None, max_retries: int = 4, base_delay: float = 2.0, timeout: tuple = (4.0, 10.0)) -> requests.Response | None:
    """
    Executes an HTTP GET request with exponential backoff and random jitter.
    """
    session = get_http_session()
    for attempt in range(max_retries):
        try:
            res = session.get(url, params=params, timeout=timeout)
            if res.status_code == 200:
                return res
            if res.status_code in (429, 500, 502, 503, 504):
                wait = base_delay * (2 ** attempt) + random.uniform(0.5, 1.5)
                print(f"      [!] HTTP {res.status_code}. Backing off {wait:.1f}s (attempt {attempt+1}/{max_retries})...")
                time.sleep(wait)
                continue
            return res
        except (requests.exceptions.RequestException, requests.exceptions.Timeout, ConnectionError, OSError) as e:
            wait = base_delay * (2 ** attempt) + random.uniform(0.5, 1.5)
            print(f"      [!] Network issue ({type(e).__name__}). Retrying in {wait:.1f}s (attempt {attempt+1}/{max_retries})...")
            time.sleep(wait)
    return None


# --- 5. PROVIDER: GOOGLE BOOKS API ---
def search_google_books(clean_title: str, author_last: str) -> dict | None:
    """Searches Google Books API using multiple query strategies."""
    api_url = "https://www.googleapis.com/books/v1/volumes"
    gb_key = os.environ.get("GOOGLE_BOOKS_API_KEY", "").strip()

    queries = [
        f"{clean_title} {author_last}".strip(),
        f'intitle:"{clean_title}" inauthor:"{author_last}"'.strip()
    ]

    for q in queries:
        params = {"q": q, "maxResults": 10, "printType": "books"}
        if gb_key:
            params["key"] = gb_key

        res = robust_http_get(api_url, params=params, max_retries=4, base_delay=1.5)
        if not res or res.status_code != 200:
            continue

        try:
            data = res.json()
        except Exception:
            continue

        candidates = data.get("items", [])
        best_match = None
        best_score = 0.0

        for item in candidates:
            v_info = item.get("volumeInfo", {})
            cand_title = v_info.get("title", "")
            cand_authors = v_info.get("authors", [])

            raw_isbn = None
            for ident in v_info.get("industryIdentifiers", []):
                val = ident.get("identifier", "")
                norm = normalize_isbn(val)
                if norm:
                    raw_isbn = norm
                    break

            if not raw_isbn:
                continue

            score = compute_similarity(clean_title, author_last, cand_title, cand_authors)
            if score > best_score:
                best_score = score
                best_match = {
                    "isbn": raw_isbn,
                    "matched_title": cand_title,
                    "matched_author": ", ".join(cand_authors),
                    "score": score,
                    "source": "GoogleBooks"
                }

        if best_match and best_match["score"] >= 0.75:
            return best_match

    return None


# --- 6. PROVIDER: OPEN LIBRARY API ---
def search_open_library(clean_title: str, author_last: str) -> dict | None:
    """Searches Open Library API with metadata projection and fast timeout fallback."""
    api_url = "https://openlibrary.org/search.json"
    params = {
        "q": f"{clean_title} {author_last}".strip(),
        "limit": 5,
        "fields": "key,title,author_name,isbn"
    }

    res = robust_http_get(api_url, params=params, max_retries=2, base_delay=1.5, timeout=(3.0, 7.0))
    if not res or res.status_code != 200:
        return None

    try:
        docs = res.json().get("docs", [])
    except Exception:
        return None

    best_match = None
    best_score = 0.0

    for doc in docs:
        isbns = doc.get("isbn", [])
        if not isbns:
            continue

        valid_isbns = [normalize_isbn(i) for i in isbns if normalize_isbn(i)]
        if not valid_isbns:
            continue

        target_isbn = next((i for i in valid_isbns if i.startswith(("978", "979"))), valid_isbns[0])
        cand_title = doc.get("title", "")
        cand_authors = doc.get("author_name", [])

        score = compute_similarity(clean_title, author_last, cand_title, cand_authors)
        if score > best_score:
            best_score = score
            best_match = {
                "isbn": target_isbn,
                "matched_title": cand_title,
                "matched_author": ", ".join(cand_authors),
                "score": score,
                "source": "OpenLibrary"
            }

    if best_match and best_match["score"] >= 0.75:
        return best_match

    return None


# --- 7. PROVIDER: GEMINI BIBLIOGRAPHIC SEARCH AGENT ---
def search_gemini_bibliographic(clean_title: str, clean_author: str) -> dict | None:
    """
    Uses Gemini with Google Search grounding as an expert bibliographic agent
    to resolve obscure, out-of-print, or specialized chess editions.
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    try:
        client = genai.Client(api_key=api_key)
        chat = client.chats.create(
            model="gemini-3.5-flash",
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
                response_mime_type="application/json"
            )
        )
        prompt = f"""
Search online for the official 10-digit or 13-digit ISBN for this chess book if an ISBN was ever assigned:
Title: {clean_title}
Author: {clean_author}

Return ONLY a valid JSON object matching this structure:
{{
  "isbn": "<string 10 or 13 digit ISBN without dashes, or null if pre-ISBN / unindexed booklet>",
  "title": "<exact published book title>",
  "author": "<author name>",
  "publisher": "<publisher name if known>",
  "is_valid_isbn": <true or false>,
  "notes": "<brief explanation>"
}}
"""
        response = chat.send_message(prompt)
        raw_text = response.text.strip()
        if raw_text.startswith("```json"):
            raw_text = raw_text[7:]
        if raw_text.startswith("```"):
            raw_text = raw_text[3:]
        if raw_text.endswith("```"):
            raw_text = raw_text[:-3]

        data = json.loads(raw_text.strip())
        raw_isbn = data.get("isbn")
        if raw_isbn:
            norm_isbn = normalize_isbn(str(raw_isbn))
            if norm_isbn:
                return {
                    "isbn": norm_isbn,
                    "matched_title": data.get("title", clean_title),
                    "matched_author": data.get("author", clean_author),
                    "score": 0.90,
                    "source": "GeminiBibliographic"
                }
    except Exception as e:
        print(f"      [!] Gemini bibliographic lookup error: {e}")

    return None


# --- 8. MULTI-TIER ORCHESTRATION ---
def resolve_book_metadata(title: str, author: str, publisher: str = "", enable_gemini: bool = True) -> dict | None:
    """
    Tiered resolution workflow:
    1. Tests Google Books across intelligent query variations.
    2. Tests Open Library if Google Books yielded no match.
    3. Employs Gemini Search Grounding agent for tricky/vintage items.
    """
    variations = clean_query_variations(title, author)

    # Tier 1: Google Books
    for q_title, q_author in variations:
        time.sleep(0.4)
        match = search_google_books(q_title, q_author)
        if match:
            return match

    # Tier 2: Open Library
    for q_title, q_author in variations:
        time.sleep(0.6)
        match = search_open_library(q_title, q_author)
        if match:
            return match

    # Tier 3: Gemini Search Agent
    if enable_gemini:
        clean_primary_title = variations[0][0]
        time.sleep(0.5)
        match = search_gemini_bibliographic(clean_primary_title, author)
        if match:
            return match

    return None
