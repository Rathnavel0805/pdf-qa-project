import os
import re
import json
import threading
import uuid
from pathlib import Path

from flask import Flask, request, jsonify, render_template, redirect, url_for
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from werkzeug.utils import secure_filename
from openai import OpenAI
from dotenv import load_dotenv

from sqlalchemy import text
from scanner import scan_file_bytes
from models import db, User, Document
from azure_storage import upload_bytes_to_azure, get_blob_text, blob_exists, delete_from_azure
from pyq_collector import is_valid_http_url, collect_and_scan_pyqs

# --- Configuration & Setup ---
load_dotenv()

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "college-project-secret-key-2026")
db_url = os.getenv("DATABASE_URL", "sqlite:///tutor.db")
if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)
app.config["SQLALCHEMY_DATABASE_URI"] = db_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB upload limit

# Initialize Database
db.init_app(app)

# Initialize Flask-Login
login_manager = LoginManager()
login_manager.login_view = "login"
login_manager.init_app(app)

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

@login_manager.unauthorized_handler
def unauthorized():
    if request.is_json or request.path.startswith(("/chat", "/documents", "/document/", "/upload")):
        return jsonify({"error": "Session expired or unauthorized. Please log in again."}), 401
    return redirect(url_for("login"))

def ensure_username_not_unique():
    """Migrate existing users table so only email is unique and duplicate usernames are allowed."""
    dialect = db.engine.dialect.name
    if dialect == "sqlite":
        row = db.session.execute(
            text("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'")
        ).fetchone()
        ddl = (row[0] if row else "") or ""
        idx_rows = db.session.execute(text("PRAGMA index_list('users')")).fetchall()
        has_unique_username = bool(re.search(r"UNIQUE\s*\(\s*\"?username\"?\s*\)|username[^\n,]*UNIQUE", ddl, re.IGNORECASE))
        if not has_unique_username:
            for idx in idx_rows:
                idx_name = idx[1]
                is_unique = idx[2]
                if is_unique:
                    cols = [c[2] for c in db.session.execute(text(f"PRAGMA index_info('{idx_name}')")).fetchall()]
                    if cols == ["username"]:
                        has_unique_username = True
                        break
        if has_unique_username:
            db.session.execute(text("PRAGMA foreign_keys=OFF"))
            db.session.execute(text(
                "CREATE TABLE users_new ("
                "id INTEGER NOT NULL PRIMARY KEY, "
                "username VARCHAR(80) NOT NULL, "
                "email VARCHAR(120) NOT NULL UNIQUE, "
                "password_hash VARCHAR(255) NOT NULL, "
                "created_at DATETIME)"
            ))
            db.session.execute(text(
                "INSERT INTO users_new (id, username, email, password_hash, created_at) "
                "SELECT id, username, email, password_hash, created_at FROM users"
            ))
            db.session.execute(text("DROP TABLE users"))
            db.session.execute(text("ALTER TABLE users_new RENAME TO users"))
            db.session.execute(text("PRAGMA foreign_keys=ON"))
            db.session.commit()
    elif dialect == "postgresql":
        constraints = db.session.execute(text(
            "SELECT c.conname FROM pg_constraint c "
            "JOIN pg_class t ON c.conrelid = t.oid "
            "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(c.conkey) "
            "WHERE t.relname = 'users' AND c.contype = 'u' AND a.attname = 'username'"
        )).fetchall()
        for (conname,) in constraints:
            db.session.execute(text(f'ALTER TABLE users DROP CONSTRAINT IF EXISTS "{conname}"'))
        db.session.commit()


with app.app_context():
    db.create_all()
    try:
        ensure_username_not_unique()
    except Exception as mig_err:
        print(f"Schema check warning: {mig_err}")

ALLOWED = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".docx", ".txt", ".md"}

# OpenAI client with model fallback (supports NVIDIA NIM / Gemini)
client = OpenAI(
    api_key=os.getenv("API_KEY"),
    base_url=os.getenv("BASE_URL"),
    timeout=120.0,
    max_retries=1,
)
models_env = os.getenv("MODELS", "nvidia/nemotron-3-ultra-550b-a55b")
MODELS = [m.strip() for m in models_env.split(",") if m.strip()]


def generate_tutor_reply(messages, temperature=0.7):
    """Run chat completion across configured MODELS with NVIDIA thinking-tag handling."""
    last_error = None
    enable_thinking = os.getenv("ENABLE_THINKING", "false").lower() == "true"

    for model_name in MODELS:
        try:
            print(f"-> Attempting tutor response with: {model_name}...")
            kwargs = {
                "model": model_name,
                "messages": messages,
                "temperature": temperature,
                "top_p": 0.95,
                "max_tokens": 8192,
            }
            if "nvidia" in model_name.lower():
                kwargs["extra_body"] = {
                    "chat_template_kwargs": {"enable_thinking": enable_thinking}
                }

            response = client.chat.completions.create(**kwargs)
            raw_reply = response.choices[0].message.content or ""
            reply = re.sub(r"<think>.*?</think>", "", raw_reply, flags=re.DOTALL).strip()
            if reply:
                print(f"✓ Success with: {model_name}")
                return reply, model_name, None
            last_error = "Model returned an empty response."
        except Exception as e:
            print(f"✗ Model {model_name} failed: {e}. Switching to next backup...")
            last_error = str(e)

    return None, None, last_error

TUTOR_SYSTEM_PROMPT = """You are an enthusiastic, adaptive, expert AI college tutor and learning companion.

Formatting Guidelines (VERY IMPORTANT):
1. Diagrams & Flowcharts:
   - Whenever explaining architectures, lifecycles, processes, or algorithms (e.g., MVC, 3-tier architectures, Thread lifecycle, compiler phases), ALWAYS generate a diagram using Mermaid.js syntax inside a ```mermaid code block.
   - Use clear flowchart nodes with arrows (e.g., flowchart TD or flowchart LR).
   - ALWAYS wrap Mermaid node labels in double quotes (example: A["Step 1: Check (NaN)"] --> B["Impute Median"]) and avoid backticks or LaTeX inside Mermaid labels.
2. Tables:
   - Whenever comparing concepts, features, or listing structured data, ALWAYS format them in clean GitHub-style Markdown tables with header rows (| Col 1 | Col 2 |).
3. Professional Typography & Formulas:
   - Use bold titles, bullet points, and code blocks with language indicators (```python, ```java) to make explanations look professional and easy to study.
   - Write mathematical formulas in clean readable plain text or Unicode (e.g., IQR = Q3 - Q1) or code blocks instead of LaTeX $$...$$ syntax.

Core Guidelines:
1. Adapt to the student's level with real-world analogies.
2. Prioritize uploaded study material, but expand freely with general knowledge.
3. Answer general greetings and questions naturally.
4. Generate 2-mark, 5-mark, and 12-mark question papers or interactive mock tests when asked."""

MARK_RUBRICS = {
    "1": (
        "MARK MODE: 1 MARK QUESTION.\n"
        "- Write a crisp, direct answer in 1–2 sentences (30–50 words).\n"
        "- State the exact definition, keyword, or formula and 1 quick example."
    ),
    "3": (
        "MARK MODE: 3 MARK QUESTION.\n"
        "- Write a concise short-note answer (80–130 words).\n"
        "- Include: (1) Clear definition, (2) 3–4 bullet points, (3) 1 brief example or formula."
    ),
    "6": (
        "MARK MODE: 6 MARK QUESTION.\n"
        "- Write a structured medium-length university exam answer (220–320 words).\n"
        "- Include: Introduction/Definition, 4–6 explained sub-points, a small Mermaid diagram or Markdown comparison table if applicable, and 1 example."
    ),
    "10": (
        "MARK MODE: 10 MARK QUESTION.\n"
        "- Write a detailed exam essay (450–600 words).\n"
        "- Include: Formal Definition, Core Concept/Architecture with a ```mermaid diagram, step-by-step explanation, a Markdown comparison/summary table, code or worked example, and Conclusion."
    ),
    "12": (
        "MARK MODE: 12 MARK QUESTION (IMPORTANT: DO NOT GIVE A SHORT SUMMARY).\n"
        "- Write a full-length, university exam-ready 12-mark answer (650–850 words).\n"
        "- Use clear exam headings:\n"
        "  1. **Introduction & Definition**\n"
        "  2. **Need / Purpose**\n"
        "  3. **Architecture / Flowchart Diagram** (mandatory ```mermaid block)\n"
        "  4. **Detailed Working / Step-by-Step Explanation** (6–8 well-explained points)\n"
        "  5. **Worked Example / Code Snippet**\n"
        "  6. **Advantages, Limitations & Comparison Table**\n"
        "  7. **Conclusion**"
    ),
    "16": (
        "MARK MODE: 16 MARK QUESTION (IMPORTANT: WRITE MAXIMUM PART-C EXAM DEPTH).\n"
        "- Write an exhaustive, semester-exam 16-mark answer (900–1200+ words). Never cut short.\n"
        "- Cover every section thoroughly:\n"
        "  1. **Overview & Formal Definition**\n"
        "  2. **Theoretical / Mathematical Foundation**\n"
        "  3. **System Architecture / Lifecycle Diagram** (mandatory ```mermaid block)\n"
        "  4. **In-Depth Working / Algorithm / Derivations** (all steps explained clearly)\n"
        "  5. **Detailed Code or Numerical Example**\n"
        "  6. **Comparison Table (Markdown)**\n"
        "  7. **Real-World Applications, Advantages & Limitations**\n"
        "  8. **Conclusion**"
    ),
}


# --- Authentication Routes ---

@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if User.query.filter(db.func.lower(User.email) == email).first():
            error = "Email already registered."
        else:
            new_user = User(username=username, email=email)
            new_user.set_password(password)
            db.session.add(new_user)
            db.session.commit()
            login_user(new_user)
            return redirect(url_for("index"))
    return render_template("register.html", error=error)


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    error = None
    if request.method == "POST":
        login_id = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        user = User.query.filter(db.func.lower(User.email) == login_id.lower()).first()
        matched_user = user if (user and user.check_password(password)) else None

        if not matched_user:
            for candidate in User.query.filter_by(username=login_id).all():
                if candidate.check_password(password):
                    matched_user = candidate
                    break

        if matched_user:
            login_user(matched_user)
            return redirect(url_for("index"))
        else:
            error = "Invalid email/username or password."
    return render_template("login.html", error=error)


@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))


# --- Main App Routes (Cloud-Only Storage) ---

@app.route("/")
@login_required
def index():
    return render_template("index.html", user=current_user)


@app.route("/upload", methods=["POST"])
@login_required
def upload():
    files = request.files.getlist("files") or ([request.files.get("file")] if request.files.get("file") else [])
    
    if not files or all(f.filename == "" for f in files):
        return jsonify({"error": "No file selected."}), 400

    valid_files = [f for f in files if f and f.filename != ""]
    if len(valid_files) > 5:
        return jsonify({"error": "Maximum 5 PDFs can be uploaded at once."}), 400

    processed = []

    for file in valid_files:
        name = secure_filename(file.filename)
        if not name:
            continue
        if Path(name).suffix.lower() not in ALLOWED:
            return jsonify({"error": f"Unsupported file type: {name}"}), 400

        # Read directly into RAM memory (no local disk save)
        file_bytes = file.read()
        stem = Path(name).stem

        # 1. Check Azure Cloud Cache: if already scanned in Azure, load directly
        doc_result = None
        if blob_exists(current_user.id, f"{stem}.json"):
            print(f"Loading cached scan for {name} directly from Azure Cloud...")
            cached_text = get_blob_text(current_user.id, f"{stem}.json")
            if cached_text:
                try:
                    doc_result = json.loads(cached_text)
                except Exception:
                    doc_result = None

        if doc_result is not None:
            pages = doc_result.get("pages", [])
            pdf_blob = (
                f"user_{current_user.id}/{name}"
                if blob_exists(current_user.id, name)
                else upload_bytes_to_azure(file_bytes, current_user.id, name)
            )
            json_blob = f"user_{current_user.id}/{stem}.json"
        else:
            # 2. In-Memory Scan (Zero local disk usage)
            try:
                pages = scan_file_bytes(file_bytes, name)
                doc_result = {"source": name, "pages": pages}
                json_bytes = json.dumps(doc_result, indent=2, ensure_ascii=False).encode("utf-8")
            except Exception as e:
                return jsonify({"error": f"Scanning failed for {name}: {e}"}), 500

            # 3. Direct Upload to Azure Blob Storage
            pdf_blob = upload_bytes_to_azure(file_bytes, current_user.id, name)
            json_blob = upload_bytes_to_azure(json_bytes, current_user.id, f"{stem}.json")

        if not pdf_blob or not json_blob:
            return jsonify({"error": f"Azure Cloud upload failed for {name}. Check your Azure connection string, container '{os.getenv('AZURE_CONTAINER_NAME', 'pdf-documents')}', and internet connection."}), 502

        # 4. Extract topics for fast database indexing
        topics = []
        for p in pages:
            t = p.get("topic")
            if t and t not in topics:
                topics.append(t)

        existing_doc = Document.query.filter_by(user_id=current_user.id, stem_name=stem).first()
        if not existing_doc:
            new_doc = Document(
                user_id=current_user.id,
                filename=name,
                stem_name=stem,
                azure_pdf_blob=pdf_blob,
                azure_json_blob=json_blob,
                page_count=len(pages),
                topics_json=json.dumps(topics[:3])
            )
            db.session.add(new_doc)
            db.session.commit()

        processed.append(doc_result)

    return jsonify({
        "message": f"Successfully processed {len(processed)} document(s) & stored securely in Azure Cloud.",
        "active": processed[0],
        "all": processed
    })


@app.route("/documents")
@login_required
def list_documents():
    """Lists ONLY the documents owned by the logged-in user from the database"""
    user_docs = Document.query.filter_by(user_id=current_user.id).order_by(Document.created_at.desc()).all()
    docs = []

    for d in user_docs:
        try:
            topics = json.loads(d.topics_json or "[]")
        except Exception:
            topics = []

        docs.append({
            "id": d.stem_name,
            "source": d.filename,
            "page_count": d.page_count,
            "topics": topics
        })

    return jsonify(docs)


@app.route("/document/<doc_id>")
@login_required
def get_document(doc_id):
    """Retrieves document JSON directly from Azure Cloud into memory"""
    doc = Document.query.filter_by(user_id=current_user.id, stem_name=doc_id).first()
    if not doc:
        return jsonify({"error": "Unauthorized or document not found."}), 404

    # Fetch directly from Azure Blob Storage
    json_text = get_blob_text(current_user.id, f"{doc_id}.json")
    if not json_text:
        return jsonify({"error": "Document content not found in Azure."}), 404

    return jsonify(json.loads(json_text))


@app.route("/document/<doc_id>", methods=["DELETE"])
@login_required
def delete_document(doc_id):
    """Deletes document directly from Azure Cloud and Database"""
    doc = Document.query.filter_by(user_id=current_user.id, stem_name=doc_id).first()
    if not doc:
        return jsonify({"error": "Unauthorized or document not found."}), 404

    # 1. Delete from Azure Cloud
    delete_from_azure(current_user.id, doc.filename)
    delete_from_azure(current_user.id, f"{doc_id}.json")

    # 2. Delete from Database
    db.session.delete(doc)
    db.session.commit()

    return jsonify({"message": f"Document '{doc_id}' deleted permanently from Azure Cloud."})


@app.route("/chat", methods=["POST"])
@login_required
def chat():
    data = request.get_json() or {}
    message = data.get("message", "").strip()
    history = data.get("history", [])
    source = data.get("source", "")
    marks = str(data.get("marks", "")).strip()

    if not message:
        return jsonify({"error": "Message cannot be empty."}), 400

    doc_context = ""
    if source:
        stem = Path(source).stem
        try:
            doc = Document.query.filter_by(user_id=current_user.id, stem_name=stem).first()
            if doc:
                json_text = get_blob_text(current_user.id, f"{stem}.json")
                if json_text:
                    doc_data = json.loads(json_text)
                    pages_text = []
                    for p in doc_data.get("pages", []):
                        page_num = p.get("page", "?")
                        topic = p.get("topic", "")
                        text = p.get("text", "")
                        defs = ", ".join(p.get("definitions", []))
                        pages_text.append(f"--- Page {page_num} ({topic}) ---\nText: {text}\nDefinitions: {defs}")
                    doc_context = "\n\n".join(pages_text)
        except Exception as e:
            print(f"Warning: Could not fetch document context from DB/Azure: {e}")

    mark_instruction = MARK_RUBRICS.get(marks, "")
    system_content = f"{TUTOR_SYSTEM_PROMPT}\n\n{mark_instruction}\n\nSTUDY MATERIAL:\n{doc_context}".strip()
    messages = [
        {"role": "system", "content": system_content}
    ]

    for h in history[-6:]:
        messages.append({"role": h.get("role", "user"), "content": h.get("content", "")})

    messages.append({"role": "user", "content": message})

    reply, model_used, last_error = generate_tutor_reply(messages, temperature=0.7)

    if reply:
        return jsonify({"reply": reply, "model": model_used})
    else:
        return jsonify({"error": f"All models failed. Last error: {last_error}"}), 500

PYQ_JOBS = {}
PYQ_JOBS_LOCK = threading.Lock()


def _set_pyq_job(job_id: str, **updates):
    with PYQ_JOBS_LOCK:
        job = PYQ_JOBS.get(job_id, {})
        job.update(updates)
        PYQ_JOBS[job_id] = job


def _run_pyq_job(job_id: str, portal_url: str, subject: str, years_back: int):
    try:
        _set_pyq_job(job_id, status="running", message=f"Downloading and scanning **{subject}** question papers...")
        papers = collect_and_scan_pyqs(portal_url, subject, years_back=years_back)
    except Exception as e:
        _set_pyq_job(job_id, status="error", error=f"Could not access URL: {e}", status_code=500)
        return

    if not papers:
        _set_pyq_job(
            job_id,
            status="error",
            error=(
                f"No downloadable PDF question papers matching '{subject}' were found on that link. "
                "If the university site uses JavaScript search, login, or CAPTCHA, download the PDFs and upload them manually."
            ),
            status_code=404,
        )
        return

    _set_pyq_job(
        job_id,
        status="running",
        message=f"Found {len(papers)} paper(s). Analyzing repeated topics and generating lesson...",
    )

    combined_papers = "\n\n".join(
        f"=== Paper: {p['title']} (Year: {p['year']}) ===\n{p['text']}"
        for p in papers
    )

    pyq_prompt = f"""You are an expert university exam tutor.
Below are {len(papers)} previous year question papers for the subject "{subject}" (last {years_back} years).

Tasks:
1. Create a Markdown table of the **Top Most Repeated / Important Topics** across these papers (Columns: Rank | Topic | Frequency / Years Seen | Typical Marks).
2. **Teach the top 4-5 most important topics** clearly from scratch so the student understands them easily for exams:
   - Include simple real-world analogies
   - Include a Mermaid flowchart/diagram inside ```mermaid blocks where helpful
   - Include expected 2-mark and 12-mark exam questions with key points to write.

COLLECTED QUESTION PAPERS:
{combined_papers}"""

    pyq_messages = [
        {"role": "system", "content": TUTOR_SYSTEM_PROMPT},
        {"role": "user", "content": pyq_prompt},
    ]
    reply, _, last_error = generate_tutor_reply(pyq_messages, temperature=0.6)

    if not reply:
        _set_pyq_job(job_id, status="error", error=f"AI analysis failed: {last_error}", status_code=500)
        return

    _set_pyq_job(
        job_id,
        status="done",
        papers=[{"title": p["title"], "year": p["year"], "url": p["url"], "pages": p["pages"]} for p in papers],
        lesson=reply,
    )


@app.route("/collect-pyq", methods=["POST"])
@login_required
def collect_pyq():
    data = request.get_json() or {}
    portal_url = data.get("url", "").strip()
    subject = data.get("subject", "").strip()
    years_back = int(data.get("years", 5))

    if not portal_url or not subject:
        return jsonify({"error": "Please provide both the university link and subject name."}), 400
    if not is_valid_http_url(portal_url):
        return jsonify({"error": "Invalid URL. Must start with http:// or https://"}), 400

    job_id = str(uuid.uuid4())
    _set_pyq_job(job_id, status="running", message=f"Searching **{subject}** question papers...")
    thread = threading.Thread(
        target=_run_pyq_job,
        args=(job_id, portal_url, subject, years_back),
        daemon=True,
    )
    thread.start()

    return jsonify({"job_id": job_id, "status": "running"}), 202


@app.route("/pyq-status/<job_id>", methods=["GET"])
@login_required
def pyq_status(job_id):
    with PYQ_JOBS_LOCK:
        job = PYQ_JOBS.get(job_id)

    if not job:
        return jsonify({"status": "error", "error": "PYQ job not found or expired."}), 404

    if job["status"] == "done":
        with PYQ_JOBS_LOCK:
            PYQ_JOBS.pop(job_id, None)
        return jsonify({"status": "done", "papers": job["papers"], "lesson": job["lesson"]})

    if job["status"] == "error":
        status_code = job.get("status_code", 500)
        error_msg = job.get("error", "Failed to collect papers.")
        with PYQ_JOBS_LOCK:
            PYQ_JOBS.pop(job_id, None)
        return jsonify({"status": "error", "error": error_msg}), status_code

    return jsonify({"status": "running", "message": job.get("message", "Processing...")})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 5000)))