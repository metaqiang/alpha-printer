"""Rebuild the pinned 2020–22 archive, checking raw, intermediate and final bytes."""
import argparse
import csv
from datetime import datetime
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import marketdata

REV = "9071e8fc75442266ed4b0149b872dad54e69a6cd"
BASE = f"https://raw.githubusercontent.com/itberrios/algotrading/{REV}/data/clean/5min"
RAW_SHA256 = {
    "AAPL": "b78356595a7967e435716bce62f33b707eb4e4eb0f78c130b43f3ed0c50380d2",
    "GOOG": "e264b7cc0cbb87aba67e1870f4aaf93037a3fc929b3384556c90a08927fc26b6",
    "QCOM": "77cc996b4292a9526bfeb114c866399498948b86578c736f9c8584f09a9d3581",
    "TSLA": "3a5a7fb2304a1878bbc7efa9f2c0525f6b4247e6e269e287c92583769a6e2c7f",
}


def original(symbol, source_dir):
    name = f"{symbol}_5min.csv"
    if source_dir is None:
        request = Request(f"{BASE}/{name}", headers={"User-Agent": "alpha-printer-research"})
        with urlopen(request, timeout=30) as response:
            raw = response.read(4 * 1024 * 1024)
    else:
        path = source_dir / name
        raw = (path if path.is_file() else source_dir / f"{symbol}.csv").read_bytes()
    if sha256(raw).hexdigest() != RAW_SHA256[symbol]:
        raise ValueError(f"{symbol} 原件 SHA-256 不符，请核对版本、文件名及换行符")
    return raw


def normalize(raw, dest):
    # Vendor timestamps denote the END of each five-minute interval.
    days = {}
    reader = csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True)
    if next(reader) != ["Time", "Open", "High", "Low", "Close", "Volume"]:
        raise ValueError(f"{dest.name} 表头与快照不符")
    for stamp, *values in reader:
        start = datetime.fromisoformat(stamp).replace(tzinfo=marketdata.ET) - marketdata.BAR
        if start.hour * 60 + start.minute in range(570, 960, 5):
            days.setdefault(start.date(), []).append((start.isoformat(), *values))
    with dest.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(marketdata.FIELDS)
        for rows in days.values():
            if len(rows) == 78:
                writer.writerows(rows)


def restore(target, source_dir=None):
    manifest = (HERE / "manifest.json").read_bytes()
    entries = json.loads(manifest)["symbols"]
    if set(entries) != set(RAW_SHA256):
        raise ValueError("归档清单与固定股票池不一致")
    target.mkdir(parents=True, exist_ok=True)
    index = target / "manifest.json"
    if index.exists() and index.read_bytes() != manifest:
        raise ValueError("目标已有不同清单，请指定空目录")
    if any(p.stem not in entries for p in target.glob("*.csv")):
        raise ValueError("目标有其他 CSV，请指定空目录")

    missing = []
    for symbol, info in entries.items():
        path = target / f"{symbol}.csv"
        if not path.exists():
            missing.append(symbol)
        elif sha256(path.read_bytes()).hexdigest() != info["sha256"]:
            raise ValueError(f"已有文件 {path} 校验不符，拒绝覆盖")

    with TemporaryDirectory(dir=target) as tmp:
        stage = Path(tmp)
        files = []
        for symbol in missing:
            path = stage / f"{symbol}.csv"
            normalize(original(symbol, source_dir), path)
            files.append((symbol, path))
        if files:
            output = stage / "output"
            generated = marketdata.import_csv(files, directory=output,
                                              source="itberrios/algotrading · data/clean/5min")
            for symbol in missing:
                for field in ("source_sha256", "sha256", "days", "rows", "first", "last"):
                    if generated["symbols"][symbol][field] != entries[symbol][field]:
                        raise ValueError(f"{symbol} 重建后 {field} 与清单不符")
            # Publish only after the entire batch has passed. Never replace existing files.
            for symbol in missing:
                dest = target / f"{symbol}.csv"
                dest.hardlink_to(output / dest.name)
        if not index.exists():
            copy = stage / "manifest.json"
            copy.write_bytes(manifest)
            index.hardlink_to(copy)
    return marketdata.check(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="校验并仅补齐缺失的 2020–2022 美股历史行情")
    parser.add_argument("--source-dir", type=Path, help="本地原件目录，指定后全程离线")
    parser.add_argument("--target", type=Path, default=HERE, help="输出目录，默认 data/archive")
    args = parser.parse_args()
    try:
        for ticker, meta in restore(args.target, args.source_dir).items():
            print(f"{ticker}  {meta['days']} 天  {meta['rows']} 根  SHA-256 {meta['sha256']}")
    except (OSError, ValueError, csv.Error) as error:
        parser.error(str(error))
