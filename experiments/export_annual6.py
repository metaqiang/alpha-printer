"""Annual rows for each independent account. No raw quotes are exported."""

import csv
import json
from math import isclose, prod
from pathlib import Path

HERE = Path(__file__).parent


def load(name):
    return json.loads((HERE / (name + '6.json')).read_text())


def export(output):
    current = load('recovery')
    experiment = load('confirm_transfer')
    earlier = load('early_target')['results']['both']
    old_experiment = load('early_fusion')['resumed']
    rows = []
    for label, study, old in [
        ('默认模拟', current, earlier),
        ('离线实验·开盘未确认时减仓', experiment, old_experiment),
    ]:
        for fee, bp in [('base', 3), ('double', 6)]:
            five = study['full'][fee]
            for when, scenario, account, stats in [
                ('五年连续账户', '正常撮合', five, five['stats']),
                ('早期独立账户', '2016年NVDA缺口按止损估算', old[fee]['stop'], old[fee]['stop']),
                ('早期独立账户', '2016年NVDA缺口按止盈估算', old[fee]['target'], old[fee]['target']),
            ]:
                years = account['years']
                assert sum(r['trades'] for r in years) == stats['trades']
                assert isclose(sum(r['pnl'] for r in years), stats['pnl'], abs_tol=1e-6)
                assert isclose(
                    prod(1 + r['total'] for r in years) - 1,
                    stats.get('total', stats.get('net')),
                    abs_tol=1e-8,
                )
                for r in years:
                    rows.append(
                        [
                            label,
                            when,
                            scenario,
                            bp,
                            r['year'],
                            r['start'],
                            r['end'],
                            r['days'],
                            r['trades'],
                            round(r['pnl'], 2),
                            format(r['total'], '.4%'),
                            format(r['mdd'], '.4%'),
                            format(r['sharpe'], '.4f'),
                        ]
                    )
    with output.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(
            '策略,账户区间,情景,单边滑点含半价差bp,年份,起始交易日,末交易日,交易日数,平仓笔数,净盈亏USD,区间净收益率,年内最大回撤,年化夏普'.split(
                ','
            )
        )
        writer.writerows(rows)
    return rows


if __name__ == '__main__':
    file = HERE.parent / 'Alpha-Printer-Annual.csv'
    if file.exists():
        raise SystemExit('文件已存在，请选择新的导出目录')
    print(len(export(file)), file)
