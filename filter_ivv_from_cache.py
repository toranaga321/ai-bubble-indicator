# filter_ivv_from_cache.py
# Findet in einem bestehenden Download-Ordner alle N-PORT Files, die IVV (SeriesId S000004310)
# oder seriesName "iShares Core S&P 500 ETF" enthalten. Schreibt ein Manifest und
# kann die Treffer in einen Zielordner kopieren. Optional: Nicht-Treffer löschen.
#
# Usage:
#   /opt/homebrew/bin/python3 filter_ivv_from_cache.py \
#     --input-dir data/nport_ex/IVV \
#     --out-manifest ivv_manifest.csv \
#     --copy-matches-to data/nport_ex/IVV_only
#   # Vorsicht! Löschen nur, wenn du sicher bist:
#   # --delete-non-matches

import argparse, csv, re, shutil
from pathlib import Path
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup

IVV_SERIES_ID = "S000004310"
IVV_NAME_RE = re.compile(r"iShares\s+Core\s+S&?P\s+500\s+ETF", re.I)

def read_text(p: Path) -> str:
    try:
        return p.read_text(errors="ignore")
    except Exception:
        return ""

def scan_xml(p: Path):
    try:
        root = ET.parse(p).getroot()
    except Exception:
        return None
    def find(tag):
        for el in root.findall(f".//*[local-name()='{tag}']"):
            t = (el.text or "").strip()
            if t: return t
        return ""
    series_id   = find("seriesId")
    series_name = find("seriesName")
    rep_date    = find("repPdEnd") or find("repPdDate")
    inv_count   = len(root.findall(".//*[local-name()='invstOrSec']"))
    return dict(series_id=series_id, series_name=series_name, rep_date=rep_date, inv_count=inv_count)

def scan_html(p: Path):
    txt = read_text(p)
    soup = BeautifulSoup(txt, "html.parser")
    plain = soup.get_text(" ", strip=True)
    # grobe Erkennung
    series_id = ""
    m = re.search(r"Series\s*ID[:\s]+([A-Z0-9]+)", plain, re.I)
    if m: series_id = m.group(1).strip()
    series_name = ""
    m2 = re.search(r"Series\s*Name[:\s]+(.+?)(Class|Series ID|Date|File|CIK)", plain, re.I|re.S)
    if m2: series_name = re.sub(r"\s+"," ", m2.group(1)).strip()
    rep_date = ""
    r3 = re.search(r"(Reporting period end|Date as of which information is reported)[:\s]+([0-9]{4}-[0-9]{2}-[0-9]{2})", plain, re.I)
    if r3: rep_date = r3.group(2)
    # einfache Holdings-Zeilen-Zählung: Tabellenzeilen mit Zahlen
    inv_count = 0
    for table in soup.find_all("table"):
        for tr in table.find_all("tr"):
            t = tr.get_text(" ", strip=True)
            if re.search(r"\d", t) and len(tr.find_all("td")) >= 2:
                inv_count += 1
    return dict(series_id=series_id, series_name=series_name, rep_date=rep_date, inv_count=inv_count)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input-dir", required=True)
    ap.add_argument("--out-manifest", default="ivv_manifest.csv")
    ap.add_argument("--copy-matches-to")
    ap.add_argument("--delete-non-matches", action="store_true")
    args = ap.parse_args()

    root = Path(args.input_dir)
    files = sorted([p for p in root.glob("*.*") if p.suffix.lower() in (".xml",".htm",".html")])
    out_rows = []
    match_count = 0

    for p in files:
        info = None
        if p.suffix.lower() == ".xml":
            info = scan_xml(p)
        else:
            info = scan_html(p)
        if info is None:
            out_rows.append({"file": p.name, "series_id": "", "series_name": "", "rep_date": "", "inv_count": 0, "is_ivv": 0})
            continue
        series_id = info["series_id"]
        series_name = info["series_name"]
        rep_date = info["rep_date"]
        inv_count = info["inv_count"]

        is_ivv = 0
        if series_id.upper() == IVV_SERIES_ID:
            is_ivv = 1
        elif IVV_NAME_RE.search(series_name):
            is_ivv = 1

        out_rows.append({
            "file": p.name,
            "series_id": series_id,
            "series_name": series_name,
            "rep_date": rep_date,
            "inv_count": inv_count,
            "is_ivv": is_ivv
        })

        # Kopieren/Löschen je nach Flag
        if is_ivv and args.copy_matches_to:
            dst_dir = Path(args.copy_matches_to); dst_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst_dir / p.name)
            match_count += 1

    # Manifest schreiben
    with open(args.out_manifest, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["file","series_id","series_name","rep_date","inv_count","is_ivv"])
        w.writeheader(); w.writerows(out_rows)

    print(f"✅ Manifest: {args.out_manifest}  (Rows: {len(out_rows)}, IVV-Matches: {sum(r['is_ivv'] for r in out_rows)})")

    if args.delete_non_matches:
        keep = {r["file"] for r in out_rows if r["is_ivv"]}
        deleted = 0
        for p in files:
            if p.name not in keep:
                p.unlink(missing_ok=True)
                deleted += 1
        print(f"🧹 Deleted non-matches: {deleted}")

if __name__ == "__main__":
    main()
