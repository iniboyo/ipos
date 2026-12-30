"""Independent IDX subscription using the public e-IPO dataset on Kaggle.

Only listing dates are calendar events; offer dates and price are descriptions.
The source is a third-party snapshot, not a live official exchange feed.
"""
import csv
import io
import json
import os
import re
import tempfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from scrape import escape_ics, event_property, event_date, fold_line, parse_ics

SOURCE = "https://www.kaggle.com/datasets/fahmirk/e-ipo-realtime-data"
API = "https://www.kaggle.com/api/v1/datasets/"
DATASET = "fahmirk/e-ipo-realtime-data"
OUTPUT = Path("docs/ipo_idx.ics")
STATUS_FILE = Path("docs/ipo_idx_status.json")
HEADER = [
    "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//IPO IDX Calendar//e-IPO snapshot//ID",
    "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "X-WR-CALNAME:IPO Indonesia (BEI)",
    "X-WR-TIMEZONE:Asia/Jakarta", "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
]
COLUMNS = {"IPO Status", "Ticker Code", "Company Name", "Listing Date", "Final Price (Rp)",
           "Opening of Offering Period", "Closing of Offering Period"}


def request(url):
    # Public documented Kaggle dataset API, no authentication or challenge bypass.
    with urlopen(Request(url, headers={"User-Agent": "IPOCalendar/1.0"}), timeout=40) as response:
        return response.read()


def source_snapshot():
    metadata = json.loads(request(API + "list/" + DATASET))
    files = [f for f in metadata["datasetFiles"] if f["name"] == "e-IPO Data.csv"]
    if len(files) != 1:
        raise ValueError("Expected dataset file not found")
    updated = date.fromisoformat(files[0]["creationDate"][:10])
    body = request(API + "download/" + DATASET + "/e-IPO%20Data.csv")
    return updated, body.decode("utf-8-sig")


def parse_rows(content):
    reader = csv.DictReader(io.StringIO(content))
    if not COLUMNS.issubset(reader.fieldnames or []):
        raise ValueError("Missing expected IPO dataset columns")
    rows = {}
    cancelled = set()
    for row in reader:
        symbol = (row["Ticker Code"] or "").strip().upper()
        name = (row["Company Name"] or "").strip()
        status = (row["IPO Status"] or "").strip()
        if not re.fullmatch(r"[A-Z0-9]{3,5}", symbol) or not name:
            continue
        if status.casefold() in {"canceled", "cancelled", "withdrawn", "batal"}:
            cancelled.add(symbol)
            continue
        if not row["Listing Date"]:
            continue
        listing = date.fromisoformat(row["Listing Date"].strip())
        if symbol in rows:
            raise ValueError(f"Duplicate IPO ticker in dataset: {symbol}")
        rows[symbol] = {**row, "symbol": symbol, "name": name, "listing": listing, "status": status}
    if not rows:
        raise ValueError("Dataset contained no valid listing dates")
    # A separately cancelled offering is not evidence that a valid listing is cancelled.
    return rows, cancelled.difference(rows)


def price_text(value):
    if not value:
        return ""
    try:
        amount = Decimal(value)
        if amount.is_finite() and amount > 0:
            return "Rp" + format(amount, ",.0f").replace(",", ".")
    except InvalidOperation:
        pass
    return ""


def build_event(row, stamp):
    listing = row["listing"]
    symbol = row["symbol"]
    desc = ["Jadwal pencatatan saham (listing); dapat berubah."]
    price = price_text(row.get("Final Price (Rp)", ""))
    if price:
        desc.append("Harga penawaran: " + price)
    start = row.get("Opening of Offering Period", "")
    end = row.get("Closing of Offering Period", "")
    if start and end:
        desc.append(f"Penawaran umum: {start} s.d. {end}")
    if row["status"]:
        desc.append("Status di sumber: " + row["status"])
    desc.append("Sumber snapshot: e-IPO Indonesia Data - Investment oleh fahmirk (Kaggle), bukan feed resmi real-time.")
    return [
        "BEGIN:VEVENT", f"UID:idx-{symbol}@ipo-calendar",
        f"DTSTAMP:{stamp}", f"DTSTART;VALUE=DATE:{listing:%Y%m%d}",
        f"DTEND;VALUE=DATE:{listing + timedelta(days=1):%Y%m%d}",
        f"SUMMARY:{escape_ics('IPO: ' + symbol + ' - ' + row['name'])}",
        f"DESCRIPTION:{escape_ics(' | '.join(desc))}", f"URL:{SOURCE}", "END:VEVENT",
    ]


def merge(existing, rows, cancelled, today):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    merged = dict(existing)
    for symbol in cancelled:
        uid = f"idx-{symbol}@ipo-calendar"
        if uid in merged and event_date(merged[uid]) > today:
            merged.pop(uid)
    for symbol, row in rows.items():
        event = build_event(row, stamp)
        uid = event_property(event, "UID")
        old = existing.get(uid)
        def content(e):
            return [line for line in e if not line.startswith(("DTSTAMP:", "SEQUENCE:"))]
        if old and content(old) == content(event):
            event = old
        elif old:
            event.insert(-1, f"SEQUENCE:{int(event_property(old, 'SEQUENCE') or 0) + 1}")
        merged[uid] = event
    return sorted(merged.values(), key=lambda e: (event_date(e), event_property(e, "UID")))


def atomic_write(path, data):
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".ipo-idx-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return True


def refresh(updated, text, today=None):
    today = today or datetime.now(ZoneInfo("Asia/Jakarta")).date()
    rows, cancelled = parse_rows(text)
    if STATUS_FILE.exists():
        previous = json.loads(STATUS_FILE.read_text())["source_updated"]
        if updated < date.fromisoformat(previous):
            raise ValueError("Upstream snapshot is older than the saved snapshot")
    existing = parse_ics(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.exists() else {}
    events = merge(existing, rows, cancelled, today)
    lines = HEADER + ["X-WR-CALDESC:" + escape_ics(
        f"IPO BEI | Sumber snapshot Kaggle (fahmirk) | Data diperbarui sumber {updated.isoformat()} | Bukan feed resmi real-time"
    )]
    for event in events:
        lines.extend(event)
    lines.append("END:VCALENDAR")
    data = ("\r\n".join(fold_line(line) for line in lines) + "\r\n").encode("utf-8")
    parse_ics(data.decode("utf-8"))
    changed = atomic_write(OUTPUT, data)
    status = {"source": SOURCE, "source_updated": updated.isoformat(),
              "events": len(events), "latest_listing": event_date(events[-1]).isoformat(),
              "note": "Third-party snapshot, not guaranteed real-time; cancelled rows excluded."}
    atomic_write(STATUS_FILE, (json.dumps(status, ensure_ascii=False, indent=2) + "\n").encode())
    age = (today - updated).days
    if age > 7:
        print(f"::warning::IDX upstream snapshot is {age} days old; upcoming IPO coverage may be incomplete.")
    print(f"IDX: {len(events)} listing events; source updated {updated}; changed={changed}")


def main():
    try:
        updated, text = source_snapshot()
        refresh(updated, text)
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError, UnicodeError) as exc:
        print(f"::warning::IDX source unavailable or unrecognized; preserved previous feed: {exc}")


if __name__ == "__main__":
    main()
