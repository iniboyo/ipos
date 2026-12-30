"""
Scraper: stockanalysis.com/ipos/calendar -> ICS feed berisi IPO NASDAQ.

Cara kerja:
1. Ambil HTML halaman kalender IPO stockanalysis.com
2. Cari tabel yang punya kolom "Symbol" dan "IPO Date"
3. Filter baris yang Exchange == NASDAQ
4. Bangun file .ics (all-day event per IPO) ke docs/ipo_nasdaq.ics

File ICS ini nantinya di-hosting via GitHub Pages dan di-subscribe
langsung ke Apple Calendar / Google Calendar / Outlook.
"""

import os
import sys
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
from io import StringIO

URL = "https://stockanalysis.com/ipos/calendar/"
OUTPUT_PATH = "docs/ipo_nasdaq.ics"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    )
}


def fetch_ipo_table() -> pd.DataFrame | None:
    """Ambil HTML dan cari tabel IPO. Return None kalau tabel tidak ada."""
    resp = requests.get(URL, headers=HEADERS, timeout=20)
    resp.raise_for_status()

    try:
        tables = pd.read_html(StringIO(resp.text))
    except ValueError:
        # pandas: "No tables found" -> halaman tanpa tabel (mis. tidak ada IPO mendatang)
        return None

    for df in tables:
        cols = [str(c).strip() for c in df.columns]
        if "Symbol" in cols and any(c in cols for c in ("IPO Date", "Date")):
            return df

    return None


def clean_rows(df: pd.DataFrame) -> list[dict]:
    date_col = "IPO Date" if "IPO Date" in df.columns else "Date"
    rows = []

    for _, r in df.iterrows():
        exchange = str(r.get("Exchange", "")).strip().upper()
        if exchange != "NASDAQ":
            continue

        try:
            ipo_date = pd.to_datetime(r[date_col], errors="raise").date()
        except Exception:
            # Baris tanggal yang tidak valid (mis. "TBD") dilewati
            continue

        rows.append(
            {
                "date": ipo_date,
                "symbol": str(r.get("Symbol", "")).strip(),
                "name": str(r.get("Company Name", "")).strip(),
                "price_range": str(r.get("Price Range", "")).strip(),
                "shares": str(r.get("Shares Offered", "")).strip(),
                "deal_size": str(r.get("Deal Size", "")).strip(),
            }
        )

    return rows


def escape_ics(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


HEADER = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//IPO Nasdaq Calendar//stockanalysis-scraper//ID",
    "CALSCALE:GREGORIAN",
    "METHOD:PUBLISH",
    "X-WR-CALNAME:IPO NASDAQ Calendar",
    "X-WR-CALDESC:Jadwal IPO NASDAQ, sumber data: stockanalysis.com",
    "X-WR-TIMEZONE:UTC",
    "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
]


def build_event(row: dict, dtstamp: str) -> list[str]:
    dtstart = row["date"].strftime("%Y%m%d")
    dtend = (row["date"] + timedelta(days=1)).strftime("%Y%m%d")
    uid = f"{row['symbol']}-{dtstart}@ipo-nasdaq-calendar"
    summary = f"IPO: {row['symbol']} - {row['name']}"

    desc_parts = []
    if row["price_range"] and row["price_range"] != "nan":
        desc_parts.append(f"Price range: {row['price_range']}")
    if row["shares"] and row["shares"] != "nan":
        desc_parts.append(f"Shares offered: {row['shares']}")
    if row["deal_size"] and row["deal_size"] != "nan":
        desc_parts.append(f"Deal size: {row['deal_size']}")
    desc_parts.append("Source: stockanalysis.com/ipos/calendar")
    description = escape_ics(" | ".join(desc_parts))

    return [
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{dtstamp}",
        f"DTSTART;VALUE=DATE:{dtstart}",
        f"DTEND;VALUE=DATE:{dtend}",
        f"SUMMARY:{escape_ics(summary)}",
        f"DESCRIPTION:{description}",
        "END:VEVENT",
    ]


def load_existing(path: str) -> dict[str, list[str]]:
    """Baca ICS lama -> {uid: baris-baris VEVENT}. Dipakai untuk menyimpan history."""
    if not os.path.exists(path):
        return {}
    events, cur = {}, None
    with open(path, encoding="utf-8") as f:
        for line in f.read().splitlines():
            if line == "BEGIN:VEVENT":
                cur = [line]
            elif cur is not None:
                cur.append(line)
                if line == "END:VEVENT":
                    uid = next((l[4:] for l in cur if l.startswith("UID:")), None)
                    if uid:
                        events[uid] = cur
                    cur = None
    return events


def event_date(lines: list[str]):
    for l in lines:
        if l.startswith("DTSTART"):
            return datetime.strptime(l.split(":")[1], "%Y%m%d").date()
    return None


def without_stamp(lines: list[str]) -> list[str]:
    return [l for l in lines if not l.startswith("DTSTAMP:")]


def merge(existing: dict[str, list[str]], rows: list[dict], today) -> list[list[str]]:
    """
    - Data baru selalu menang (harga/ukuran deal bisa berubah).
    - IPO yang sudah lewat tapi tidak ada lagi di sumber -> DIPERTAHANKAN (history).
    - IPO mendatang yang hilang dari sumber (batal/diundur) -> dibuang.
    - DTSTAMP dipertahankan kalau isi event tidak berubah, supaya tidak
      ada commit sia-sia tiap 6 jam.
    """
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    merged: dict[str, list[str]] = {}

    for row in rows:
        ev = build_event(row, now)
        uid = ev[1][4:]
        old = existing.get(uid)
        if old and without_stamp(old) == without_stamp(ev):
            ev = old
        merged[uid] = ev

    for uid, ev in existing.items():
        d = event_date(ev)
        if uid not in merged and d is not None and d < today:
            merged[uid] = ev

    return sorted(merged.values(), key=lambda ev: (event_date(ev), ev[1]))


def write_ics(events: list[list[str]]) -> str:
    lines = list(HEADER)
    for ev in events:
        lines += ev
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def main() -> None:
    df = fetch_ipo_table()
    if df is None:
        # Jangan gagalkan workflow & jangan timpa file: biarkan history utuh.
        print(
            "::warning::Tabel IPO tidak ditemukan di stockanalysis.com "
            "(mungkin memang tidak ada IPO mendatang, atau struktur situs berubah). "
            "File kalender tidak diubah."
        )
        return

    rows = clean_rows(df)
    today = datetime.now(timezone.utc).date()
    events = merge(load_existing(OUTPUT_PATH), rows, today)

    with open(OUTPUT_PATH, "w", encoding="utf-8", newline="") as f:
        f.write(write_ics(events))

    print(f"OK: {len(rows)} IPO dari sumber, {len(events)} event total ke {OUTPUT_PATH}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"GAGAL: {exc}", file=sys.stderr)
        sys.exit(1)
