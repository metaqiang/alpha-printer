"""Import and audit start-stamped, five-minute US equity bars.

python3 marketdata.py --import-csv MU ~/Downloads/MU.csv --source 'my vendor'
python3 marketdata.py --check

An offline research filter, never a real-time trading calendar. A session omitted
because its afternoon bars are missing must not be treated as a live signal.
"""

import argparse
import csv
from datetime import datetime, time, timedelta
import hashlib
import io
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


ET = ZoneInfo("America/New_York")
DATA = Path(__file__).resolve().parent / "data"
FIELDS = ("timestamp", "open", "high", "low", "close", "volume")
BAR = timedelta(minutes=5)
Bar = tuple[datetime, float, float, float, float, float]
Sessions = dict[str, list[Bar]]

# NYSE holiday and early-close announcements (2024–26 and 2026–28), plus
# the national day of mourning on 2025-01-09. See data/QUALITY.md.
NON_FULL_DAYS = {
    2024: "0101 0115 0219 0329 0527 0619 0703 0704 0902 1128 1129 1224 1225".split(),
    2025: "0101 0109 0120 0217 0418 0526 0619 0703 0704 0901 1127 1128 1224 1225".split(),
    2026: "0101 0119 0216 0403 0525 0619 0703 0907 1126 1127 1224 1225".split(),
    2027: "0101 0118 0215 0326 0531 0618 0705 0906 1125 1126 1224".split(),
    2028: "0117 0221 0414 0529 0619 0703 0704 0904 1123 1124 1225".split(),
}


def _analyze(raw: bytes, symbol: str | None = None) -> tuple[Sessions, dict]:
    stream = io.StringIO(raw.decode("utf-8-sig"), newline="")
    reader = csv.DictReader(stream, strict=True)
    names = [s.strip().lower() for s in reader.fieldnames or []]
    reader.fieldnames = ["timestamp" if s == "datetime" else s for s in names]
    if set(FIELDS) - set(reader.fieldnames) or len(set(reader.fieldnames)) != len(names):
        raise ValueError("需唯一列 timestamp,open,high,low,close,volume，可用 datetime 代替 timestamp")
    grouped: Sessions = {}
    dropped = {}
    ignored = 0
    now = datetime.now(ET)
    for row in reader:
        if None in row or None in row.values():
            raise ValueError(f"第 {reader.line_num} 行列数不符")
        for column in ("ticker", "symbol"):
            if symbol and column in row and row[column].strip().upper() != symbol:
                raise ValueError(f"第 {reader.line_num} 行证券代码与 {symbol} 不一致")
        try:
            stamp = datetime.fromisoformat(row["timestamp"].strip().replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError
        except ValueError:
            raise ValueError(f"第 {reader.line_num} 行须为带时区的 ISO 8601 开始时间") from None
        stamp = stamp.astimezone(ET)
        if not time(9, 30) <= stamp.time() < time(16):
            ignored += 1
            continue
        key = stamp.date().isoformat()
        if stamp.weekday() >= 5 or key[5:].replace("-", "") in NON_FULL_DAYS.get(stamp.year, ()):
            dropped[key] = "非完整交易日"
            continue
        if stamp + BAR > now:
            dropped[key] = "未收盘或未来数据"
            continue
        try:
            values = tuple(float(row[k]) for k in FIELDS[1:])
            o, h, low, c, v = values
            if not (all(map(math.isfinite, values)) and v >= 0
                    and 0 < low <= min(o, c) <= max(o, c) <= h):
                raise ValueError
        except ValueError:
            dropped[key] = "异常价格或成交量"
            continue
        grouped.setdefault(key, []).append((stamp, *values))

    sessions: Sessions = {}
    for key, bars in sorted(grouped.items()):
        if key in dropped:
            continue
        bars.sort(key=lambda b: b[0])
        start = datetime.combine(bars[0][0].date(), time(9, 30), ET)
        if len(bars) != 78 or any(b[0] != start + i * BAR for i, b in enumerate(bars)):
            dropped[key] = f"重复、缺失或错位，共 {len(bars)} 根"
        else:
            sessions[key] = bars
    days = list(sessions.values())
    return sessions, {
        "first": next(iter(sessions), None),
        "last": next(reversed(sessions), None),
        "days": len(days),
        "rows": 78 * len(days),
        "excluded_days": dropped,
        "ignored_extended_bars": ignored,
        "fractional_volume_bars": sum(not b[5].is_integer() for day in days for b in day),
        "flat_overnight_opens": sum(a[-1][4] == b[0][1] for a, b in zip(days, days[1:])),
        "zero_volume_bars": sum(b[5] == 0 for day in days for b in day),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
    }


def load_csv(path: str | Path) -> Sessions:
    """Return {YYYY-MM-DD: [(aware datetime, O, H, L, C, V), ...]} in ET."""
    return _analyze(Path(path).read_bytes())[0]


def _encode(sessions: Sessions) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(FIELDS)
    for bars in sessions.values():
        for stamp, *values in bars:
            writer.writerow([stamp.isoformat(), *values])
    return out.getvalue().encode()


def _symbol(name):
    symbol = name.strip().upper()
    if not re.fullmatch(r"[A-Z]{1,5}(?:[.\-][A-Z])?", symbol):
        raise ValueError(f"无效美股代码 {name!r}")
    return symbol


def _manifest(directory):
    path = directory / "manifest.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "timezone": ET.key,
        "interval": "5m",
        "timestamp": "bar_start",
        "session": "09:30-16:00 ET, 78 bars",
        "limitations": [
            "仅用于离线研究。过滤整日缺口可能造成样本选择偏差。未补齐缺失或停牌日。",
            "人工导入时需自行核准证券身份、时区、交易日历、拆分复权和成交量单位。",
            "内置日历只覆盖 2024–2028 年。其他年份仅按工作日和完整 78 根判断。",
            "GetData 样本的开盘价多与前收相同，量的单位未确认。仅验证流程，详见 QUALITY.md。",
        ],
        "symbols": {},
    }


def import_csv(files, *, directory=DATA, replace=False, source="本地导入"):
    """Validate the entire input batch before replacing any files."""
    directory = Path(directory)
    directory.mkdir(exist_ok=True, parents=True)
    manifest = _manifest(directory)
    entries = manifest["symbols"]
    with TemporaryDirectory(dir=directory) as tmp:
        stage = Path(tmp)
        ready = []
        for name, path in files:
            symbol = _symbol(name)
            target = directory / f"{symbol}.csv"
            if target in ready or (not replace and (target.exists() or symbol in entries)):
                raise ValueError(f"{symbol} 已存在，替换请显式传 --replace")
            sessions, info = _analyze(Path(path).read_bytes(), symbol)
            if not sessions:
                raise ValueError(f"{symbol} 无完整交易日，请检查时间戳、价格、重复或缺漏")
            content = _encode(sessions)
            (stage / target.name).write_bytes(content)
            entries[symbol] = {
                "source": source,
                "sha256": hashlib.sha256(content).hexdigest(),
                **info,
            }
            ready.append(target)
        (stage / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        for target in ready + [directory / "manifest.json"]:
            (stage / target.name).replace(target)
    return manifest


def check(directory=DATA):
    """Fail closed on drift between imported files and the manifest."""
    directory = Path(directory)
    entries = _manifest(directory)["symbols"]
    if not entries or set(entries) != {p.stem for p in directory.glob("*.csv")}:
        raise ValueError("行情清单为空或与 CSV 文件集合不一致")
    for name, meta in entries.items():
        symbol = _symbol(name)
        raw = (directory / f"{symbol}.csv").read_bytes()
        _, info = _analyze(raw, symbol)
        if (info["source_sha256"] != meta["sha256"] or info["excluded_days"]
                or any(meta[k] != info[k] for k in ("rows", "days", "first", "last"))):
            raise ValueError(f"{symbol} 数据与导入清单不符")
    return entries


def restore_samples(directory=DATA):
    """Fetch only missing GetData snapshots pinned by the local manifest."""
    directory = Path(directory)
    with TemporaryDirectory(dir=directory) as tmp:
        staged = []
        for name, entry in _manifest(directory)["symbols"].items():
            symbol = _symbol(name)
            blob = entry.get("git_blob")
            if (directory / f"{symbol}.csv").exists() or not blob:
                continue
            if not re.fullmatch(r"[a-f0-9]{40}", blob):
                raise ValueError(f"{symbol} Git blob 无效")
            repo = f"getdata-finance/{symbol.lower()}-5m-ohlcv-stocks-historical-data"
            url = f"https://api.github.com/repos/{repo}/git/blobs/{blob}"
            req = Request(url, headers={"Accept": "application/vnd.github.raw+json",
                                        "User-Agent": "alpha-printer-research"})
            with urlopen(req, timeout=25) as response:
                raw = response.read(4 * 1024 * 1024)
            if hashlib.sha256(raw).hexdigest() != entry["source_sha256"]:
                raise ValueError(f"{symbol} 原始样本内容不符，停止恢复")
            normalized = _encode(_analyze(raw, symbol)[0])
            if hashlib.sha256(normalized).hexdigest() != entry["sha256"]:
                raise ValueError(f"{symbol} 转换后内容不符，停止恢复")
            path = Path(tmp) / f"{symbol}.csv"
            path.write_bytes(normalized)
            staged.append(path)
        for path in staged:
            (directory / path.name).hardlink_to(path)


def main():
    parser = argparse.ArgumentParser(description="美股五分钟线离线导入和校验，时间戳为每根 K 线的开始时间")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--import-csv", nargs=2, action="append", metavar=("TICKER", "FILE"))
    mode.add_argument("--restore-samples", action="store_true", help="联网复原清单中缺失的 GetData 样本，不覆盖已有文件")
    mode.add_argument("--check", action="store_true", help="检查全部清单数据，默认执行")
    parser.add_argument("--source", default="本地导入", help="数据来源，写入清单")
    parser.add_argument("--directory", type=Path, default=DATA)
    parser.add_argument("--replace", action="store_true", help="显式允许替换同代码全部历史")
    args = parser.parse_args()
    try:
        if args.import_csv:
            import_csv(args.import_csv, directory=args.directory, replace=args.replace,
                       source=args.source)
        elif args.restore_samples:
            restore_samples(args.directory)
        for symbol, info in check(args.directory).items():
            print(f"{symbol:6} {info['first']} – {info['last']}  {info['days']} 天  "
                  f"{info['rows']} 根  剔除 {len(info['excluded_days'])} 天")
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
