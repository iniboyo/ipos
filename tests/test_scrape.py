import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
import scrape

TODAY = date(2026, 12, 30)

def row(symbol, day, name="Company", price="$10"):
    return dict(date=day, symbol=symbol, name=name, price_range=price,
                shares="1000", deal_size="$10K")

def index(events):
    return {scrape.event_property(e, "UID"): e for e in events}

class CalendarTests(unittest.TestCase):
    def test_history_and_today_survive(self):
        old = index([scrape.build_event(row("OLD", date(2026, 12, 20)), "20261220T000000Z"),
                     scrape.build_event(row("NOW", TODAY), "20261230T000000Z")])
        new = scrape.merge(old, [row("NEW", date(2027, 1, 4))], TODAY)
        self.assertTrue(set(old).issubset(index(new)))
        self.assertEqual(len(new), 3)

    def test_moved_ipo_retains_uid_and_no_duplicates(self):
        old = index([scrape.build_event(row("ABC", date(2027, 1, 4)), "20261230T000000Z")])
        moved = row("ABC", date(2027, 1, 6), price="$11")
        new = scrape.merge(old, [moved, moved], TODAY)
        self.assertEqual(len(new), 1)
        self.assertEqual(set(old), set(index(new)))
        self.assertEqual(scrape.event_date(new[0]), moved["date"])
        self.assertEqual(scrape.event_property(new[0], "SEQUENCE"), "1")
        self.assertEqual(scrape.merge(index(new), [moved], TODAY), new)

    def test_empty_source(self):
        html = "<p>There are no upcoming IPOs remaining for this week.</p><p>There are no IPOs scheduled for next week.</p><p>No IPOs have been scheduled after next week.</p>"
        self.assertTrue(scrape.parse_calendar(html).empty)
        self.assertIsNone(scrape.parse_calendar("<h1>Unknown page</h1>"))
        self.assertIsNone(scrape.parse_calendar("<table><tr><th>Symbol</th><th>IPO Date</th></tr><tr><td>ABC</td><td>Jan 4, 2027</td></tr></table>"))

    def test_multiple_tables_and_nasdaq_filter(self):
        table = '<table><tr><th>Symbol</th><th>IPO Date</th><th>Exchange</th><th>Company Name</th></tr><tr><td>{}</td><td>Jan 4, 2027</td><td>{}</td><td>Company</td></tr></table>'
        df = scrape.parse_calendar(table.format("ABC", "NASDAQ") + table.format("DEF", "NYSE") + table.format("GHI", "NASDAQ Global Market"))
        self.assertEqual({r["symbol"] for r in scrape.clean_rows(df)}, {"ABC", "GHI"})

    def test_bad_source_keeps_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "calendar.ics")
            scrape.save_feed(path, [scrape.build_event(row("A", TODAY), "20261230T000000Z")])
            before = Path(path).read_bytes()
            with patch.object(scrape, "OUTPUT_PATH", path), patch.object(scrape, "fetch_ipo_table", return_value=None):
                scrape.main()
            self.assertEqual(before, Path(path).read_bytes())
    
    def test_fold_and_no_rewrite(self):
        ev = scrape.build_event(row("ABC", TODAY, name="É" * 80), "20261230T000000Z")
        data = scrape.write_ics([ev])
        self.assertTrue(all(len(line.encode()) <= 75 for line in data.splitlines()))
        self.assertEqual(scrape.parse_ics(data), index([ev]))
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "calendar.ics")
            self.assertTrue(scrape.save_feed(path, [ev]))
            self.assertFalse(scrape.save_feed(path, [ev]))

    def test_truncated_calendar(self):
        with self.assertRaises(ValueError):
            scrape.parse_ics("BEGIN:VCALENDAR\nBEGIN:VEVENT\n")

if __name__ == "__main__":
    unittest.main()
