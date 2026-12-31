import io
import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import marketdata as md


def session(start="2025-03-10T13:30:00Z"):
    t = datetime.fromisoformat(start.replace("Z", "+00:00"))
    return [f"{t + i * md.BAR!s},41,42,40,41.25,100.5" for i in range(78)]


def packed(lines):
    return ("Datetime,Open,High,Low,Close,Volume\n" + "\n".join(lines) + "\n").encode()


class MarketDataTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "data"
        self.csv = self.root / "raw.csv"
        self.csv.write_bytes(packed(session()))

    def test_dst_and_sort(self):
        rows = session("2025-03-07T14:30:00Z") + session()
        self.csv.write_bytes(packed(reversed(rows)))
        days = md.load_csv(self.csv)
        self.assertEqual(list(days), ["2025-03-07", "2025-03-10"])
        for bars, offset in zip(days.values(), [-5, -4]):
            self.assertEqual(bars[0][0].utcoffset(), timedelta(hours=offset))
            self.assertEqual(bars[0][0].strftime("%H:%M"), "09:30")
            self.assertEqual(bars[-1][0].strftime("%H:%M"), "15:55")
            self.assertEqual(bars[0][1:], (41, 42, 40, 41.25, 100.5))

    def test_no_future_fill_or_bad_session(self):
        good = session("2025-03-11T13:30:00Z")
        base = session()
        bad = [base[:-1], base + [base[-1]], base[:-1] + [base[0]],
               session("2025-03-10T13:30:30Z"), session("2025-03-08T14:30:00Z"),
               session("2025-07-03T13:30:00Z"), session("2025-01-09T14:30:00Z"),
               session("2050-03-10T14:30:00Z")]
        for replacement in ("-1", "44", "NaN", "inf"):
            bad.append([base[0].replace(",41,", f",{replacement},")] + base[1:])
        bad.append(base[:-1] + [base[-1].replace("100.5", "-2")])
        for malformed in bad:
            with self.subTest(start=malformed[0]):
                days, info = md._analyze(packed(malformed + good))
                self.assertEqual(list(days), ["2025-03-11"])
                self.assertEqual(len(info["excluded_days"]), 1)

    def test_ignore_extended_hours_not_bad_timestamps(self):
        rows = ["2025-03-10T07:00:00-04:00,1,1,1,1,1"] + session()
        days, info = md._analyze(packed(rows))
        self.assertEqual(len(days), 1)
        self.assertEqual(info["ignored_extended_bars"], 1)
        with self.assertRaises(ValueError):
            md._analyze(packed(session("2025-03-10T09:30:00")))
        with self.assertRaises(ValueError):
            md._analyze(packed(session()).replace(b"Volume", b"Close"))
        with self.assertRaises(ValueError):
            md._analyze(b"timestamp,open,high,low,close,volume,symbol\n"
                        b"2025-03-10T13:30:00Z,1,1,1,1,1,AAPL", "MU")

    def test_import_and_check(self):
        files = [("mu", self.csv)]
        md.import_csv(files, directory=self.data)
        target = self.data / "MU.csv"
        self.assertEqual(md.check(self.data)["MU"]["rows"], 78)
        self.assertEqual(md.load_csv(self.csv), md.load_csv(target))
        with self.assertRaises(ValueError):
            md.import_csv(files, directory=self.data)
        with self.assertRaises(ValueError):
            md.import_csv([("AMD", self.csv), ("../a", self.csv)], directory=self.data)
        self.assertFalse((self.data / "AMD.csv").exists())
        target.write_bytes(packed(session("2025-03-11T13:30:00Z")))
        with self.assertRaises(ValueError):
            md.check(self.data)
        md.import_csv(files, directory=self.data, replace=True)
        self.assertEqual(md.check(self.data)["MU"]["days"], 1)

    @patch("marketdata.urlopen")
    def test_restore_uses_only_verified_data(self, download):
        manifest = md.import_csv([("NVDA", self.csv)], directory=self.data)
        manifest["symbols"]["NVDA"]["git_blob"] = "a" * 40
        (self.data / "manifest.json").write_text(json.dumps(manifest))
        path = self.data / "NVDA.csv"
        md.restore_samples(self.data)
        download.assert_not_called()
        path.unlink()
        download.return_value = io.BytesIO(b"invalid")
        with self.assertRaises(ValueError):
            md.restore_samples(self.data)
        self.assertFalse(path.exists())
        download.return_value = io.BytesIO(self.csv.read_bytes())
        md.restore_samples(self.data)
        self.assertEqual(md.check(self.data)["NVDA"]["days"], 1)


if __name__ == "__main__":
    unittest.main()
