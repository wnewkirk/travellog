"""Photos, scans and documents: storage, thumbnails, text recognition, suggestions.

Text recognition (OCR) runs ON THE MAC using Apple's built-in Vision framework
(the same engine as Live Text) via the `ocrmac` package. No internet, no AI
service. On other systems it falls back to Tesseract if installed, otherwise
OCR is simply marked 'unavailable'.
"""
import queue
import re
import shutil
import sys
import tempfile
import threading
import uuid
from datetime import date, datetime
from pathlib import Path

from . import config, db

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".gif", ".webp", ".bmp"}
PDF_EXT = {".pdf"}
MAX_OCR_PAGES = 25

try:
    from PIL import Image, ImageOps
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except Exception:
        pass
except Exception:  # pragma: no cover
    Image = None


def media_type_for(name):
    ext = Path(name).suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in PDF_EXT:
        return "pdf"
    return "other"


def safe_name(name):
    base = re.sub(r"[^A-Za-z0-9._ -]+", "_", Path(name).name).strip() or "file"
    return base[:120]


def store_upload(fileobj, original_name, owner_type, owner_id):
    """Save an uploaded file under media/<year>/<owner>/ and return relative path."""
    sub = Path(datetime.now().strftime("%Y")) / f"{owner_type}-{owner_id}"
    folder = config.MEDIA_DIR / sub
    folder.mkdir(parents=True, exist_ok=True)
    name = safe_name(original_name)
    dest = folder / name
    if dest.exists():
        dest = folder / f"{dest.stem}-{uuid.uuid4().hex[:6]}{dest.suffix}"
    with open(dest, "wb") as out:
        shutil.copyfileobj(fileobj, out)
    return str(dest.relative_to(config.MEDIA_DIR))


def thumb_path(att_id):
    return config.THUMB_DIR / f"{att_id}.jpg"


def make_thumb(att):
    if Image is None:
        return None
    src = config.MEDIA_DIR / att["path"]
    out = thumb_path(att["id"])
    try:
        if att["media_type"] == "image":
            im = Image.open(src)
            im = ImageOps.exif_transpose(im)
        elif att["media_type"] == "pdf":
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(str(src))
            im = pdf[0].render(scale=1.0).to_pil()
            pdf.close()
        else:
            return None
        im = im.convert("RGB")
        im.thumbnail((480, 480))
        im.save(out, "JPEG", quality=82)
        return out
    except Exception:
        return None


# ---------- OCR ----------

def ocr_engine():
    if sys.platform == "darwin":
        try:
            import ocrmac  # noqa: F401
            return "apple"
        except Exception:
            pass
    try:
        import pytesseract
        pytesseract.get_tesseract_version()
        return "tesseract"
    except Exception:
        return None


def _ocr_image(pil_image, engine):
    if engine == "apple":
        from ocrmac import ocrmac
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            pil_image.save(tf.name)
            path = tf.name
        try:
            ann = ocrmac.OCR(path, recognition_level="accurate").recognize()
        finally:
            Path(path).unlink(missing_ok=True)
        return _lines_from_boxes(ann)
    if engine == "tesseract":
        import pytesseract
        return pytesseract.image_to_string(pil_image)
    return ""


def _lines_from_boxes(ann):
    """ocrmac returns (text, confidence, (x, y, w, h)) with y measured from the
    bottom. Group fragments into lines top-to-bottom, left-to-right."""
    items = sorted(ann, key=lambda a: (-round(a[2][1] + a[2][3] / 2, 2), a[2][0]))
    lines, current, last_y = [], [], None
    for text, _conf, box in items:
        y = box[1] + box[3] / 2
        if last_y is not None and abs(y - last_y) > max(box[3] * 0.6, 0.006):
            lines.append(" ".join(current))
            current = []
        current.append(text)
        last_y = y
    if current:
        lines.append(" ".join(current))
    return "\n".join(lines)


def run_ocr(att):
    """Return (status, text)."""
    engine = ocr_engine()
    src = config.MEDIA_DIR / att["path"]
    try:
        if att["media_type"] == "pdf":
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(str(src))
            parts = []
            for i in range(min(len(pdf), MAX_OCR_PAGES)):
                page = pdf[i]
                txt = page.get_textpage().get_text_range().strip()
                if len(txt) < 25 and engine:  # image-only page: recognize it
                    txt = _ocr_image(page.render(scale=2.5).to_pil(), engine)
                parts.append(txt)
            pdf.close()
            text = "\n\n".join(p for p in parts if p)
            return ("done" if (text or engine) else "unavailable"), text
        if att["media_type"] == "image":
            if not engine:
                return "unavailable", ""
            im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
            return "done", _ocr_image(im, engine)
        return "skipped", ""
    except Exception as e:
        return "error", f"{e.__class__.__name__}: {e}"


class Worker:
    """Background thread: thumbnails + OCR for new attachments."""

    def __init__(self):
        self.q = queue.Queue()
        self.t = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.t.start()
        conn = db.connect()
        for r in conn.execute("SELECT id FROM attachments WHERE ocr_status='pending'"):
            self.q.put(r["id"])
        conn.close()

    def add(self, att_id):
        self.q.put(att_id)

    def _run(self):
        while True:
            att_id = self.q.get()
            try:
                process(att_id)
            except Exception:
                pass


def process(att_id):
    conn = db.connect()
    att = conn.execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
    if att:
        make_thumb(att)
        if att["ocr_status"] == "skipped":  # e.g. portraits of people: thumbnail only
            conn.close()
            return
        status, text = run_ocr(att)
        if status == "error":
            conn.execute("UPDATE attachments SET ocr_status='error', ocr_text='' WHERE id=?", (att_id,))
            (config.LOG_DIR / "ocr_errors.log").open("a").write(f"{datetime.now()} #{att_id} {text}\n")
        else:
            conn.execute("UPDATE attachments SET ocr_status=?, ocr_text=? WHERE id=?", (status, text, att_id))
        conn.commit()
    conn.close()


worker = Worker()


# ---------- suggestions from scanned text (rule-based, no AI) ----------

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
MONTH_RE = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"


def _year(y):
    y = int(y)
    if y < 100:
        y += 1900 if y >= 50 else 2000
    return y


def _mk(y, m, d):
    try:
        dt = date(_year(y), int(m), int(d))
    except ValueError:
        return None
    if 1950 <= dt.year <= date.today().year + 2:
        return dt
    return None


def find_dates(text):
    found = []
    t = text.lower()
    for m in re.finditer(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", t):
        found.append(_mk(m[1], m[2], m[3]))
    for m in re.finditer(r"\b(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})\b", t):  # US style MM/DD/YY
        found.append(_mk(m[3], m[1], m[2]))
    for m in re.finditer(MONTH_RE + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4}|'?\d{2})\b", t):
        found.append(_mk(m[3].strip("'"), MONTHS[m[1][:3]], m[2]))
    for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + MONTH_RE + r"\.?,?\s+(\d{4})\b", t):
        found.append(_mk(m[3], MONTHS[m[2][:3]], m[1]))
    for m in re.finditer(r"\b(\d{1,2})" + MONTH_RE[:-1] + r")(\d{2})\b", t):  # airline style 14MAR92
        found.append(_mk(m[3], MONTHS[m[2][:3]], m[1]))
    return sorted({d for d in found if d})


def find_amounts(text):
    out = []
    for m in re.finditer(r"(?:\$|USD\s?)\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d{2})?", text):
        try:
            out.append(float(m[1].replace(",", "") + (m[2] or "")))
        except ValueError:
            pass
    return out


def find_known_items(conn, text):
    """Names already in Dad's lists that appear in the text."""
    found = {}
    low = " " + re.sub(r"\s+", " ", text.lower()) + " "
    rows = [(r["kind"], r["name"], r["name"]) for r in conn.execute("SELECT kind, name FROM items")]
    # Nicknames count too ("Bob" -> Robert Smith). Only ever a suggestion.
    rows += [(r["kind"], r["alias"], r["name"]) for r in conn.execute(
        "SELECT a.kind, a.alias, i.name FROM item_aliases a JOIN items i ON i.id=a.item_id")]
    for kind_key, needle, name in rows:
        if len(needle) < 3 or (len(needle) < 4 and needle == name):
            continue
        if re.search(r"(?<![a-z0-9])" + re.escape(needle.lower()) + r"(?![a-z0-9])", low):
            found.setdefault(kind_key, []).append(name)
    # Drop names contained in a longer match of the same kind ("Georgia" inside "South Georgia")
    for k, names in found.items():
        found[k] = sorted({n for n in names if not any(n != o and n.lower() in o.lower() for o in names)})
    return found


def suggest(conn, text):
    dates = find_dates(text)
    s = {"dates": dates, "amounts": find_amounts(text), "items": find_known_items(conn, text),
         "start_date": None, "days": None}
    if dates:
        s["start_date"] = dates[0].isoformat()
        span = (dates[-1] - dates[0]).days + 1
        if 1 < span <= 60:
            s["days"] = span
    return s
