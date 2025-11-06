import os
import re
import glob
from datetime import date, datetime, timedelta
from typing import List, Tuple, Optional

import requests
import pandas as pd
import matplotlib.pyplot as plt
from dotenv import load_dotenv, find_dotenv

# Default HTTP headers for provider downloads
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
    "Accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/octet-stream,*/*",
    "Referer": "https://www.ssga.com/",
}


# ===========================================================
# ENV + CONFIG (fits your .env keys and folder names)
# ===========================================================

def _strip_inline_comment(s: Optional[str]) -> Optional[str]:
    """Allow values like 'SPY  # comment' in .env."""
    if s is None:
        return None
    s = s.strip()
    if "#" in s:
        s = s.split("#", 1)[0].strip()
    return s or None

def _parse_ticker_list(s: Optional[str], default: List[str]) -> List[str]:
    if not s:
        return default
    return [t.strip().upper() for t in re.split(r"[,\s]+", s) if t.strip()]

# Load .env and override
load_dotenv(find_dotenv(), override=True)

# Your keys / layout
INDEX_ETF = (_strip_inline_comment(os.getenv("INDEX_ETF")) or "SPY").upper()
HOLDINGS_DIR = _strip_inline_comment(os.getenv("HOLDINGS_DIR")) or "holdings"  # lower-case as in your tree
DATA_DIR = os.getenv("DATA_DIR", "data")

# Prefer AI_TICKERS_SP500; fall back to AI_TICKERS or COMP_TICKERS for convenience
AI_TICKERS = _parse_ticker_list(
    os.getenv("AI_TICKERS_SP500") or os.getenv("AI_TICKERS") or os.getenv("COMP_TICKERS"),
    ["ADBE","BABA","AMZN","AMD","AAPL","GOOGL","IBM","INTC","META","MSFT","NVDA","QCOM","CRM","NOW"],
)

# Base date (ChatGPT moment) – be tolerant to a possible typo HATGPT_MOM
CHATGPT_MOMENT = _strip_inline_comment(os.getenv("CHATGPT_MOMENT") or os.getenv("HATGPT_MOM")) or "2022-11-30"
START_DATE = date.fromisoformat(CHATGPT_MOMENT)
TODAY = date.today()

# Outputs
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(HOLDINGS_DIR, exist_ok=True)
OUT_CSV = os.path.join(DATA_DIR, "sp500_ai_share.csv")
OUT_PNG = f"sp500_ai_share_{datetime.now().strftime('%Y-%m-%d_%H-%M')}.png"


# ===========================================================
# DOWNLOADER (direct provider + Wayback fallback)
# ===========================================================

def _provider_endpoint(etf: str) -> Tuple[str, str]:
    """
    Return (url, extension) for the live provider holdings file.
    Supported: SPY (CSV, SPDR), IVV (XLS, iShares).
    Note: Vanguard (VOO) needs page parsing and is not included here.
    """
    etf = etf.upper()
    if etf == "SPY":
        # SPDR SPY live XLSX (robust and confirmed available)
        return ("https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-spy.xlsx", ".xlsx")
    if etf == "IVV":
        # iShares IVV live XLS (their JSON endpoint varies; this link is stable historically)
        return ("https://www.ishares.com/us/products/239726/ishares-core-sp-500-etf/1467271812596.ajax?fileType=xls", ".xls")
    raise NotImplementedError(f"ETF '{etf}' is not supported for direct download. Use SPY or IVV.")

def _existing_dates(etf: str, folder: str) -> set[date]:
    """Scan 'holdings/' for files like YYYY-MM-DD_ETF.csv|xls and return the set of dates already present."""
    dates: set[date] = set()
    for path in glob.glob(os.path.join(folder, f"*_{etf}.csv")) + glob.glob(os.path.join(folder, f"*_{etf}.xls")) + glob.glob(os.path.join(folder, f"*_{etf}.xlsx")):
        base = os.path.basename(path)
        try:
            dt = datetime.strptime(base.split("_")[0], "%Y-%m-%d").date()
            dates.add(dt)
        except Exception:
            # ignore files not matching the expected pattern
            pass
    return dates

def _month_end_iter(start: date, end: date) -> List[date]:
    """Generate a list of (approx.) month-end dates between start and end (inclusive)."""
    # Snap start to the last day of its month
    d = date(start.year, start.month, 1)
    # move to next month then subtract one day to get month end
    def month_end(y: int, m: int) -> date:
        if m == 12:
            return date(y, 12, 31)
        first_next = date(y, m + 1, 1)
        return first_next - timedelta(days=1)

    out = []
    y, m = d.year, d.month
    while True:
        me = month_end(y, m)
        if me < start:
            # advance to next month
            if m == 12:
                y += 1; m = 1
            else:
                m += 1
            continue
        out.append(me)
        if me >= end:
            break
        if m == 12:
            y += 1; m = 1
        else:
            m += 1
    return out

def _wayback_snapshot_url(base_url: str, snap_date: date) -> Optional[str]:
    """
    Suche um den gewünschten Tag herum (±3 Tage) nach einem verfügbaren Wayback-Snapshot.
    """
    api = "https://archive.org/wayback/available"
    for offset in range(0, 4):  # 0,1,2,3
        for sign in (+1, -1) if offset else (0,):
            d = snap_date + timedelta(days=sign*offset)
            try:
                r = requests.get(api, params={"url": base_url, "timestamp": d.strftime("%Y%m%d")}, timeout=10)
                if r.ok:
                    data = r.json()
                    snap = data.get("archived_snapshots", {}).get("closest", {})
                    if snap and snap.get("available"):
                        return snap.get("url")
            except Exception:
                pass
    return None

def download_holdings_range(etf: str, start: date, end: date, out_dir: str = "holdings") -> List[str]:
    """
    Download holdings files for ETF between start and end:
    - For each month-end date, if file missing locally, try Wayback snapshot.
    - Additionally ensure we have today's live file.
    Returns list of downloaded file paths (newly created).
    """
    os.makedirs(out_dir, exist_ok=True)
    etf = etf.upper()
    base_url, ext = _provider_endpoint(etf)

    downloaded: List[str] = []
    existing = _existing_dates(etf, out_dir)

    # 1) Month-ends via Wayback (historical backfill)
    for dt in _month_end_iter(start, end):
        if dt in existing:
            continue
        snap = _wayback_snapshot_url(base_url, dt)
        if not snap:
            # No snapshot that day; skip silently (we accept sparse history)
            continue
        target = os.path.join(out_dir, f"{dt.isoformat()}_{etf}{ext}")
        try:
            _download_to(target, snap)
            downloaded.append(target)
        except Exception:
            # If this fails, just continue; we'll still have whatever we could fetch
            if os.path.exists(target):
                try:
                    os.remove(target)
                except Exception:
                    pass
            continue

    # 2) Today's live file (keeps archive current)
    today = date.today()
    if today not in existing:
        target = os.path.join(out_dir, f"{today.isoformat()}_{etf}{ext}")
        try:
            _download_to(target, base_url)
            downloaded.append(target)
        except Exception:
            # ignore live failure
            pass

    return downloaded


# ===========================================================
# IO HELPERS (reading holdings to DataFrame)
# ===========================================================

def _norm_header(s: str) -> str:
    """Normalize DataFrame column headers for cross-provider CSVs."""
    s = s.strip().lower()
    s = s.replace("%", "pct")
    return s

def _detect_header_row_xlsx(path: str, sheet: Optional[str] = None, max_scan: int = 60) -> int:
    """
    Scannt die ersten Zeilen (ohne Header) und sucht die echte Kopfzeile,
    die typischerweise 'Ticker'/'Identifier'/'Symbol' UND 'Weight'/'Pct' enthält.
    Gibt den 0-basierten Zeilenindex der Kopfzeile zurück (für header=...).
    """
    peek = pd.read_excel(path, sheet_name=sheet, header=None, nrows=max_scan, engine="openpyxl")
    for ridx in range(len(peek)):
        row = [str(x).strip().lower() for x in list(peek.iloc[ridx].values)]
        if not any(row):  # komplett leer
            continue
        has_ticker = any(any(k in cell for k in ["ticker", "identifier", "symbol"]) for cell in row)
        has_weight = any(("weight" in cell) or ("pct" in cell) for cell in row)
        if has_ticker and has_weight:
            return ridx

    # Fallback: erste nicht-leere Zeile
    for ridx in range(len(peek)):
        row = [str(x).strip() for x in list(peek.iloc[ridx].values)]
        if any(cell for cell in row):
            return ridx
    return 0

def _read_holdings_file(path: str) -> pd.DataFrame:
    """
    Liest CSV/XLS/XLSX. Für SPDR-XLSX erkennt die Funktion automatisch die Kopfzeile
    hinter den Meta-Zeilen und liest ab dort. Normalisiert die Spaltennamen.
    """
    ext = os.path.splitext(path)[1].lower()

    if ext == ".csv":
        df = pd.read_csv(path)
        df.columns = [_norm_header(c) for c in df.columns]
        return df

    if ext in (".xlsx", ".xls"):
        # Blattname robust bestimmen (erstes Sheet reicht hier)
        try:
            xls = pd.ExcelFile(path, engine="openpyxl" if ext == ".xlsx" else None)
            sheet = xls.sheet_names[0]
        except Exception:
            sheet = 0

        hdr_row = _detect_header_row_xlsx(path, sheet=sheet)
        df = pd.read_excel(path, sheet_name=sheet, header=hdr_row, engine="openpyxl" if ext == ".xlsx" else None)

        # Leere Zeilen/Spalten weg, Header normalisieren
        df = df.dropna(how="all")
        df = df.loc[:, df.columns.notna()]
        df.columns = [_norm_header(str(c)) for c in df.columns]

        # Konsolidierte Spaltennamen herstellen
        rename_map = {}

        for cand in ["ticker", "symbol", "security ticker", "holding ticker", "identifier", "isin", "cusip"]:
            if cand in df.columns:
                rename_map[cand] = "symbol"
                break

        for cand in ["weight (%)", "weight pct", "weight", "weighting", "portfolio weight", "weight pct.", "fund weight"]:
            c_norm = _norm_header(cand)
            if c_norm in df.columns:
                rename_map[c_norm] = "weight_pct"
                break

        for cand in ["sector", "gics sector"]:
            if cand in df.columns:
                rename_map[cand] = "sector"
                break

        if rename_map:
            df = df.rename(columns=rename_map)

        # Fallbacks, falls noch nicht umbenannt:
        if "symbol" not in df.columns:
            sym_cand = next((c for c in df.columns if c in ["ticker", "symbol", "identifier", "isin", "cusip"]), None)
            if sym_cand:
                df = df.rename(columns={sym_cand: "symbol"})
        if "weight_pct" not in df.columns:
            wgt_cand = next((c for c in df.columns if "weight" in c or "pct" in c), None)
            if wgt_cand:
                df = df.rename(columns={wgt_cand: "weight_pct"})

        # Werte aufbereiten
        if "symbol" in df.columns:
            df["symbol"] = df["symbol"].astype(str).str.strip().str.upper()

        if "weight_pct" in df.columns:
            # akzeptiert '1.23%' oder 0.0123 etc.
            s = df["weight_pct"].astype(str).str.strip()
            pct_mask = s.str.contains("%")
            w = pd.to_numeric(s.str.replace("%", "", regex=False), errors="coerce")
            if w.notna().any():
                med = w.median(skipna=True)
                if med is not None and med <= 1.0 and (~pct_mask).any():
                    w = w * 100.0
            df["weight_pct"] = w

        return df

    raise ValueError(f"Unsupported file extension: {ext} ({path})")

def _find_cols(df: pd.DataFrame) -> Tuple[str, str, Optional[str]]:
    """
    Map provider-specific columns to a uniform schema.
    Returns (symbol_col, weight_col, sector_col or None).
    """
    symbol_col = next(
        (c for c in df.columns if c in ["ticker", "symbol", "security ticker", "holding ticker", "identifier"]),
        None,
    )
    weight_col = next(
        (c for c in df.columns if "weight" in c or "pct" in c),  # 'weight', 'weight pct', 'weighting', 'weight (%)'
        None,
    )
    sector_col = next((c for c in df.columns if "sector" in c), None)

    if not symbol_col or not weight_col:
        raise ValueError(f"Could not find symbol/weight columns. Headers present: {list(df.columns)}")
    return symbol_col, weight_col, sector_col

def _load_all_holdings(etf: str, holdings_dir: str) -> List[Tuple[date, pd.DataFrame]]:
    """
    Lädt alle Dateien 'YYYY-MM-DD_ETF.csv|xlsx|xls' und liefert (date, df)
    mit Spalten: symbol (str, upper), weight_pct (float, 0..100), sector (optional).
    """
    pattern_csv = os.path.join(holdings_dir, f"*_{etf}.csv")
    pattern_xlsx = os.path.join(holdings_dir, f"*_{etf}.xlsx")
    pattern_xls = os.path.join(holdings_dir, f"*_{etf}.xls")
    paths = sorted(glob.glob(pattern_csv) + glob.glob(pattern_xlsx) + glob.glob(pattern_xls))

    out: List[Tuple[date, pd.DataFrame]] = []
    for path in paths:
        base = os.path.basename(path)
        try:
            dt_str = base.split("_")[0]
            dt = datetime.strptime(dt_str, "%Y-%m-%d").date()
        except Exception:
            raise ValueError(f"Filename must start with YYYY-MM-DD_: {base}")

        df = _read_holdings_file(path)  # -> enthält bereits 'symbol' und 'weight_pct' (0..100)
        if "symbol" not in df.columns or "weight_pct" not in df.columns:
            raise ValueError(f"'symbol'/'weight_pct' fehlen in {path}; Spalten: {list(df.columns)}")

        # Aufräumen
        df = df.dropna(subset=["symbol", "weight_pct"]).copy()
        df["symbol"] = df["symbol"].astype(str).str.upper().str.strip()
        df["weight_pct"] = pd.to_numeric(df["weight_pct"], errors="coerce")

        out.append((dt, df))

    return sorted(out, key=lambda x: x[0])


# ===========================================================
# CORE LOGIC
# ===========================================================

def compute_ai_share_series(etf: str, ai_tickers: List[str], holdings_dir: str) -> pd.DataFrame:
    """
    Für jedes Datum: Summe der Gewichte (in %) der AI-Ticker und Rest.
    Stellt sicher, dass AI+Rest = 100 (leichte Abweichungen werden normiert).
    """
    files = _load_all_holdings(etf, holdings_dir)
    if not files:
        raise FileNotFoundError(
            f"No holdings files found in '{holdings_dir}' for ETF '{etf}'. "
            f"Expected files like YYYY-MM-DD_{etf}.csv/xlsx/xls"
        )

    rows = []
    ai_set = set(t.upper() for t in ai_tickers)

    for dt, df in files:
        total = df["weight_pct"].sum(skipna=True)

        ai_share = df.loc[df["symbol"].isin(ai_set), "weight_pct"].sum(skipna=True)
        rest_share = total - ai_share

        # Robustheit: auf 100% normieren, falls total z.B. 99.8 oder 100.5 ist
        if pd.notna(total) and total > 0:
            scale = 100.0 / total
            ai_share *= scale
            rest_share *= scale
        else:
            # Fallback: wenn total 0/NaN wäre
            ai_share, rest_share = float("nan"), float("nan")

        rows.append({"date": dt, "ai_share_pct": float(ai_share), "rest_share_pct": float(rest_share)})

    ts = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
    return ts

# ===========================================================
# CHART + PERSIST
# ===========================================================

def plot_ai_share(ts: pd.DataFrame, index_etf: str, ai_tickers: List[str], out_png: str) -> None:
    fig = plt.figure(figsize=(10, 5))
    ax = fig.add_subplot(111)

    x = ts["date"]
    ai = ts["ai_share_pct"].astype(float)
    rest = ts["rest_share_pct"].astype(float)

    # gestapelte Flächen
    ax.fill_between(x, 0, ai, alpha=0.6, label=f"AI basket in {index_etf}")
    ax.fill_between(x, ai, ai + rest, alpha=0.4, label="Rest of index")

    ax.set_title(f"AI vs. Rest Share in {index_etf}")
    ax.set_xlabel("Date")
    ax.set_ylabel("Share of index (%)")
    ax.set_ylim(0, 100)
    ax.grid(True, linestyle="--", alpha=0.4)
    ax.legend(loc="best")
    fig.tight_layout()
    fig.savefig(out_png, dpi=140)

def main():
    print(f"🔧 Config: INDEX_ETF={INDEX_ETF}, HOLDINGS_DIR={HOLDINGS_DIR}, CHATGPT_MOMENT={CHATGPT_MOMENT}")
    print(f"🧩 AI_TICKERS (n={len(AI_TICKERS)}): {', '.join(AI_TICKERS[:8])}{'…' if len(AI_TICKERS)>8 else ''}")

    # 1) Ensure holdings present (download backfill + live file)
    new_files = download_holdings_range(INDEX_ETF, START_DATE, TODAY, HOLDINGS_DIR)
    if new_files:
        print(f"⬇️ Downloaded {len(new_files)} file(s):")
        for f in new_files[-5:]:
            print("   •", os.path.basename(f))
    else:
        print("ℹ️ No new holdings to download (all required dates already present or no snapshots found).")

    # 2) Compute time series
    ts = compute_ai_share_series(INDEX_ETF, AI_TICKERS, HOLDINGS_DIR)

    # 3) Persist CSV
    ts.to_csv(OUT_CSV, index=False)
    print(f"💾 Saved time series to {OUT_CSV} (rows={len(ts)})")

    # 4) Chart
    plot_ai_share(ts, INDEX_ETF, AI_TICKERS, OUT_PNG)
    print(f"📊 Saved chart to {OUT_PNG}")

    if not ts.empty:
        first, last = ts.iloc[0], ts.iloc[-1]
        delta = last["ai_share_pct"] - first["ai_share_pct"]
        print(
            f"🧭 Range {first['date']} → {last['date']}: "
            f"{first['ai_share_pct']:.2f}% → {last['ai_share_pct']:.2f}% "
            f"(Δ {delta:+.2f} pp)"
        )

if __name__ == "__main__":
    main()
