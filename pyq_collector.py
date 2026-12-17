import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from scanner import scan_file_bytes

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AcademicStudyBot/1.0"
}


def is_valid_http_url(url: str) -> bool:
    """Only allow http/https URLs for safety."""
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def get_target_years(years_back: int = 5) -> list[str]:
    """Build list of year strings like ['2022', '2023', '2024', '2025', '2026']."""
    current_year = datetime.now().year
    years_back = max(1, min(int(years_back), 10))
    return [str(y) for y in range(current_year - years_back + 1, current_year + 1)]


def matches_subject(text: str, subject: str) -> bool:
    """Check if all main words of the subject appear in the text/URL."""
    words = [w.lower() for w in re.findall(r"[a-zA-Z0-9]+", subject) if len(w) > 1]
    if not words:
        return False
    lowered = text.lower()
    return all(w in lowered for w in words)


def find_pyq_links(base_url: str, subject: str, years_back: int = 5, max_pdfs: int = 5) -> list[dict]:
    """
    Fetch the university webpage, inspect all links + nearby table/list text,
    and return matching PDF links from the last 3-5 years.
    """
    resp = requests.get(base_url, headers=HEADERS, timeout=15)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    target_years = get_target_years(years_back)

    candidates = []
    seen_urls = set()

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        full_url = urljoin(base_url, href)

        if full_url in seen_urls or not is_valid_http_url(full_url):
            continue

        # Look at link text, URL, and surrounding row/list text (useful when link just says "Download")
        parent_block = a.find_parent(["tr", "li", "div", "p"])
        context_text = parent_block.get_text(" ", strip=True) if parent_block else a.get_text(" ", strip=True)
        combined = f"{a.get_text(' ', strip=True)} {href} {context_text}"

        if not matches_subject(combined, subject):
            continue

        matched_year = next((y for y in reversed(target_years) if y in combined), None)
        is_pdf = ".pdf" in full_url.lower()

        if is_pdf:
            seen_urls.add(full_url)
            candidates.append({
                "url": full_url,
                "title": a.get_text(" ", strip=True) or full_url.split("/")[-1],
                "year": matched_year or "Unknown",
                "priority": 1 if matched_year else 2,
            })

    # If no direct PDFs on the first page, check up to 5 subject-matching subpages (1 level deep)
    if not candidates:
        subpages = []
        for a in soup.find_all("a", href=True):
            full_url = urljoin(base_url, a["href"].strip())
            combined = f"{a.get_text(' ', strip=True)} {full_url}"
            if full_url not in seen_urls and is_valid_http_url(full_url) and matches_subject(combined, subject):
                seen_urls.add(full_url)
                subpages.append(full_url)
            if len(subpages) >= 5:
                break

        for sub_url in subpages:
            try:
                sub_resp = requests.get(sub_url, headers=HEADERS, timeout=12)
                sub_soup = BeautifulSoup(sub_resp.text, "html.parser")
                for a in sub_soup.find_all("a", href=True):
                    pdf_url = urljoin(sub_url, a["href"].strip())
                    if ".pdf" in pdf_url.lower() and pdf_url not in seen_urls:
                        seen_urls.add(pdf_url)
                        text_here = f"{a.get_text(' ', strip=True)} {pdf_url}"
                        yr = next((y for y in reversed(target_years) if y in text_here), None)
                        candidates.append({
                            "url": pdf_url,
                            "title": a.get_text(" ", strip=True) or pdf_url.split("/")[-1],
                            "year": yr or "Unknown",
                            "priority": 1 if yr else 2,
                        })
            except Exception:
                continue

    # Put papers with matching recent years first, then limit total count
    candidates.sort(key=lambda item: item["priority"])
    return candidates[:max_pdfs]


from concurrent.futures import ThreadPoolExecutor, as_completed

def _download_and_scan_one(idx: int, item: dict) -> dict | None:
    """Download a single PDF and extract its text."""
    try:
        pdf_resp = requests.get(item["url"], headers=HEADERS, timeout=20)
        pdf_resp.raise_for_status()

        content_type = pdf_resp.headers.get("Content-Type", "").lower()
        if "pdf" not in content_type and not pdf_resp.content.startswith(b"%PDF"):
            return None

        filename = f"PYQ_{idx}_{item['year']}.pdf"
        pages = scan_file_bytes(pdf_resp.content, filename)
        full_text = "\n".join(p.get("text", "") for p in pages if p.get("text"))

        return {
            "title": item["title"],
            "year": item["year"],
            "url": item["url"],
            "pages": len(pages),
            "text": full_text[:12000],  # cap per paper so AI prompt stays within token limits
        }
    except Exception as e:
        print(f"Skipping {item['url']}: {e}")
        return None


def collect_and_scan_pyqs(base_url: str, subject: str, years_back: int = 5) -> list[dict]:
    """Download each matched PDF into memory in parallel and extract text using scanner.py."""
    links = find_pyq_links(base_url, subject, years_back=years_back)
    if not links:
        return []

    collected = []
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {
            executor.submit(_download_and_scan_one, idx, item): idx
            for idx, item in enumerate(links, start=1)
        }
        results_by_idx = {}
        for future in as_completed(futures):
            idx = futures[future]
            res = future.result()
            if res is not None:
                results_by_idx[idx] = res

    for idx in sorted(results_by_idx):
        collected.append(results_by_idx[idx])

    return collected
