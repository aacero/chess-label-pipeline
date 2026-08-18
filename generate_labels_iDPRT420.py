import csv
import json
import os
import sys
import datetime
from io import BytesIO
import barcode
from barcode.writer import ImageWriter
from PIL import Image, ImageDraw, ImageFont, ImageOps

# 203 DPI Dimensions for 2.25" x 1.25"
LABEL_WIDTH = 456
LABEL_HEIGHT = 254
MARGIN_X = 16
PRINTED_TRACKER_FILE = "printed_labels.json"

def get_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    font_candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf" if bold else "/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf",
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
        "arialbd.ttf" if bold else "arial.ttf"
    ]
    for font_name in font_candidates:
        try:
            return ImageFont.truetype(font_name, size)
        except (IOError, OSError):
            continue
    return ImageFont.load_default()


def create_label(title: str, author: str, code_str: str) -> Image.Image:
    canvas = Image.new("RGB", (LABEL_WIDTH, LABEL_HEIGHT), color=(255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    
    font_title = get_font(20, bold=True)
    font_author = get_font(15, bold=False)
    font_code = get_font(17, bold=True)

    # Title & Author layout
    title_clean = title.strip()
    title_text = title_clean if len(title_clean) <= 30 else title_clean[:27] + "..."
    draw.text((MARGIN_X, 18), title_text, font=font_title, fill=(0, 0, 0))

    author_clean = author.strip()
    author_text = author_clean if len(author_clean) <= 36 else author_clean[:33] + "..."
    draw.text((MARGIN_X, 48), author_text, font=font_author, fill=(0, 0, 0))

    # Symbology Selection
    clean_digits = "".join(filter(str.isdigit, code_str))
    use_ean13 = (len(clean_digits) == 13 and code_str.strip().isdigit())
    barcode_type = "ean13" if use_ean13 else "code128"
    code_data = clean_digits if use_ean13 else code_str.strip()
    
    # 2-dot module width locking (0.25mm @ 203 DPI)
    writer = ImageWriter()
    writer_options = {
        "module_width": 0.25,
        "module_height": 11.0,
        "quiet_zone": 1.0,
        "margin_top": 0.0,
        "margin_bottom": 0.0,
        "dpi": 203,
        "write_text": False
    }
    
    code_class = barcode.get_barcode_class(barcode_type)
    code_instance = code_class(code_data, writer=writer)
    
    bc_buffer = BytesIO()
    code_instance.write(bc_buffer, options=writer_options)
    bc_buffer.seek(0)
    
    bc_img = Image.open(bc_buffer).convert("RGB")
    inverted = ImageOps.invert(bc_img.convert("L"))
    bbox = inverted.getbbox()
    bc_cropped = bc_img.crop(bbox) if bbox else bc_img

    bc_w, bc_h = bc_cropped.size
    bc_x = max(MARGIN_X, (LABEL_WIDTH - bc_w) // 2)
    bc_y = 80
    canvas.paste(bc_cropped, (bc_x, bc_y))

    # Human-Readable Label Footer
    label_footer = f"ISBN {code_str.strip()}" if use_ean13 else f"ID: {code_str.strip()}"
    text_bbox = draw.textbbox((0, 0), label_footer, font=font_code)
    text_width = text_bbox[2] - text_bbox[0]
    
    footer_x = (LABEL_WIDTH - text_width) // 2
    footer_y = bc_y + bc_h + 12
    draw.text((footer_x, footer_y), label_footer, font=font_code, fill=(0, 0, 0))

    # Binary 1-bit monochrome conversion
    return canvas.convert("L").point(lambda x: 0 if x < 160 else 255, mode="1")


def load_printed_tracker() -> set:
    if os.path.exists(PRINTED_TRACKER_FILE):
        with open(PRINTED_TRACKER_FILE, "r") as f:
            return set(json.load(f))
    return set()

def save_printed_tracker(printed_set: set):
    with open(PRINTED_TRACKER_FILE, "w") as f:
        json.dump(list(printed_set), f, indent=2)


def batch_generate_pdf(csv_file: str, print_all: bool = False):
    if not os.path.exists(csv_file):
        print(f"[ERROR] Target file '{csv_file}' not found.")
        return

    printed_tracker = load_printed_tracker()
    labels = []
    new_codes = []

    with open(csv_file, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            code_val = row.get("isbn") or row.get("id") or ""
            code_val = code_val.strip()
            
            # Print only unprinted items unless --all is passed
            if code_val and (print_all or code_val not in printed_tracker):
                label_1bit = create_label(row["title"], row["author"], code_val)
                labels.append(label_1bit.convert("RGB"))
                new_codes.append(code_val)

    if not labels:
        print(f"All records in '{csv_file}' have already been printed. (Use --all to reprint entire file).")
        return

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    batch_pdf = f"labels_batch_{timestamp}.pdf"
    latest_pdf = "labels_latest.pdf"

    # Save timestamped batch PDF and update labels_latest.pdf
    labels[0].save(batch_pdf, save_all=True, append_images=labels[1:], resolution=203.0)
    labels[0].save(latest_pdf, save_all=True, append_images=labels[1:], resolution=203.0)

    # Mark as printed
    printed_tracker.update(new_codes)
    save_printed_tracker(printed_tracker)

    print(f"[SUCCESS] Generated {len(labels)} NEW label(s):")
    print(f"          -> Batch file:  {batch_pdf}")
    print(f"          -> Ready file:  {latest_pdf}")


if __name__ == "__main__":
    # Usage:
    #   python generate_labels.py           (Prints new verified books)
    #   python generate_labels.py --review  (Prints new reviewed/asset books)
    #   python generate_labels.py --all     (Forces reprint of all verified books)
    target_csv = "books_needs_review.csv" if "--review" in sys.argv else "books_verified.csv"
    force_all = "--all" in sys.argv
    batch_generate_pdf(target_csv, print_all=force_all)
