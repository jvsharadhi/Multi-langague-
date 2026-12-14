import os, re, sqlite3, uuid, hashlib
from datetime import datetime, date, timedelta
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, send_from_directory, session
from werkzeug.utils import secure_filename

try:
    import pdfplumber
except ImportError:
    pdfplumber = None

try:
    from PIL import Image
    import pytesseract
except ImportError:
    Image = None
    pytesseract = None

try:
    from deep_translator import GoogleTranslator
except ImportError:
    GoogleTranslator = None

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "health_connect.db"))
ALLOWED_EXTENSIONS = {"pdf", "png", "jpg", "jpeg"}
LANGUAGES = {
    "English": "en", "Kannada": "kn", "Hindi": "hi",
    "Telugu": "te", "Tamil": "ta", "Malayalam": "ml"
}

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret-key")
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024
os.makedirs(UPLOAD_DIR, exist_ok=True)

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL, original_name TEXT,
            extracted_text TEXT, summary TEXT, language TEXT,
            created_at TEXT NOT NULL
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL, value REAL NOT NULL,
            second_value REAL, unit TEXT, notes TEXT,
            recorded_at TEXT NOT NULL
        )""")

def allowed_file(name):
    return "." in name and name.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

def extract_text(path):
    ext = path.rsplit(".", 1)[1].lower()
    if ext == "pdf":
        if not pdfplumber:
            return "PDF extraction unavailable. Install dependencies from requirements.txt."
        chunks = []
        try:
            with pdfplumber.open(path) as pdf:
                for page in pdf.pages:
                    chunks.append(page.extract_text() or "")
        except Exception as exc:
            return f"Could not read PDF: {exc}"
        return "\n".join(chunks).strip()
    if ext in {"png", "jpg", "jpeg"}:
        if not (Image and pytesseract):
            return "Image OCR unavailable. Install Tesseract OCR and Python dependencies."
        try:
            return pytesseract.image_to_string(Image.open(path))
        except Exception as exc:
            return f"Could not read image: {exc}"
    return ""


# Common laboratory test names and aliases. The parser uses the laboratory's own
# reference interval whenever it is printed; it does not invent a diagnosis.
TEST_ALIASES = {
    "Haemoglobin": ["haemoglobin", "hemoglobin", "hb"],
    "WBC": ["total wbc", "white blood cell", "wbc", "total leukocyte"],
    "RBC": ["red blood cell", "rbc", "erythrocyte count"],
    "Platelet count": ["platelet count", "platelets", "plt"],
    "Fasting blood glucose": ["fasting blood sugar", "fasting glucose", "fbs"],
    "Random blood glucose": ["random blood sugar", "random glucose", "rbs"],
    "HbA1c": ["hba1c", "glycated haemoglobin", "glycated hemoglobin"],
    "Total cholesterol": ["total cholesterol", "cholesterol total"],
    "HDL cholesterol": ["hdl cholesterol", "hdl-c", "hdl"],
    "LDL cholesterol": ["ldl cholesterol", "ldl-c", "ldl"],
    "Triglycerides": ["triglycerides", "triglyceride", "tg"],
    "Creatinine": ["serum creatinine", "creatinine"],
    "Urea": ["blood urea", "serum urea", "urea"],
    "TSH": ["tsh", "thyroid stimulating hormone"],
    "ALT (SGPT)": ["alt", "sgpt", "alanine aminotransferase"],
    "AST (SGOT)": ["ast", "sgot", "aspartate aminotransferase"],
    "Vitamin D": ["25-oh vitamin d", "vitamin d", "25 hydroxy vitamin d"],
    "Vitamin B12": ["vitamin b12", "b12"],
    "Calcium": ["serum calcium", "calcium"],
    "Uric acid": ["uric acid"],
    "Blood Pressure": ["blood pressure", "bp"],
}

TEST_EXPLANATIONS = {
    "Haemoglobin": "A protein in red blood cells that carries oxygen.",
    "WBC": "White blood cells help the body fight infections.",
    "RBC": "Red blood cells carry oxygen around the body.",
    "Platelet count": "Platelets help blood clot.",
    "Fasting blood glucose": "Measures blood glucose after fasting.",
    "Random blood glucose": "Measures blood glucose at the time the sample was taken.",
    "HbA1c": "Reflects average blood glucose over roughly the previous 2–3 months.",
    "Total cholesterol": "Measures total cholesterol in the blood.",
    "HDL cholesterol": "HDL is often called good cholesterol because it helps carry cholesterol away.",
    "LDL cholesterol": "LDL is often called bad cholesterol because higher levels can increase cardiovascular risk.",
    "Triglycerides": "Measures a type of fat in the blood.",
    "Creatinine": "A waste product used as one indicator of kidney function.",
    "Urea": "A waste product that can help assess kidney function, interpreted with other tests.",
    "TSH": "A hormone test used to assess thyroid function.",
    "ALT (SGPT)": "An enzyme that can rise with liver-cell irritation or injury.",
    "AST (SGOT)": "An enzyme found in several tissues, including the liver and muscles.",
    "Vitamin D": "A vitamin important for bone and muscle health.",
    "Vitamin B12": "A vitamin important for nerves and healthy blood cells.",
    "Calcium": "A mineral important for bones, muscles and nerve function.",
    "Uric acid": "A waste product; high levels may be associated with gout in some people.",
    "Blood Pressure": "Measures the pressure of blood against artery walls.",
}

def _parse_reference_range(line):
    # Examples: "12.0 - 16.0", "4 to 10", "Reference range: 10-15"
    m = re.search(r"(?<![\w/])(\d+(?:\.\d+)?)\s*(?:-|–|—|to)\s*(\d+(?:\.\d+)?)(?![\w/])", line, re.I)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        if lo < hi:
            return lo, hi, m.group(0).strip()
    return None

def analyze_lab_report(text):
    results = []
    if not text:
        return results
    seen = set()
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        low = line.lower()
        # Ignore broad header/footer lines that are unlikely to contain a result.
        for name, aliases in TEST_ALIASES.items():
            if name in seen:
                continue
            alias = next((a for a in sorted(aliases, key=len, reverse=True)
                          if re.search(r"(?<![a-z0-9])" + re.escape(a) + r"(?![a-z0-9])", low)), None)
            if not alias:
                continue
            # Avoid matching "HDL" as part of "LDL" etc.
            tail = line[re.search(re.escape(alias), low).end():]
            nums = re.findall(r"(?<![A-Za-z])[-+]?\d+(?:,\d{3})*(?:\.\d+)?", tail)
            if name == "Blood Pressure":
                bp = re.search(r"(\d{2,3})\s*/\s*(\d{2,3})", tail)
                if not bp:
                    bp = re.search(r"(\d{2,3})\s*/\s*(\d{2,3})", line)
                if bp:
                    val = float(bp.group(1)); second = float(bp.group(2))
                    results.append({"name": name, "value": f"{int(val)}/{int(second)}",
                                    "unit": "mmHg", "range": None,
                                    "status": "Review with a clinician; interpretation depends on repeat measurements and context.",
                                    "explanation": TEST_EXPLANATIONS[name]})
                    seen.add(name)
                continue
            if not nums:
                continue
            # First numeric value after the test label is treated as the result.
            try:
                value = float(nums[0].replace(",", ""))
            except ValueError:
                continue
            unit_match = re.search(r"\b(?:mg/dL|mmol/L|g/dL|g/L|IU/L|U/L|mIU/L|uIU/mL|pg/mL|ng/mL|ng/dL|mmol/mol|%|10\^?[369]/(?:uL|µL|L)|cells?/?(?:uL|µL))\b", tail, re.I)
            unit = unit_match.group(0) if unit_match else ""
            ref = _parse_reference_range(line)
            status = "Reference range not detected — compare with the range printed by the laboratory."
            ref_text = None
            if ref:
                lo, hi, ref_text = ref
                if value < lo:
                    status = "Below the reference range printed on this report."
                elif value > hi:
                    status = "Above the reference range printed on this report."
                else:
                    status = "Within the reference range printed on this report."
            results.append({"name": name, "value": f"{value:g}", "unit": unit,
                            "range": ref_text, "status": status,
                            "explanation": TEST_EXPLANATIONS.get(name, "A laboratory measurement.")})
            seen.add(name)
    return results

def extract_measurements(text):
    # Kept for compatibility with the app's existing BP/sugar tracking feature.
    found = []
    for item in analyze_lab_report(text):
        if item["name"] == "Blood Pressure":
            m = re.match(r"(\d+)/(\d+)", item["value"])
            if m:
                found.append(("Blood Pressure", float(m.group(1)), float(m.group(2)), "mmHg"))
        elif item["name"] in {"Fasting blood glucose", "Random blood glucose"}:
            found.append(("Blood Sugar", float(item["value"]), None, item["unit"] or "mg/dL"))
    return found

def measurement_status(kind, value, second=None):
    if kind == "Blood Pressure":
        if value >= 180 or (second is not None and second >= 120):
            return "Very high – seek urgent medical assessment"
        if value >= 140 or (second is not None and second >= 90):
            return "High"
        if value < 90 or (second is not None and second < 60):
            return "Low"
        return "Within common adult reference range"
    if kind == "Blood Sugar":
        if value < 70:
            return "Low"
        if value >= 200:
            return "High – interpretation depends on test type and timing"
        if value >= 126:
            return "High if this is a fasting reading; confirm with a clinician"
        return "Interpret using fasting/random status and clinician guidance"
    return "Needs clinician interpretation"

def make_summary(text):
    results = analyze_lab_report(text)
    if not text.strip():
        return ("No readable text was extracted from this file. It may be a scanned PDF or unclear image. "
                "Try a clearer file. This application cannot diagnose medical conditions.")
    if not results:
        return ("The report text was extracted, but the application could not confidently identify "
                "supported test-result lines. Open 'Extracted report text' and verify the file. "
                "A scanned PDF may require OCR. No diagnosis can be made from this extraction.")
    lines = ["COMPLETE REPORT OVERVIEW",
             f"The application identified {len(results)} test result(s). Please verify each value against the original report."]
    for item in results:
        value = item["value"] + ((" " + item["unit"]) if item["unit"] else "")
        lines.extend(["", f"{item['name']}: {value}",
                      f"What it measures: {item['explanation']}",
                      f"Interpretation: {item['status']}"])
        if item["range"]:
            lines.append(f"Reference interval printed in report: {item['range']}")
    lines.extend(["", "IMPORTANT",
                  "A result outside a reference interval does not by itself confirm a disease. "
                  "Reference intervals can differ by laboratory, age, sex, pregnancy status and other factors. "
                  "Some tests also depend on fasting status, medicines and symptoms.",
                  "Discuss abnormal, unexpected or persistent results with a qualified healthcare professional. "
                  "Seek urgent care for severe symptoms rather than relying on this report summary.",
                  "This is an educational aid, not a medical diagnosis or a treatment plan."])
    return "\n".join(lines)

_translation_cache = {}

def translate_text(text, language):
    code = LANGUAGES.get(language, "en")
    if code == "en" or not text:
        return text
    cache_key = (code, hashlib.sha256(text.encode("utf-8")).hexdigest())
    if cache_key in _translation_cache:
        return _translation_cache[cache_key]
    if GoogleTranslator is None:
        return text + "\n\n[Translation package unavailable. Install requirements.txt and ensure internet access.]"
    try:
        # Translate paragraph-aware chunks to reduce service length errors.
        chunks, current = [], ""
        for paragraph in text.splitlines():
            candidate = (current + "\n" + paragraph).strip()
            if len(candidate) > 3000 and current:
                chunks.append(current)
                current = paragraph
            else:
                current = candidate
        if current:
            chunks.append(current)
        translated = [GoogleTranslator(source="auto", target=code).translate(c) for c in chunks]
        result = "\n\n".join(translated)
        _translation_cache[cache_key] = result
        return result
    except Exception:
        app.logger.exception("Translation failed")
        return text + "\n\n[Translation service is temporarily unavailable. The English analysis is shown above.]"

@app.context_processor
def inject_language():
    return {"ui_language": session.get("ui_language", "English"), "languages": LANGUAGES.keys()}

@app.route("/set-language", methods=["POST"])
def set_language():
    language = request.form.get("language", "English")
    session["ui_language"] = language if language in LANGUAGES else "English"
    return redirect(request.referrer or url_for("index"))

@app.route("/api/translate-ui", methods=["POST"])
def translate_ui():
    data = request.get_json(silent=True) or {}
    language = data.get("language", session.get("ui_language", "English"))
    texts = data.get("texts", [])
    if language not in LANGUAGES or not isinstance(texts, list):
        return jsonify({"translations": []}), 400
    # Use the translator's batch endpoint so a page does not trigger dozens of requests.
    items = [str(item) for item in texts[:40]]
    if language == "English":
        return jsonify({"translations": items})
    if GoogleTranslator is None:
        return jsonify({"translations": items, "warning": "Translation package unavailable"})
    output = []
    missing_items, missing_positions = [], []
    code = LANGUAGES[language]
    for index, item in enumerate(items):
        key = (code, hashlib.sha256(item.encode("utf-8")).hexdigest())
        if key in _translation_cache:
            output.append(_translation_cache[key])
        else:
            output.append(None)
            missing_items.append(item)
            missing_positions.append((index, key))
    if missing_items:
        try:
            translated_items = GoogleTranslator(source="auto", target=code).translate_batch(missing_items)
            for (index, key), translated in zip(missing_positions, translated_items):
                output[index] = translated or items[index]
                _translation_cache[key] = output[index]
        except Exception:
            app.logger.exception("UI translation failed")
            return jsonify({"translations": items, "warning": "Translation service unavailable"})
    return jsonify({"translations": output})

@app.route("/")
def index():
    with db() as con:
        readings = con.execute("SELECT * FROM readings ORDER BY recorded_at DESC LIMIT 6").fetchall()
        reports = con.execute("SELECT * FROM reports ORDER BY created_at DESC LIMIT 5").fetchall()
    return render_template("index.html", readings=readings, reports=reports)

@app.route("/upload", methods=["POST"])
def upload():
    f = request.files.get("report")
    language = request.form.get("language", "English")
    if not f or not f.filename:
        flash("Choose a report file first.", "error")
        return redirect(url_for("index"))
    if not allowed_file(f.filename):
        flash("Allowed formats: PDF, PNG, JPG and JPEG.", "error")
        return redirect(url_for("index"))
    original = secure_filename(f.filename)
    ext = original.rsplit(".", 1)[1].lower()
    stored = f"{uuid.uuid4().hex}.{ext}"
    path = os.path.join(UPLOAD_DIR, stored)
    f.save(path)
    extracted = extract_text(path)
    summary = make_summary(extracted)
    translated = translate_text(summary, language)
    with db() as con:
        cur = con.execute(
            "INSERT INTO reports(filename, original_name, extracted_text, summary, language, created_at) VALUES(?,?,?,?,?,?)",
            (stored, original, extracted, translated, language, datetime.now().isoformat(timespec="seconds"))
        )
        report_id = cur.lastrowid
        # Save recognized readings for tracking.
        for kind, v1, v2, unit in extract_measurements(extracted):
            con.execute("INSERT INTO readings(kind,value,second_value,unit,notes,recorded_at) VALUES(?,?,?,?,?,?)",
                        (kind, v1, v2, unit, f"Imported from {original}", datetime.now().isoformat(timespec="seconds")))
    return redirect(url_for("report_detail", report_id=report_id))

@app.route("/report/<int:report_id>")
def report_detail(report_id):
    with db() as con:
        report = con.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
    if not report:
        flash("Report not found.", "error")
        return redirect(url_for("index"))
    return render_template("report.html", report=report, languages=LANGUAGES.keys(),
                           lab_results=analyze_lab_report(report["extracted_text"] or ""))

@app.route("/report/<int:report_id>/translate", methods=["POST"])
def report_translate(report_id):
    language = request.form.get("language", "English")
    with db() as con:
        report = con.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
        if not report:
            flash("Report not found.", "error")
            return redirect(url_for("index"))
        translated = translate_text(make_summary(report["extracted_text"] or ""), language)
        con.execute("UPDATE reports SET summary=?, language=? WHERE id=?", (translated, language, report_id))
    return redirect(url_for("report_detail", report_id=report_id))

@app.route("/add-reading", methods=["POST"])
def add_reading():
    kind = request.form.get("kind")
    try:
        value = float(request.form.get("value", ""))
        second_raw = request.form.get("second_value", "").strip()
        second = float(second_raw) if second_raw else None
    except ValueError:
        flash("Enter valid numeric readings.", "error")
        return redirect(url_for("index"))
    if kind not in {"Blood Pressure", "Blood Sugar"} or value <= 0 or (second is not None and second <= 0):
        flash("Please enter a valid reading.", "error")
        return redirect(url_for("index"))
    if kind == "Blood Pressure" and second is None:
        flash("Enter both systolic and diastolic BP values.", "error")
        return redirect(url_for("index"))
    unit = "mmHg" if kind == "Blood Pressure" else "mg/dL"
    recorded = request.form.get("recorded_at") or datetime.now().strftime("%Y-%m-%dT%H:%M")
    with db() as con:
        con.execute("INSERT INTO readings(kind,value,second_value,unit,notes,recorded_at) VALUES(?,?,?,?,?,?)",
                    (kind, value, second, unit, request.form.get("notes",""), recorded))
    flash("Reading saved.", "success")
    return redirect(url_for("index"))

@app.route("/history")
def history():
    with db() as con:
        reports = con.execute("SELECT * FROM reports ORDER BY created_at DESC").fetchall()
        readings = con.execute("SELECT * FROM readings ORDER BY recorded_at DESC").fetchall()
    return render_template("history.html", reports=reports, readings=readings)

@app.route("/api/readings")
def readings_api():
    kind = request.args.get("kind", "Blood Pressure")
    with db() as con:
        rows = con.execute("SELECT * FROM readings WHERE kind=? ORDER BY recorded_at ASC", (kind,)).fetchall()
    return jsonify([{
        "date": r["recorded_at"][:10],
        "value": r["value"],
        "second": r["second_value"],
        "unit": r["unit"],
        "status": measurement_status(kind, r["value"], r["second_value"])
    } for r in rows])

@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    # Uploaded files are served only from this application's upload directory.
    return send_from_directory(UPLOAD_DIR, filename, as_attachment=True)

@app.errorhandler(413)
def too_large(_):
    flash("File is too large. Maximum upload size is 12 MB.", "error")
    return redirect(url_for("index"))

init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
