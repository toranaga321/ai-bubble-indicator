# edgar_fetcher.py
# Downloader für NPORT-P-Filings (klassische Browse-EDGAR-Suche) + Auswahl von nportex.*,
# gefiltert auf eine Series (z. B. "iShares Core S&P 500 ETF") bis zu einem Enddatum (ChatGPT Moment).
#
# Usage:
#   python edgar_fetcher.py --cik 1100663 --end-date 2022-11-30 --out-dir data/nport_ex/IVV --series-name "iShares Core S&P 500 ETF"
#
# Optional .env:
#   SEC_CIK=1100663
#   END_DATE=2022-11-30
#   OUTPUT_DIR=data/nport_ex/IVV
#   SERIES_NAME=iShares Core S&P 500 ETF
#   USER_AGENT=AI-Bubble-Indicator/1.0 (lars@example.com)
#   REQUESTS_PER_SEC=5
#
# Requirements:
#   pip install requests python-dotenv beautifulsoup4

import argparse
import csv
import hashlib
import os
import sys
import time
import re
from datetime import datetime
from typing import Dict, List, Optional, Iterator, Tuple

import requests
from bs4 import BeautifulSoup

try:
    from dotenv import load_dotenv  # optional
    load_dotenv()
except Exception:
    pass

# ------------- Konfig -------------
DEFAULT_USER_AGENT = os.getenv(
    "USER_AGENT",
    "AI-Bubble-Indicator/1.0 (contact: youremail@example.com)"
)
REQUESTS_PER_SEC = float(os.getenv("REQUESTS_PER_SEC", "5"))
REQUEST_DELAY = max(0.2, 1.0 / REQUESTS_PER_SEC)

SEC_ARCHIVES_HOST = "https://www.sec.gov"
EDGAR_ARCHIVES = f"{SEC_ARCHIVES_HOST}/Archives/edgar/data"
BROWSE_CGI = f"{SEC_ARCHIVES_HOST}/cgi-bin/browse-edgar"

INDEX_CSV = "nport_ex_index.csv"

NPORT_EX_PATTERNS = [
    re.compile(r"(^|_)nportex\.(xml|htm|html)$", re.IGNORECASE),
    re.compile(r"(^|_)nport_ex\.(xml|htm|html)$", re.IGNORECASE),
]

# ------------- Helpers -------------
def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": DEFAULT_USER_AGENT, "Accept-Encoding": "gzip, deflate"})
    adapter = requests.adapters.HTTPAdapter(max_retries=3, pool_connections=10, pool_maxsize=10)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s

def _polite_get(session: requests.Session, url: str, **kw) -> requests.Response:
    resp = session.get(url, timeout=kw.pop("timeout", 30), **kw)
    if resp.status_code == 429:
        time.sleep(2.0)
        resp = session.get(url, timeout=kw.pop("timeout", 30), **kw)
    time.sleep(REQUEST_DELAY)
    resp.raise_for_status()
    return resp

def parse_date(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d")

def sha256_of_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)

def download_file(session: requests.Session, url: str, out_path: str) -> int:
    with session.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        tmp = out_path + ".part"
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 64):
                if chunk:
                    f.write(chunk)
        os.replace(tmp, out_path)
    time.sleep(REQUEST_DELAY)
    return os.path.getsize(out_path)

def write_index_csv(index_path: str, rows: List[Dict]) -> None:
    fieldnames = ["date", "accession", "series_name", "chosen_doc", "url", "local_path", "bytes", "sha256", "status", "note"]
    ensure_dir(os.path.dirname(index_path) or ".")
    with open(index_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow(r)

# ------------- Browse-EDGAR Scraper -------------
def iter_nportp_filings(session: requests.Session, cik: str, end_date_inclusive: str, count: int = 100) -> Iterator[Tuple[str, str, str]]:
    """
    Iteriert über die klassische Browse-EDGAR-Suche und liefert (accession, filing_date, index_url).
    Filter: type=NPORT-P, dateb=end_date_inclusive.
    """
    end_compact = end_date_inclusive.replace("-", "")
    start = 0
    while True:
        params = {
            "action": "getcompany",
            "CIK": cik,
            "type": "NPORT-P",
            "dateb": end_compact,      # to/before date
            "owner": "exclude",
            "count": str(count),
            "start": str(start),
        }
        r = _polite_get(session, BROWSE_CGI, params=params)
        soup = BeautifulSoup(r.text, "html.parser")

        # Tabelle mit Einträgen suchen
        table = soup.find("table", class_="tableFile2")
        if not table:
            break

        rows = table.find_all("tr")
        got_items = 0
        for tr in rows[1:]:
            tds = tr.find_all("td")
            if len(tds) < 4:
                continue
            form_type = tds[0].get_text(strip=True)
            filing_date = tds[3].get_text(strip=True)
            if form_type.upper() not in ("NPORT-P", "NPORT-P/A"):
                continue
            # Link zur Filing-Detailseite (index.htm)
            filing_link = tds[1].find("a")
            if not filing_link or not filing_link.get("href"):
                continue
            href = filing_link.get("href")
            if href.startswith("/"):
                index_url = SEC_ARCHIVES_HOST + href
            else:
                index_url = href
            # accession aus URL ziehen (vor -index.htm)
            m = re.search(r"/(\d{10})(\d{10})(\d{6})/(\d{10}-\d{2}-\d{6})-index\.htm$", index_url)
            accession = m.group(4) if m else index_url.split("/")[-1].replace("-index.htm", "")
            got_items += 1
            yield accession, filing_date, index_url

        if got_items == 0:
            break
        start += count

def parse_series_name_from_index(session: requests.Session, index_url: str) -> Optional[str]:
    """
    Liest die Filing-Indexseite und versucht 'Series Name' zu extrahieren.
    """
    r = _polite_get(session, index_url)
    soup = BeautifulSoup(r.text, "html.parser")

    text = soup.get_text(" ", strip=True)
    # Häufig steht "Series Name: iShares Core S&P 500 ETF"
    m = re.search(r"Series Name:\s*(.+?)\s+(Class|Classes|Series ID|CIK|File Number|Document)", text, re.IGNORECASE)
    if m:
        name = m.group(1).strip()
        # kleine Säuberung
        name = re.sub(r"\s+", " ", name)
        return name

    # Fallback: in Tabellen durchsuchen
    for tr in soup.find_all("tr"):
        t = tr.get_text(" ", strip=True)
        if "Series Name" in t:
            parts = t.split("Series Name", 1)[-1].split()
            if parts:
                return " ".join(parts).strip()
    return None

def list_filing_documents(session: requests.Session, index_url: str, cik: str, accession: str) -> List[Dict]:
    """
    Parst die "Document Format Files" Tabelle und liefert [{'href','desc','name'}].
    """
    r = _polite_get(session, index_url)
    soup = BeautifulSoup(r.text, "html.parser")
    docs: List[Dict] = []

    # Dokumententabelle (alle <table> durchsuchen)
    for table in soup.find_all("table"):
        for a in table.select("a[href]"):
            href = a.get("href", "").strip()
            if not href:
                continue
            # absolut machen
            if href.startswith("/"):
                full = SEC_ARCHIVES_HOST + href
            elif href.startswith("http"):
                full = href
            else:
                base = f"{EDGAR_ARCHIVES}/{int(cik)}/{accession.replace('-', '')}/"
                full = base + href
            tr = a.find_parent("tr")
            desc = tr.get_text(" ", strip=True) if tr else a.get_text(" ", strip=True)
            name = href.split("/")[-1]
            docs.append({"href": full, "desc": desc, "name": name})

    # Dedupe
    uniq, seen = [], set()
    for d in docs:
        k = (d["href"], d["name"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(d)
    return uniq

def pick_nport_ex_document(documents: List[Dict]) -> Optional[Dict]:
    """
    Wählt das NPORT-EX-Dokument; Fallback auf primary_doc.xml.
    """
    for pat in NPORT_EX_PATTERNS:
        for d in documents:
            nm = (d.get("name") or "").lower()
            if pat.search(nm):
                return d
    for d in documents:
        if "NPORT-EX" in (d.get("desc") or "").upper():
            return d
    for d in documents:
        if (d.get("name") or "").lower() == "primary_doc.xml":
            return d
    return None

# ------------- Main -------------
def main():
    parser = argparse.ArgumentParser(description="Download NPORT holdings for a given Series via classic EDGAR browse.")
    parser.add_argument("--cik", type=str, default=os.getenv("SEC_CIK", "1100663"), help="CIK (iShares Trust: 1100663)")
    parser.add_argument("--end-date", type=str, default=os.getenv("END_DATE", ""), help="Inclusive end date YYYY-MM-DD")
    parser.add_argument("--out-dir", type=str, default=os.getenv("OUTPUT_DIR", "data/nport_ex/IVV"), help="Output folder")
    parser.add_argument("--series-name", type=str, default=os.getenv("SERIES_NAME", "iShares Core S&P 500 ETF"), help="Exact Series Name to keep")
    parser.add_argument("--redownload", action="store_true", help="Force re-download even if file exists")
    parser.add_argument("--index-name", type=str, default=INDEX_CSV, help="Index CSV filename")
    args = parser.parse_args()

    if not args.end_date:
        print("ERROR: --end-date (or END_DATE in .env) is required, e.g. 2022-11-30", file=sys.stderr)
        sys.exit(2)

    ensure_dir(args.out_dir)
    session = _session()

    print(f"🧭 Browsing NPORT-P for CIK {args.cik} up to {args.end_date} …")
    candidates = list(iter_nportp_filings(session, args.cik, args.end_date))
    if not candidates:
        print("ℹ️ No NPORT-P candidates returned by browse-edgar.")
        write_index_csv(os.path.join(args.out_dir, args.index_name), [])
        sys.exit(0)

    print(f"📄 Found {len(candidates)} NPORT-P/NPORT-P(A) filings (all series).")
    results: List[Dict] = []
    downloaded = 0
    skipped = 0
    errors = 0

    for i, (accession, filing_date, index_url) in enumerate(candidates, start=1):
        # 1) Series-Name prüfen
        try:
            series_name = parse_series_name_from_index(session, index_url) or ""
        except Exception as e:
            series_name = ""
            print(f"[{i}/{len(candidates)}] ⚠️  Could not parse Series Name: {index_url} -> {e}", file=sys.stderr)

        if args.series_name and series_name and args.series_name.lower() not in series_name.lower():
            # Nicht unsere Serie → überspringen
            print(f"[{i}/{len(candidates)}] 🚫 Skip (other series): {series_name}")
            continue

        # 2) Dokumente auflisten und nportex wählen
        try:
            docs = list_filing_documents(session, index_url, args.cik, accession)
        except Exception as e:
            print(f"[{i}/{len(candidates)}] ⚠️  ERROR reading filing docs for {accession}: {e}", file=sys.stderr)
            docs = []

        pick = pick_nport_ex_document(docs)
        note = ""
        if pick:
            url = pick["href"]
            chosen_name = pick["name"] or "nport.xml"
            if chosen_name.lower() == "primary_doc.xml":
                note = "fallback:primary_doc.xml"
        else:
            # vorsichtiger Fallback: versuche Standardname nportex.xml im Archivpfad
            url = f"{EDGAR_ARCHIVES}/{int(args.cik)}/{accession.replace('-', '')}/nportex.xml"
            chosen_name = "nportex.xml"
            note = "fallback:guess_nportex.xml"

        # 3) Output-Dateiname
        safe_doc = chosen_name.replace("/", "_")
        filename = f"{filing_date}_{accession}_{safe_doc}"
        out_path = os.path.join(args.out_dir, filename)

        rec: Dict[str, Optional[str]] = {
            "date": filing_date,
            "accession": accession,
            "series_name": series_name or "",
            "chosen_doc": chosen_name,
            "url": url,
            "local_path": out_path,
            "bytes": "",
            "sha256": "",
            "status": "",
            "note": note,
        }

        # 4) Resume/Skip
        if os.path.exists(out_path) and not args.redownload:
            try:
                size = os.path.getsize(out_path)
                digest = sha256_of_file(out_path)
                rec["bytes"] = str(size)
                rec["sha256"] = digest
                rec["status"] = "already_present"
                skipped += 1
                print(f"[{i}/{len(candidates)}] ⏭️  Skip (exists): {filename}")
                results.append(rec)
                continue
            except Exception:
                pass

        # 5) Download
        try:
            print(f"[{i}/{len(candidates)}] ⬇️  Downloading: {filename}")
            size = download_file(session, url, out_path)
            digest = sha256_of_file(out_path)
            rec["bytes"] = str(size)
            rec["sha256"] = digest
            rec["status"] = "downloaded"
            downloaded += 1
        except Exception as e:
            rec["status"] = f"error: {e}"
            errors += 1
            print(f"[{i}/{len(candidates)}] ⚠️  ERROR downloading {filename}: {e}", file=sys.stderr)

        results.append(rec)

    index_path = os.path.join(args.out_dir, args.index_name)
    write_index_csv(index_path, results)

    print("\n✅ Done.")
    print(f"   Downloaded: {downloaded}")
    print(f"   Skipped:    {skipped}")
    print(f"   Errors:     {errors}")
    print(f"   Index CSV:  {index_path}")

if __name__ == "__main__":
    main()
