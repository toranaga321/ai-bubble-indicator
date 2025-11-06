#!/usr/bin/env python3
# nport_parser.py  — tolerant XML/HTML parser for NPORT-P/NPORT-EX
# Usage:
#   /opt/homebrew/bin/python3 nport_parser.py \
#       --input-dir data/nport_ex/IVV_only \
#       --series-name "iShares Core S&P 500 ETF" \
#       --out holdings_ivv.csv

import argparse, csv, re
from pathlib import Path

# --- deps: lxml + bs4 recommended ---
try:
    from lxml import etree
except Exception:
    etree = None
from bs4 import BeautifulSoup

def args():
    p = argparse.ArgumentParser()
    p.add_argument("--input-dir", required=True)
    p.add_argument("--series-name", default="")
    p.add_argument("--out", required=True)
    return p.parse_args()

def text_of(node, tag):
    """XPath local-name() finder for child text"""
    try:
        hit = node.xpath(f".//*[local-name()='{tag}']/text()")
        return hit[0].strip() if hit else ""
    except Exception:
        return ""

def parse_xml_lxml(path: Path):
    """Try strict -> recover. Returns (series_name, holdings:list[dict]) or (None,[])."""
    if etree is None:
        return None, []
    parser = etree.XMLParser(recover=True, huge_tree=True)
    try:
        root = etree.parse(str(path), parser=parser).getroot()
    except Exception:
        return None, []

    # series
    series_name = ""
    try:
        s = root.xpath("//*[local-name()='seriesName']/text()")
        if s: series_name = s[0].strip()
    except Exception:
        pass

    # holdings blocks: invstOrSec OR investment
    holdings_nodes = []
    try:
        holdings_nodes += root.xpath("//*[local-name()='invstOrSec']")
        holdings_nodes += root.xpath("//*[local-name()='investment']")
    except Exception:
        pass

    rows = []
    for inv in holdings_nodes:
        name   = text_of(inv, "name") or text_of(inv, "issuerName") or text_of(inv, "title")
        cusip  = text_of(inv, "cusip") or text_of(inv, "identifier") or text_of(inv, "isin") or text_of(inv, "ticker")
        value  = text_of(inv, "valueUSD") or text_of(inv, "value") or text_of(inv, "usdVal")
        pct    = text_of(inv, "pctVal") or text_of(inv, "percentValue") or text_of(inv, "pctOfNetAssets")
        if name or cusip or value or pct:
            rows.append({"holding_name": name, "cusip": cusip, "valueUSD": value, "pctVal": pct})
    return series_name, rows

def parse_html_fallback(path: Path):
    """Very forgiving HTML table scraper for NPORT pages."""
    try:
        txt = path.read_text(errors="ignore")
    except Exception:
        return None, []
    soup = BeautifulSoup(txt, "lxml")  # tolerant
    plain = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))

    # try get series name
    series_name = ""
    m = re.search(r"Series Name[:\s]+(.+?)(Class|Series ID|Date|File|CIK)", plain, flags=re.I)
    if m:
        series_name = m.group(1).strip()

    # find the holdings table(s)
    # headers like: Name of issuer | CUSIP | Value—USD | % of net assets
    rows = []
    for table in soup.find_all("table"):
        head = " ".join(th.get_text(" ", strip=True) for th in table.find_all("th"))
        if re.search(r"(Name of issuer|Issuer|Security Name)", head, re.I) and \
           re.search(r"(CUSIP|Identifier|ISIN|Ticker)", head, re.I):
            for tr in table.find_all("tr"):
                tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if len(tds) < 3: 
                    continue
                # heuristic mapping
                name  = tds[0]
                ids   = tds[1]
                val   = next((x for x in tds if re.search(r"\$|USD|,|\d", x)), "")
                pct   = next((x for x in tds if re.search(r"%", x)), "")
                if name:
                    rows.append({"holding_name": name, "cusip": ids, "valueUSD": val, "pctVal": pct})
    return series_name or None, rows

def main():
    a = args()
    files = [p for p in Path(a.input_dir).glob("*") if p.suffix.lower() in (".xml", ".htm", ".html")]
    files.sort()
    out_rows = []

    print(f"🔍 Parsing {len(files)} files from {a.input_dir}")
    for i, f in enumerate(files, 1):
        series, rows = parse_xml_lxml(f)
        if not rows:
            # try HTML fallback (for those nasty “XML” files that are actually HTML)
            s2, r2 = parse_html_fallback(f)
            if r2:
                series = s2 or series
                rows = r2
        # filter by target series if provided
        if a.series_name and series and a.series_name.lower() not in series.lower():
            print(f"[{i}/{len(files)}] ⚪ skip {f.name} (series={series})")
            continue
        if rows:
            print(f"[{i}/{len(files)}] ✅ {f.name} → {len(rows)} holdings (series='{series or 'unknown'}')")
            for r in rows:
                out_rows.append([f.name, series or "", r["holding_name"], r["cusip"], r["valueUSD"], r["pctVal"]])
        else:
            print(f"[{i}/{len(files)}] ⚪ skip {f.name} (no holdings parsed)")

    if not out_rows:
        print("⚠️ No holdings extracted.")
        return

    with open(a.out, "w", newline="", encoding="utf-8") as fp:
        w = csv.writer(fp)
        w.writerow(["file", "series_name", "holding_name", "cusip", "valueUSD", "pctVal"])
        w.writerows(out_rows)
    print(f"✅ Done. Extracted {len(out_rows)} rows → {a.out}")

if __name__ == "__main__":
    main()
