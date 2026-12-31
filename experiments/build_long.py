"""Build the local ten-year extension from the pinned early6 full grid.

    python3 -B -m experiments.early6 /path/to/us_min --output /tmp/ap6early.npz
    python3 -B -m experiments.build_long /tmp/ap6early.npz

Only the build uses NumPy. This never distributes raw prices with the source.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from engine import BARS, WARM
import long_history
import opening_flow as flow


def build(path):
    with np.load(path, allow_pickle=False) as grid:
        symbols = grid['symbols'].tolist()
        dates = grid['all_dates'].tolist()
        bars = grid['all_bars']
    if tuple(symbols) != flow.DEFAULT or bars.shape != (len(dates), len(symbols), BARS, 5):
        raise ValueError('早期行情的维度或股票顺序不一致')
    start = dates.index(long_history.START) - WARM
    header = json.dumps([symbols, dates], separators=(',', ':')).encode('ascii')
    raw = header + b'\n' + bars[start:].astype('<f8').tobytes()
    # Verify both the normalized payload and every overlapping OHLCV before writing.
    tape = long_history._decode(raw, flow.panel())
    target = long_history.PREFIX
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if target.read_bytes() != raw:
            raise FileExistsError('已有文件与校验结果不一致，未覆盖')
    else:
        with target.open('xb') as out:
            out.write(raw)
    print(target, sha256(raw).hexdigest())
    print(tape.days[WARM], tape.days[-1], len(tape.days) - WARM, 'skipped', len(tape.skipped))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('grid', type=Path)
    build(parser.parse_args().grid)
