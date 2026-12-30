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
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import pandas as pd
from io import StringIO

URL = "https://stockanalysis.com/ipos/calendar/"
OUTPUT_PATH = "docs/ipo_nasdaq.ics"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    )
}


def parse_calendar(html: str) -> pd.DataFrame | None:
    """Return all compatible tables; [] is valid only for a recognized empty page."""
    # Stock Analysis explicitly shows these messages on weeks without listings.
    # Use lxml alone: pandas' fallback HTML parser can fail on table-free pages.
    try:
        tables = pd.read_html(StringIO(html), flavor="lxml")
    except ValueError:
        tables = []
    matched = []
    for df in tables:
        df.columns = [str(c).strip() for c in df.columns]
        if {"Symbol", "Exchange"}.issubset(df.columns) and (
            "IPO Date" in df.columns or "Date" in df.columns
        ):
            matched.append(df.rename(columns={"Date": "IPO Date"}))
    if matched:
        return pd.concat(matched, ignore_index=True)
    if all(message in html for message in (
        "There are no upcoming IPOs remaining for this week",
        "There are no IPOs scheduled for next week",
        "No IPOs have been scheduled after next week",
    )):
        return pd.DataFrame(columns=["IPO Date", "Symbol", "Exchange"])
    return None


def fetch_ipo_table() -> pd.DataFrame | None:
    """Retry transient source errors; never replace the feed with an error page."""
    for attempt in range(3):
        try:
            with urlopen(Request(URL, headers=HEADERS), timeout=25) as resp:
                html = resp.read().decode(resp.headers.get_content_charset() or "utf-8")
            return parse_calendar(html)
        except (HTTPError, URLError, TimeoutError) as exc:
            print(f"::warning::Source request {attempt + 1}: {exc}")
            if isinstance(exc, HTTPError) and exc.code not in (408, 429, 500, 502, 503, 504):
                break
            if attempt < 2:
                time.sleep(2 ** (attempt + 1))
    return None


def clean_rows(df: pd.DataFrame) -> list[dict]:
    date_col = "IPO Date" if "IPO Date" in df.columns else "Date"
    rows = []

    for _, r in df.iterrows():
        exchange = str(r.get("Exchange", "")).strip().upper()
        if not re.fullmatch(r"NASDAQ(?:\s+(?:GLOBAL SELECT|GLOBAL|CAPITAL)(?:\s+MARKET)?)?", exchange):
            continue

        symbol = str(r.get("Symbol", "")).strip().upper()
        if not symbol or symbol in {"NAN", "TBD", "N/A", "-"}:
            continue
        try:
            parsed = pd.to_datetime(r[date_col], errors="coerce")
            if pd.isna(parsed):
                continue
            ipo_date = parsed.date()
        except (ValueError, TypeError, OverflowError):
            # Baris tanggal yang tidak valid (mis. "TBD") dilewati
            continue

        rows.append(
            {
                "date": ipo_date,
                "symbol": symbol,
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


def build_event(row: dict, dtstamp: str, uid: str | None = None) -> list[str]:
    dtstart = row["date"].strftime("%Y%m%d")
    dtend = (row["date"] + timedelta(days=1)).strftime("%Y%m%d")
    uid = uid or f"{row['symbol']}-{dtstart}@ipo-nasdaq-calendar"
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


def event_property(lines: list[str], key: str) -> str:
    for line in lines:
        if line.split(":", 1)[0].split(";", 1)[0] == key:
            return line.split(":", 1)[1]
    return ""


def event_date(lines: list[str]):
    return datetime.strptime(event_property(lines, "DTSTART"), "%Y%m%d").date()


def parse_ics(content: str) -> dict[str, list[str]]:
    lines = []
    for line in content.splitlines():
        if line.startswith((" ", "\t")) and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    if not lines or lines[0] != "BEGIN:VCALENDAR" or lines[-1] != "END:VCALENDAR":
        raise ValueError("Existing calendar is incomplete; refusing to overwrite it")
    events, cur = {}, None
    for line in lines[1:-1]:
        if line == "BEGIN:VEVENT":
            if cur is not None:
                raise ValueError("Nested VEVENT")
            cur = [line]
        elif cur is not None:
            cur.append(line)
            if line == "END:VEVENT":
                uid = event_property(cur, "UID")
                if not uid or uid in events:
                    raise ValueError("Missing or duplicate UID in existing calendar")
                event_date(cur)
                events[uid] = cur
                cur = None
    if cur is not None:
        raise ValueError("Unterminated VEVENT")
    return events


def load_existing(path: str) -> dict[str, list[str]]:
    if not os.path.exists(path):
        return {}
    return parse_ics(Path(path).read_text(encoding="utf-8"))


def identity(lines: list[str]) -> str:
    # Symbol + company name avoids incorrectly merging different issuers
    # if a ticker is reused.
    return event_property(lines, "SUMMARY").casefold().strip()


def without_stamp(lines: list[str]) -> list[str]:
    return [l for l in lines if not l.startswith(("DTSTAMP:", "SEQUENCE:"))]


def merge(existing: dict[str, list[str]], rows: list[dict], today) -> list[list[str]]:
    """Preserve events through IPO day (New York time); update upcoming dates in place."""
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    merged = {uid: ev for uid, ev in existing.items() if event_date(ev) <= today}
    claimed = set()
    seen = set()
    candidates = sorted(rows, key=lambda row: (row["date"], row["symbol"]))
    for row in candidates:
        ev = build_event(row, now)
        key = (identity(ev), row["date"])
        if key in seen:
            continue
        seen.add(key)
        same_date = [u for u, old in existing.items() if u not in claimed
                     and identity(old) == identity(ev) and event_date(old) == row["date"]]
        default_uid = event_property(ev, "UID")
        upcoming = [u for u, old in existing.items() if u not in claimed
                    and identity(old) == identity(ev) and event_date(old) >= today]
        uid = same_date[0] if same_date else (upcoming[0] if len(upcoming) == 1 else default_uid)
        ev = build_event(row, now, uid)
        old = existing.get(uid) or merged.get(uid)
        if old and without_stamp(old) == without_stamp(ev):
            ev = old
        elif old:
            sequence = int(event_property(old, "SEQUENCE") or "0") + 1
            ev.insert(-1, f"SEQUENCE:{sequence}")
        merged[uid] = ev
        claimed.add(uid)
    return sorted(merged.values(), key=lambda ev: (event_date(ev), event_property(ev, "UID")))


def fold_line(line: str) -> str:
    parts, part = [], ""
    for ch in line:
        if len((part + ch).encode("utf-8")) > 75:
            parts.append(part)
            part = " " + ch
        else:
            part += ch
    parts.append(part)
    return "\r\n".join(parts)


def write_ics(events: list[list[str]]) -> str:
    lines = list(HEADER)
    for ev in events:
        lines += ev
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold_line(line) for line in lines) + "\r\n"


def save_feed(path: str, events: list[list[str]]) -> bool:
    target = Path(path)
    content = write_ics(events).encode("utf-8")
    parse_ics(content.decode("utf-8"))
    if target.exists() and target.read_bytes() == content:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".ipo-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return True


def main() -> None:
    df = fetch_ipo_table()
    if df is None:
        print("::warning::Source unavailable or table schema unrecognized; calendar unchanged.")
        return
    rows = clean_rows(df)
    if not df.empty and not rows:
        # Do not confuse invalid dates/exchange schema with an empty schedule.
        print("::warning::No usable NASDAQ rows; calendar unchanged.")
        return
    today = datetime.now(ZoneInfo("America/New_York")).date()
    events = merge(load_existing(OUTPUT_PATH), rows, today)
    changed = save_feed(OUTPUT_PATH, events)
    print(f"OK: {len(rows)} source IPOs, {len(events)} total events; changed={changed}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"GAGAL: {exc}", file=sys.stderr)
        sys.exit(1)
