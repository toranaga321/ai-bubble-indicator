# list_ivv_nportex_links.py
# Findet alle IVV-Holdings-Links (nportex.*) bis inkl. Stichtag.
# Usage: /opt/homebrew/bin/python3 list_ivv_nportex_links.py 2022-11-30

import sys, re, time, requests
from datetime import datetime
from bs4 import BeautifulSoup

END_DATE = sys.argv[1] if len(sys.argv) > 1 else "2022-11-30"
CIK = "0001100663"  # iShares Trust
BASE_SUB = f"https://data.sec.gov/submissions/CIK{CIK}.json"
BASE_SUB_DIR = "https://data.sec.gov/submissions/"
SEC_ARCH = "https://www.sec.gov/Archives/edgar/data"
UA = "AI-Bubble-Indicator/1.0 (contact: lars@example.com)"
HDRS = {"User-Agent": UA, "Accept-Encoding": "gzip, deflate"}
END_DT = datetime.strptime(END_DATE, "%Y-%m-%d")

PATTERNS = [
    re.compile(r"(^|_)nportex\.(xml|htm|html)$", re.I),
    re.compile(r"(^|_)nport[_-]?\d+\.htm(l)?$", re.I),
    re.compile(r"(^|_)nport\.xml$", re.I),
]

def polite_get(url, **kw):
    r = requests.get(url, headers=HDRS, timeout=kw.pop("timeout", 30), **kw)
    if r.status_code == 429:
        time.sleep(1.2)
        r = requests.get(url, headers=HDRS, timeout=kw.pop("timeout", 30), **kw)
    r.raise_for_status()
    return r

def normalize_spaces(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()

def is_ivv_series(index_html: str) -> bool:
    txt = normalize_spaces(BeautifulSoup(index_html, "html.parser").get_text(" ", strip=True))
    # robust: akzeptiere Series-ID oder Name (mit/ohne Doppelpunkt, mit &amp; etc.)
    if re.search(r"Series\s*ID[:\s]+S0000000021", txt, re.I):
        return True
    if re.search(r"iShares\s+Core\s+S&P\s+500\s+ETF", txt, re.I):
        return True
    # Fallback: „Core S&P 500 ETF“ ohne iShares
    if re.search(r"Core\s+S&P\s+500\s+ETF", txt, re.I):
        return True
    return False

def pick_holdings_link(index_html: str, cik: str, accession: str) -> str | None:
    soup = BeautifulSoup(index_html, "html.parser")
    docs = []
    for table in soup.find_all("table"):
        for a in table.select("a[href]"):
            href = a.get("href", "").strip()
            if not href:
                continue
            if href.startswith("http"):
                full = href
            elif href.startswith("/"):
                full = "https://www.sec.gov" + href
            else:
                base = f"{SEC_ARCH}/{int(cik)}/{accession.replace('-', '')}/"
                full = base + href
            name = href.split("/")[-1].lower()
            desc = (a.find_parent("tr") or a).get_text(" ", strip=True)
            docs.append((name, full, desc))

    # 1) Dateinamen bevorzugen
    for pat in PATTERNS:
        for name, full, _ in docs:
            if pat.search(name):
                return full
    # 2) Beschreibung enthält NPORT-EX
    for name, full, desc in docs:
        if "NPORT-EX" in (desc or "").upper():
            return full
    return None

def iter_all_filings():
    # 1) "recent"
    sub = polite_get(BASE_SUB).json()
    yield from zip(sub["filings"]["recent"]["form"],
                   sub["filings"]["recent"]["filingDate"],
                   sub["filings"]["recent"]["accessionNumber"])
    # 2) ältere Jahres-JSONs
    for f in sub.get("filings", {}).get("files", []):
        url = BASE_SUB_DIR + f["name"]
        jf = polite_get(url).json()
        for row in jf.get("filings", []):
            yield row.get("form"), row.get("filingDate"), row.get("accessionNumber")

def main():
    rows = []
    for form, fdate, acc in iter_all_filings():
        if not form or not fdate or not acc:
            continue
        if form.upper() not in ("NPORT-P", "NPORT-P/A"):
            continue
        try:
            if datetime.strptime(fdate, "%Y-%m-%d") > END_DT:
                continue
        except Exception:
            continue
        rows.append((fdate, acc))
    rows.sort()

    out = []
    for i, (d, a) in enumerate(rows, 1):
        index_url = f"{SEC_ARCH}/{int(CIK)}/{a.replace('-','')}/{a}-index.htm"
        try:
            idx = polite_get(index_url).text
        except Exception as e:
            print(f"[{i}/{len(rows)}] skip {a} (index fetch error: {e})")
            continue
        if not is_ivv_series(idx):
            continue
        link = pick_holdings_link(idx, CIK, a)
        if link:
            out.append((d, a, link))
            print(f"[{i}/{len(rows)}] ✅ IVV {d} -> {link.split('/')[-1]}")
        else:
            print(f"[{i}/{len(rows)}] ⚠️ IVV {d} but no holdings doc found")

    if not out:
        print("⚠️  Keine IVV-Holdings-Links gefunden (bis inkl. Stichtag).")
        return

    print("\nDATE,ACCESSION,HOLDINGS_URL")
    for d, a, url in out:
        print(f"{d},{a},{url}")

if __name__ == "__main__":
    main()
