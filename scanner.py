import os
import re
import sys
import json
import base64
import zipfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pymupdf as fitz
from docx import Document
from openai import OpenAI
from dotenv import load_dotenv

GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
DEFAULT_GEMINI_VISION_MODELS = "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-4-hydrogen"

load_dotenv(override=True)
client = OpenAI(
    api_key=os.getenv("VISION_API_KEY") or os.getenv("API_KEY"),
    base_url=os.getenv("VISION_BASE_URL") or os.getenv("BASE_URL") or GEMINI_OPENAI_BASE_URL,
    timeout=45.0,
    max_retries=0,
)
models_env = os.getenv("VISION_MODELS") or os.getenv("MODELS") or DEFAULT_GEMINI_VISION_MODELS
MODELS = [m.strip() for m in models_env.split(",") if m.strip()]
MAX_WORKERS = 2  # limit concurrent vision requests to avoid rate-limit errors
MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

SCAN_PROMPT = """You are scanning a page from a student's study material.
The page may contain typed text, handwriting, images, diagrams or flowcharts.

Return ONLY a JSON object with these keys:
{
  "topic": "short topic title of this page",
  "text": "all text on the page, handwriting included, cleaned up and in reading order",
  "definitions": ["term: meaning", ...],
  "formulas": ["formula with a short note on what it means", ...],
  "diagrams": [
    {
      "title": "what the diagram or flowchart shows",
      "type": "flowchart | diagram | table | chart | other",
      "steps": ["1. Start -> ...", "2. If yes -> ...", "3. ..."],
      "description": "plain-language explanation of the whole diagram"
    }
  ],
  "unclear": ["anything you could not read confidently"]
}

Rules:
- For flowcharts, list every box and arrow in order, and write decisions as "If <condition> -> A, otherwise -> B".
- Never guess unreadable handwriting. Put it in "unclear" instead.
- Use empty lists when a section does not apply."""


# ---------- Gemini Vision call (with model fallback) ----------
def ask_vision(image_bytes: bytes, mime: str) -> dict:
    b64 = base64.b64encode(image_bytes).decode()
    last_err = ""
    
    # Try each model in order
    for model_name in MODELS:
        try:
            resp = client.chat.completions.create(
                model=model_name,
                max_tokens=2048,
                temperature=0.2,
                messages=[
                    {"role": "system", "content": SCAN_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Scan this page and return ONLY valid JSON."},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:{mime};base64,{b64}"},
                            },
                        ],
                    },
                ],
            )
            raw = (resp.choices[0].message.content or "").strip()
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.DOTALL).strip()
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
                if match:
                    return json.loads(match.group(0))
                raise
        except Exception as e:
            print(f"Vision model {model_name} failed: {e}")
            last_err = str(e)
            continue
            
    return {"error": last_err, "text": "", "diagrams": []}



import io

# ---------- PDF (In-Memory Processing) ----------
def process_pdf_bytes(pdf_bytes: bytes) -> list:
    # Open directly from memory without saving to disk!
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    jobs = []

    # Pass 1: decide between local digital text vs AI vision
    for i, page in enumerate(doc):
        text = page.get_text().strip()
        
        # If page has more than 150 characters, treat as text (ignores StuDocu logos!)
        if len(text) > 150:
            jobs.append((i + 1, "text", text, None))
        else:
            png = page.get_pixmap(dpi=150).tobytes("png")
            jobs.append((i + 1, "vision", text, png))

    # Pass 2: execute vision in parallel with fallback to text
    def run(job):
        page_no, method, text, png = job
        if method == "text":
            return {"page": page_no, "method": "text", "text": text, "diagrams": []}
        
        data = ask_vision(png, "image/png")
        data["page"] = page_no
        data["method"] = "vision"
        
        if data.get("error") and text:
            data["text"] = text
            data["fallback"] = True
        return data

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        results = list(ex.map(run, jobs))

    print(f"  {len(results)} pages processed, {sum(r['method'] == 'vision' for r in results)} sent to vision")
    return results


# ---------- DOCX (In-Memory) ----------
def process_docx_bytes(docx_bytes: bytes) -> list:
    stream = io.BytesIO(docx_bytes)
    results = []
    doc = Document(stream)
    text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    results.append({"page": 1, "method": "text", "text": text, "diagrams": []})

    with zipfile.ZipFile(stream) as z:
        media = [n for n in z.namelist() if n.startswith("word/media/") and Path(n).suffix.lower() in MIME]
        for n, name in enumerate(media, start=1):
            data = ask_vision(z.read(name), MIME[Path(name).suffix.lower()])
            data["page"] = f"image-{n}"
            data["method"] = "vision"
            results.append(data)
    return results


# ---------- In-Memory Router ----------
def scan_file_bytes(file_bytes: bytes, filename: str) -> list:
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return process_pdf_bytes(file_bytes)
    if ext in MIME:
        data = ask_vision(file_bytes, MIME[ext])
        data["page"] = 1
        data["method"] = "vision"
        return [data]
    if ext == ".docx":
        return process_docx_bytes(file_bytes)
    if ext in (".txt", ".md"):
        text = file_bytes.decode("utf-8", errors="ignore")
        return [{"page": 1, "method": "text", "text": text, "diagrams": []}]
    return []


# Kept for backward compatibility with CLI
def scan_file(path: Path) -> list:
    return scan_file_bytes(path.read_bytes(), path.name)