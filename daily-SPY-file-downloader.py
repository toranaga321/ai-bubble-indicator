#!/usr/bin/env python3
"""
Lädt das aktuelle SPY-Holdings-File (XLSX) von SSGA und speichert es als
YYYY-MM-DD_SPY.xlsx in einem Zielordner (default: holdings/).

Optional: --to-csv erzeugt parallel YYYY-MM-DD_SPY.csv.

Nutzbar für tägliche Ausführung (cron/launchd).
"""

import argparse
import datetime as dt
import hashlib
import io
import os
import sys
import time
from pathlib import Path

import requests

SPY_URL = "https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-spy.xlsx"
HEADERS = {
    # unauffälliger Desktop-UA + Referer nötig, sonst liefern manche Edges HTML/403
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
    "Accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/octet-stream,*/*",
    "Referer": "https://www.ssga.com/",
}

def sha256_bytes(b: bytes) -> str:
    h = hashlib.sha256()
    h.update(b)
    return h.hexdigest()

def fetch_spy_xlsx(retries: int = 3, backoff_sec: float = 2.0) -> bytes:
    """Holt die XLSX-Datei mit einfachem Retry und Header-Checks."""
    last_err = None
    for i in range(retries):
        try:
            r = requests.get(SPY_URL, headers=HEADERS, timeout=40)
            r.raise_for_status()
            ctype = (r.headers.get("Content-Type") or "").lower()
            # Wir akzeptieren spreadsheetml oder octet-stream
            if ("spreadsheetml" not in ctype) and ("octet-stream" not in ctype):
                # Minimale HTML-Erkennung, falls wir abgewiesen werden
                if r.text[:200].lstrip().lower().startswith("<!doctype html") or "<html" in r.text[:500].lower():
                    raise RuntimeError(f"Got HTML instead of XLSX (Content-Type={ctype})")
                # Sonst trotzdem versuchen (manche Edges setzen ctype falsch)
            return r.content
        except Exception as e:
            last_err = e
            if i < retries - 1:
                time.sleep(backoff_sec * (2 ** i))
            else:
                raise
    raise last_err  # sollte nie erreicht werden

def save_atomic(path: Path, content: bytes) -> None:
    """Schreibt atomar (erst Temp, dann rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "wb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

def maybe_convert_to_csv(xlsx_bytes: bytes, csv_path: Path) -> None:
    """Konvertiert XLSX → CSV (falls pandas+openpyxl verfügbar)."""
    try:
        import pandas as pd  # type: ignore
        df = pd.read_excel(io.BytesIO(xlsx_bytes), engine="openpyxl")
        # (kein Spaltenmapping hier: wir speichern die Original-Tabelle)
        df.to_csv(csv_path, index=False)
    except ModuleNotFoundError:
        print("ℹ️ CSV-Konvertierung übersprungen (pandas/openpyxl nicht installiert).", file=sys.stderr)
    except Exception as e:
        print(f"⚠️ CSV-Konvertierung fehlgeschlagen: {e}", file=sys.stderr)

def main():
    ap = argparse.ArgumentParser(description="Download current SPY holdings XLSX (SSGA).")
    ap.add_argument("--out-dir", default="holdings", help="Zielordner (default: holdings)")
    ap.add_argument("--date", default=dt.date.today().isoformat(),
                    help="Dateiname-Datum (YYYY-MM-DD), default: heute")
    ap.add_argument("--to-csv", action="store_true", help="zusätzlich eine CSV schreiben")
    ap.add_argument("--overwrite", action="store_true", help="existierende Datei überschreiben")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    run_date = dt.date.fromisoformat(args.date)

    xlsx_path = out_dir / f"{run_date.isoformat()}_SPY.xlsx"
    csv_path = out_dir / f"{run_date.isoformat()}_SPY.csv"

    if xlsx_path.exists() and not args.overwrite:
        print(f"ℹ️ {xlsx_path.name} existiert bereits – nichts zu tun.")
        # Optional: trotzdem CSV erzeugen, falls gewünscht und noch nicht vorhanden
        if args.to_csv and not csv_path.exists():
            try:
                with open(xlsx_path, "rb") as f:
                    maybe_convert_to_csv(f.read(), csv_path)
                print(f"✅ CSV gespeichert: {csv_path}")
            except Exception as e:
                print(f"⚠️ CSV-Erzeugung aus vorhandener XLSX fehlgeschlagen: {e}")
        sys.exit(0)

    print("⬇️ Lade SPY XLSX von SSGA …")
    xlsx_bytes = fetch_spy_xlsx()
    size_kb = len(xlsx_bytes) / 1024.0
    digest = sha256_bytes(xlsx_bytes)[:16]
    print(f"✅ Download ok ({size_kb:.1f} KB, sha256={digest}…)")

    save_atomic(xlsx_path, xlsx_bytes)
    print(f"💾 gespeichert: {xlsx_path}")

    if args.to_csv:
        maybe_convert_to_csv(xlsx_bytes, csv_path)
        if csv_path.exists():
            print(f"📄 CSV gespeichert: {csv_path}")

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"❌ Fehler: {e}", file=sys.stderr)
        sys.exit(1)
