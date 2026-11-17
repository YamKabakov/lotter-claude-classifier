"""
Document handling for FDA 510(k)/De Novo/PMA summaries.

    fetch_fda_pdf("K123456", "out/")   # saves out/K123456.pdf
    pdf_to_txt("out/K123456.pdf", "txt/")   # saves txt/K123456.txt

Independent of any classifier or model: it only turns a submission number into a
PDF and a PDF into text.
"""

import logging, re, shutil, subprocess, time
from pathlib import Path

import requests

log = logging.getLogger(__name__)

BASE = "https://www.accessdata.fda.gov"
HEADERS = {"User-Agent": "Mozilla/5.0 (academic research; GWU EMSE 4572 class project)"}
MIN_CHARS = 200  # below this a document's text is treated as missing
MIN_PAGE_CHARS = 50  # below this a page has no text layer, so OCR it
OCR_DPI = 300
TESSERACT_EXE = r"C:\Program Files\Tesseract-OCR\tesseract.exe"  # default Windows install


def candidate_urls(sub):
    """Likely summary-PDF URLs for a submission number, most likely first."""
    s = sub.strip().upper()
    urls = []
    if s.startswith("K"):
        yy = int(s[1:3])
        folder = "pdf" if (yy >= 90 or yy == 0) else f"pdf{yy}"
        urls.append(f"{BASE}/cdrh_docs/{folder}/{s}.pdf")
        # some years live under a different folder; try the neighbours too
        for alt in ("pdf", f"pdf{yy}", f"pdf{yy:02d}"):
            u = f"{BASE}/cdrh_docs/{alt}/{s}.pdf"
            if u not in urls:
                urls.append(u)
    elif s.startswith("DEN"):
        urls.append(f"{BASE}/cdrh_docs/reviews/{s}.pdf")
    elif s.startswith("P"):
        yy = int(s[1:3])
        folder = "pdf" if yy >= 90 or yy == 0 else f"pdf{yy}"
        urls.append(f"{BASE}/cdrh_docs/{folder}/{s}B.pdf")  # SSED
        urls.append(f"{BASE}/cdrh_docs/{folder}/{s}.pdf")
    return urls


def detail_page_pdf(sess, sub):
    """Fallback: scrape the 510(k) database page and follow its Summary link."""
    from bs4 import BeautifulSoup

    if sub.upper().startswith("DEN"):
        return denovo_page_pdf(sess, sub)
    if not sub.upper().startswith("K"):
        return None
    r = sess.get(f"{BASE}/scripts/cdrh/cfdocs/cfpmn/pmn.cfm?ID={sub}", timeout=30)
    if r.status_code != 200:
        return None
    soup = BeautifulSoup(r.text, "html.parser")
    for a in soup.find_all("a", href=True):
        h = str(a["href"])
        if (
            a.get_text(strip=True).lower() in ("summary", "statement")
            and ".pdf" in h.lower()
        ):
            return h if h.startswith("http") else BASE + h
    return None


def denovo_page_pdf(sess, sub):
    """Fallback for De Novos: the De Novo database page links the decision summary.

    Older De Novos are filed under a 510(k) number (DEN130013 -> reviews/K124067.pdf),
    so the summary isn't at reviews/<DEN number>.pdf.
    """
    from bs4 import BeautifulSoup

    r = sess.get(f"{BASE}/scripts/cdrh/cfdocs/cfpmn/denovo.cfm?ID={sub}", timeout=30)
    if r.status_code != 200:
        return None
    links = [str(a["href"]) for a in BeautifulSoup(r.text, "html.parser").find_all("a", href=True)]
    pdfs = [h for h in links if h.lower().endswith(".pdf")]
    pdfs.sort(key=lambda h: "/reviews/" not in h)  # decision summary first
    if not pdfs:
        return None
    h = pdfs[0].replace("http://", "https://")
    return h if h.startswith("http") else BASE + h


def _download(sess, sub, path):
    """Save the summary PDF to `path`; return True on success."""
    for u in candidate_urls(sub):
        try:
            r = sess.get(u, timeout=40)
        except requests.RequestException:
            continue
        if r.status_code == 200 and r.content[:4] == b"%PDF":
            path.write_bytes(r.content)
            return True
        time.sleep(0.3)
    try:
        u = detail_page_pdf(sess, sub)
        if u:
            r = sess.get(u, timeout=40)
            if r.status_code == 200 and r.content[:4] == b"%PDF":
                path.write_bytes(r.content)
                return True
    except requests.RequestException:
        pass
    return False


def fetch_fda_pdf(submission_number, out_dir) -> None:
    """Save the FDA summary PDF for a submission to out_dir/<submission_number>.pdf.

    An existing PDF is not downloaded again. Raises FileNotFoundError if no PDF
    can be found.
    """
    sub = str(submission_number).strip().upper()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf = out_dir / f"{sub}.pdf"
    if pdf.exists():
        return
    print(f"Downloading PDF for {sub}...")
    sess = requests.Session()
    sess.headers.update(HEADERS)
    if not _download(sess, sub, pdf):
        raise FileNotFoundError(f"no summary PDF found for {sub}")


def _ocr_page(path, page_index):
    """OCR one PDF page with Tesseract (used only when a page has no text layer)."""
    import pymupdf

    # Runs the tesseract program directly rather than through pytesseract, which
    # imports pandas and breaks if pandas can't load.
    exe = shutil.which("tesseract") or (TESSERACT_EXE if Path(TESSERACT_EXE).exists() else None)
    if exe is None:
        raise RuntimeError(
            "Tesseract is not installed (macOS: brew install tesseract; Windows: winget install UB-Mannheim.TesseractOCR)"
        )
    with pymupdf.open(str(path)) as doc:
        png = doc[page_index].get_pixmap(dpi=OCR_DPI).tobytes("png")
    proc = subprocess.run([exe, "stdin", "stdout"], input=png, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Tesseract failed: {proc.stderr.decode(errors='replace')[:300]}")
    return proc.stdout.decode("utf-8", errors="replace")


def _pdf_text(path, max_pages):
    """Embedded text where a page has it, Tesseract OCR for pages that don't."""
    from pypdf import PdfReader

    pages = []
    for i, p in enumerate(PdfReader(str(path)).pages[:max_pages]):
        t = p.extract_text() or ""
        if len(t.strip()) < MIN_PAGE_CHARS:
            print(f"  page {i + 1}: no text layer, running OCR...")
            t = _ocr_page(path, i)
        pages.append(t)
    return re.sub(r"[ \t]+", " ", "\n".join(pages)).strip()


def _portfolio_text(path, max_pages):
    """Text of the PDFs attached inside a PDF portfolio, in file-name order.

    Some summaries are portfolios: the visible page only says "open this PDF
    portfolio in Acrobat" and the summary, IFU and letter are attachments.
    """
    import tempfile

    import pymupdf

    with pymupdf.open(str(path)) as doc:
        parts = [(doc.embfile_info(i)["filename"], doc.embfile_get(i)) for i in range(doc.embfile_count())]
    texts = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, data in sorted(parts):
            if data[:4] != b"%PDF":
                continue
            part = Path(tmp) / f"part{len(texts)}.pdf"
            part.write_bytes(data)
            texts.append(_pdf_text(part, max_pages))
    return "\n".join(texts).strip()


def pdf_to_txt(pdf, out_dir, max_pages=None) -> None:
    """Write out_dir/<pdf name>.txt from a single PDF.

    The PDF is expected to be named <submission_number>.pdf. If it is not there yet
    it is downloaded into its own folder first (see fetch_fda_pdf), so callers
    never need to fetch it themselves; FileNotFoundError if it can't be found.

    Reads every page by default (max_pages=None); pass max_pages to cap it. The
    pilot capped this at 12 pages, which cut 240 of the 1,016 Lotter summaries.

    Uses the PDF's text layer where a page has one and Tesseract OCR as the
    backup. If the .txt already exists (with real content) nothing is done. If no
    text can be extracted even with OCR, a warning is logged and no .txt is
    written, so a later call retries it.
    """
    pdf = Path(pdf)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    txt = out_dir / f"{pdf.stem}.txt"
    if txt.exists() and len(txt.read_text(encoding="utf-8")) >= MIN_CHARS:
        return
    fetch_fda_pdf(pdf.stem, pdf.parent)  # no-op if the PDF already exists
    print(f"Extracting text from {pdf.name}...")
    text = _pdf_text(pdf, max_pages)
    if len(text) < MIN_CHARS:
        text = _portfolio_text(pdf, max_pages) or text
    if len(text) < MIN_CHARS:
        log.warning("%s: no extractable text, even with OCR", pdf.name)
        return
    txt.write_text(text, encoding="utf-8")
