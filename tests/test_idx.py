import csv
import io
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import scrape_idx
from scrape import parse_ics, event_date, event_property


def fixture(rows):
    stream = io.StringIO()
    keys = sorted(scrape_idx.COLUMNS)
    writer = csv.DictWriter(stream, fieldnames=keys)
    writer.writeheader()
    for ticker, listing, status in rows:
        writer.writerow({"IPO Status": status, "Ticker Code": ticker,
                         "Company Name": "PT " + ticker + " Tbk", "Listing Date": listing,
                         "Final Price (Rp)": "168", "Opening of Offering Period": "2026-12-01",
                         "Closing of Offering Period": "2026-12-07"})
    return stream.getvalue()


class IDXTests(unittest.TestCase):
    def test_past_and_moved(self):
        with tempfile.TemporaryDirectory() as directory:
            feed = Path(directory) / "ipo.ics"
            status = Path(directory) / "status.json"
            with patch.object(scrape_idx, "OUTPUT", feed), patch.object(scrape_idx, "STATUS_FILE", status):
                today = date(2026, 12, 10)
                scrape_idx.refresh(today, fixture([("OLD", "2026-12-09", "Closed"), ("NEW", "2026-12-20", "Offering")]), today)
                scrape_idx.refresh(today, fixture([("NEW", "2026-12-22", "Offering")]), today)
                events = parse_ics(feed.read_text())
                self.assertEqual(len(events), 2)
                self.assertEqual(event_date(events["idx-NEW@ipo-calendar"]), date(2026, 12, 22))
                self.assertEqual(event_property(events["idx-NEW@ipo-calendar"], "SEQUENCE"), "1")
                self.assertTrue("idx-OLD@ipo-calendar" in events)
                before = feed.read_bytes()
                scrape_idx.refresh(today, fixture([("NEW", "2026-12-22", "Offering")]), today)
                self.assertEqual(before, feed.read_bytes())

    def test_exclude_cancelled_and_tbd(self):
        rows, cancelled = scrape_idx.parse_rows(fixture([("GOOD", "2026-12-09", "Closed"), ("BAD", "", "Canceled"), ("TBD", "", "Waiting For Offering")]))
        self.assertEqual(set(rows), {"GOOD"})
        self.assertEqual(cancelled, {"BAD"})

    def test_reject_invalid_schema(self):
        with self.assertRaises(ValueError):
            scrape_idx.parse_rows("foo,bar\nx,y")

    def test_cancel_only_future(self):
        rows, _ = scrape_idx.parse_rows(fixture([("OLD", "2026-12-09", "Closed"), ("NEW", "2026-12-20", "Offering")]))
        initial = {event_property(e, "UID"): e for e in scrape_idx.merge({}, rows, set(), date(2026, 12, 10))}
        after = scrape_idx.merge(initial, {}, {"OLD", "NEW"}, date(2026, 12, 10))
        self.assertEqual([event_property(e, "UID") for e in after], ["idx-OLD@ipo-calendar"])


if __name__ == "__main__":
    unittest.main()
