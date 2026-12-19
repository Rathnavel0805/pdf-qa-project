# AI Personal Tutor & Cloud PDF Study Workspace

An AI-powered study companion and document Q&A web application built with **Flask**, **Google Gemini API (Chat & Vision)**, **Hybrid OCR + Vision AI**, and **Microsoft Azure Blob Storage**. Students can organize notes into subject folders, scan PDFs/images/DOCX/text files directly in memory, ask questions tailored to university exam mark weightages (`1`, `3`, `6`, `10`, `12`, `16` marks), and collect/analyze previous year university question papers (PYQs).

## Live Demo

- **Web App:** https://ai-pdf-tutor-student-c8exh2aafwbffeau.indiasouthcentral-01.azurewebsites.net/login
---

## Key Features

1. **Multi-User Authentication (`Flask-Login` + `SQLAlchemy`)**
   - Student registration and login stored in SQLite (`instance/tutor.db` by default) or PostgreSQL via `DATABASE_URL`.
   - Enforces **unique email addresses** while allowing multiple accounts to share the same username. Includes `ensure_username_not_unique()` startup migration for existing databases.
   - Supports signing in via **Email or Username**.
   - Per-user document isolation in both the database and Azure Blob Storage (`user_<id>/<filename>`).

2. **Hybrid In-Memory Document Scanner (`scanner.py`)**
   - Processes uploads in RAM (`.pdf`, `.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`, `.docx`, `.txt`, `.md`; up to 5 files / 50 MB max request) with zero temporary local disk storage.
   - **Smart Page Routing (PDFs):** Pages with `> 150` characters of extractable text are parsed locally via **PyMuPDF (`fitz`)**; scanned/handwritten/image-heavy pages (`<= 150` chars) are rendered at `150 DPI` and analyzed concurrently (`MAX_WORKERS = 2`) by Gemini Vision (`VISION_MODELS`, default `gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-4-hydrogen`) to extract text, definitions, formulas, and structured flowchart/diagram steps.
   - **DOCX Support:** Extracts paragraph text via `python-docx` and inspects embedded `word/media/*` images using Vision AI.

3. **Cloud-Only Storage & Caching (`azure_storage.py`)**
   - Stores original uploaded files and scanned `.json` outputs directly in Azure Blob Storage (`user_<user_id>/<filename>` and `user_<user_id>/<stem>.json`).
   - Checks Azure Blob cache before re-scanning previously uploaded stems.
   - Supports permanent deletion of blobs and database records (`DELETE /document/<doc_id>`).

4. **Mark-Specifying Exam Tutor (`app.py` + `templates/index.html`)**
   - **Answer Mark Selector:** Students can select `Normal`, `1 Mark`, `3 Mark`, `6 Mark`, `10 Mark`, `12 Mark`, or `16 Mark` before asking a topic/question.
   - Backend `MARK_RUBRICS` enforce structured university exam depth (short definitions for 1–3 marks, structured medium answers for 6 marks, full exam essays with **Mermaid diagrams**, **Markdown comparison tables**, worked examples/code, and conclusions for 10–16 marks).
   - **AI Fallback Chain:** `generate_tutor_reply()` iterates through comma-separated Gemini `MODELS` (default `gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-4-hydrogen`) and renders Markdown (`marked.js`) + diagrams (`mermaid.js`).

5. **University Previous Year Question Paper (PYQ) Tutor (`pyq_collector.py`)**
   - Given a university portal URL, subject name/code, and lookback window (`3` or `5` years), fetches the page (and up to 5 subject-matching subpages) using `requests` and `BeautifulSoup4`.
   - Downloads up to 5 matching PDF papers directly into memory, extracts text via `scan_file_bytes()`, identifies the most repeated topics in a frequency table, and teaches the top 4–5 important topics with analogies, Mermaid diagrams, and expected 2-mark/12-mark questions.

6. **Organized Workspace & Responsive Desktop/Mobile UI (`templates/index.html`)**
   - **Subject Folders & Q&A Jump Sidebar:** Client-side folders (`localStorage`) group PDFs and PYQ sessions, provide collapsible Q&A previews, and jump straight to the selected question message in chat.
   - **Scanned Text Drawer:** Slide-over drawer displaying page-by-page extracted text, topics, definitions, and diagrams.
   - **Desktop & Mobile Layouts:** Desktop (`> 900px`) shows a persistent left sidebar; mobile (`<= 900px`) switches to a slide-over sidebar drawer (`☰`), `100dvh` viewport height, horizontally scrollable mark pills/tables, and mobile-compatible file picker triggers.

---

## System Architecture

```mermaid
flowchart LR
    U["Student Browser (PC / Mobile)"] --> F["Flask Web App (app.py)"]
    F --> A["Auth & Metadata DB (SQLite / PostgreSQL via models.py)"]
    F --> S["In-Memory Scanner (scanner.py: PyMuPDF + python-docx + Vision AI)"]
    F --> P["PYQ Scraper (pyq_collector.py: requests + BeautifulSoup4)"]
    S --> V["Vision AI Endpoint (VISION_BASE_URL / VISION_MODELS)"]
    F --> T["Tutor LLM Endpoint (BASE_URL / MODELS)"]
    F --> B["Azure Blob Storage (azure_storage.py)"]
```

---

## Tech Stack

| Layer | Technology | Purpose |
| :--- | :--- | :--- |
| Backend Framework | Python 3.12, Flask, Gunicorn | HTTP routing, Jinja2 rendering, WSGI production server |
| Authentication | Flask-Login, Werkzeug | Session management and password hashing |
| Database / ORM | Flask-SQLAlchemy (SQLite / PostgreSQL) | User accounts and document metadata |
| Document Parsing | PyMuPDF (`pymupdf`), `python-docx` | In-memory PDF text/image rendering and DOCX extraction |
| Web Scraping | `requests`, `beautifulsoup4` | Collecting subject-matching PYQ PDFs from university links |
| AI / LLM Client | `openai` SDK (Google Gemini OpenAI-compatible API) | Tutor responses (`MODELS`) and OCR/diagram Vision (`VISION_MODELS`) |
| Cloud Storage | `azure-storage-blob` | User-scoped storage and caching for PDFs and scanned JSON |
| Frontend | HTML5, CSS3, Vanilla JS, Marked.js, Mermaid.js | Responsive chat UI, dark/light themes, Markdown tables, flowcharts |

---

## Project Structure

```text
pdf-qa-project/
├── README.md                # Project documentation
├── app.py                   # Flask app, DB migration, auth, upload, chat, and PYQ routes
├── models.py                # SQLAlchemy User and Document models
├── scanner.py               # In-memory PDF/DOCX/Image scanner with Vision AI fallback
├── azure_storage.py         # Azure Blob Storage upload, download, cache check, delete
├── pyq_collector.py         # University PYQ web scraper and memory PDF text extractor
├── requirements.txt         # Python dependencies
├── .gitignore               # Ignores .env, venv/, .venv/, instance/, __pycache__/
├── templates/
│   ├── index.html           # Main tutor workspace, folder sidebar, mark selector, PYQ modal
│   ├── login.html           # Student login page (Email or Username)
│   └── register.html        # Student registration page (unique Email enforced)
└── .github/
    └── workflows/
        └── main_ai-pdf-tutor-student.yml  # GitHub Actions CI/CD workflow for Azure Web App
```

---

## Database Schema (`models.py`)

### `users` Table
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PRIMARY KEY` | Auto-increment user ID |
| `username` | `String(80)` | `NOT NULL` | Non-unique; shared usernames allowed |
| `email` | `String(120)` | `UNIQUE, NOT NULL` | Normalized lowercase; unique per student |
| `password_hash` | `String(255)` | `NOT NULL` | Hashed via `werkzeug.security` |
| `created_at` | `DateTime` | Default `datetime.utcnow` | Account creation timestamp |

### `documents` Table
| Column | Type | Constraints | Notes |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PRIMARY KEY` | Auto-increment document ID |
| `user_id` | `Integer` | `FOREIGN KEY -> users.id` | Owner reference |
| `filename` | `String(255)` | `NOT NULL` | Sanitized original filename |
| `stem_name` | `String(255)` | `NOT NULL` | Filename without extension (document key) |
| `azure_pdf_blob` | `String(255)` | Nullable | Blob path `user_<id>/<filename>` |
| `azure_json_blob` | `String(255)` | Nullable | Blob path `user_<id>/<stem>.json` |
| `page_count` | `Integer` | Default `0` | Total extracted pages/items |
| `topics_json` | `Text` | Default `"[]"` | JSON array of up to 3 extracted page topics |
| `created_at` | `DateTime` | Default `datetime.utcnow` | Upload timestamp |

---

## Route & API Endpoints (`app.py`)

| Method | Endpoint | Auth Required | Description |
| :--- | :--- | :--- | :--- |
| `GET`, `POST` | `/register` | No | Registers a new student (rejects duplicate email only) |
| `GET`, `POST` | `/login` | No | Authenticates by Email or Username + Password |
| `GET` | `/logout` | Yes | Logs out the current user |
| `GET` | `/` | Yes | Renders the main tutor workspace (`templates/index.html`) |
| `POST` | `/upload` | Yes | Accepts up to 5 files (`files`), checks Azure cache or scans in memory, stores in Azure & DB |
| `GET` | `/documents` | Yes | Lists all scanned documents belonging to `current_user` |
| `GET` | `/document/<doc_id>` | Yes | Fetches scanned JSON pages for `<doc_id>` from Azure Blob Storage |
| `DELETE` | `/document/<doc_id>` | Yes | Deletes the original file and `.json` scan from Azure and removes the DB row |
| `POST` | `/chat` | Yes | Sends `{ message, marks, history, source }` + optional Azure study material to LLM |
| `POST` | `/collect-pyq` | Yes | Scrapes `{ url, subject, years }` for PYQ PDFs and generates a topic lesson |

---

## Local Setup & Running

### 1. Create Virtual Environment & Install Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Configure Environment Variables (`.env`)
Create a `.env` file in the project root (never commit `.env` to Git):

```env
# Flask Security & Database
SECRET_KEY=replace-with-a-long-random-secret
DATABASE_URL=sqlite:///tutor.db

# Tutor Chat LLM (Google Gemini via OpenAI-compatible endpoint)
API_KEY=your-gemini-api-key
BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
MODELS=gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-4-hydrogen

# Vision AI Scanner (defaults to API_KEY / BASE_URL if omitted)
VISION_API_KEY=your-gemini-api-key
VISION_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
VISION_MODELS=gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-4-hydrogen

# Azure Blob Storage
AZURE_STORAGE_CONNECTION_STRING=your-azure-storage-connection-string
AZURE_CONTAINER_NAME=pdf-documents
```

### 3. Start the Application Locally
```powershell
.\.venv\Scripts\python.exe app.py
```
Open `http://127.0.0.1:5000` in your browser.

---

## Azure App Service Deployment

The repository includes a GitHub Actions workflow at `.github/workflows/main_ai-pdf-tutor-student.yml` targeting Python `3.12` on Linux Azure App Service (`ai-pdf-tutor-student`).

1. **Startup Command (Azure Portal → Settings → Configuration):**
   ```bash
   gunicorn app:app --workers 2 --threads 4 --timeout 180
   ```
   *(The `--timeout 180` flag ensures multi-page Vision scans and PYQ downloads do not hit Gunicorn's default 30-second worker timeout.)*
2. **Environment Variables (Azure Portal → Settings → Environment variables):**
   Configure `API_KEY`, `BASE_URL`, `MODELS`, `VISION_API_KEY`, `VISION_BASE_URL`, `VISION_MODELS`, `AZURE_STORAGE_CONNECTION_STRING`, `AZURE_CONTAINER_NAME`, `SECRET_KEY`, and `DATABASE_URL` (recommended: external PostgreSQL for persistent user/document metadata across container restarts).
3. **Deploy via Git Push:**
   Pushing commits to the `main` branch automatically triggers the GitHub Actions build and deployment pipeline to Azure App Service.
