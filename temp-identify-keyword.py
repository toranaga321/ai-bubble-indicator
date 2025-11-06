import os
from pathlib import Path

SEARCH_TERM = "iShares Core S&P 500 ETF"

def main():
    root = Path("data/nport_ex/IVV")  # ggf. Pfad anpassen
    matches = []

    print(f"🔍 Searching for '{SEARCH_TERM}' in {root.resolve()} …\n")

    count = 0
    for p in sorted(root.rglob("*.*")):
        if p.suffix.lower() not in (".xml", ".htm", ".html"):
            continue
        count += 1
        print(f"[{count:04}] checking: {p.name}")
        try:
            text = p.read_text(errors="ignore")
        except Exception as e:
            print(f"   ⚠️  Error reading {p.name}: {e}")
            continue
        if SEARCH_TERM.lower() in text.lower():
            print(f"   ✅ FOUND in {p.name}")
            matches.append(p)

    print(f"\n📄 Scanned {count} files in total.\n")

    if not matches:
        print("⚠️  No files found containing the search term.")
    else:
        print(f"✅ Found {len(matches)} matching files:\n")
        for m in matches:
            print("  ", m)
        out = Path("ivv_files_found.txt")
        out.write_text("\n".join(str(x) for x in matches))
        print(f"\n📝 List written to: {out.resolve()}")

if __name__ == "__main__":
    main()
