"""Fixed, one-extra-bar entry latency comparison. Run --lock, then --confirm."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from engine import WARM
from experiments.weekly import POLICY, brief, digest as weekly_digest, select, summary, tier
from research import panel
from strategies import DETAILS, MODELS

OUT = Path(__file__).with_suffix('.json')


def digest():
    return sha256(weekly_digest().encode('ascii') + Path(__file__).read_bytes()).hexdigest()


def score(model, tape, start, end, slip=3):
    return summary(model, tape, start, end, short=True, delay=1, slip=slip)


def lock(tape, cut):
    models = []
    for model, name in MODELS.items():
        row = dict(
            model=model,
            name=name,
            details=DETAILS[model],
            validation=score(model, tape, tape.split, cut),
            validationStress=score(model, tape, tape.split, cut, 6),
        )
        row['tier'] = tier(row)
        models.append(row)
        print(model, brief(row['validation']), brief(row['validationStress']), flush=True)
    candidate = select(models)
    print('Locked', candidate['model'], 'tier', candidate['tier'], flush=True)
    return dict(
        phase='locked',
        key='archive',
        fingerprint=tape.fingerprint,
        code=digest(),
        symbols=tape.symbols,
        short=True,
        delay=1,
        policy=POLICY[:3]
        + [
            '允许模拟做空，假设有券，按一天 5% 年费估算。每段各自从 5 万美元开始。'
            '单边 3 bp 与 6 bp 都额外延迟一根开仓，所有退出沿用原有逻辑。',
            '这是事后增加的撮合延迟对照。只有中段用于本组排名，末段已用于其他实验，仍需前向检验。',
            '近期 sample 有严重行情质量疑点，仅检查冻结候选的流程，不参与排名或实盘准入。',
        ],
        selected=candidate['model'],
        tier=candidate['tier'],
        models=models,
        liveApproved=False,
    )


def confirm(tape, cut, report):
    if (
        report['phase'] != 'locked'
        or report['fingerprint'] != tape.fingerprint
        or report['code'] != digest()
        or report['selected'] != select(report['models'])['model']
        or [r['model'] for r in report['models']] != list(MODELS)
        or not report['short']
        or report['delay'] != 1
    ):
        raise ValueError('冻结记录无效，请核对延迟对照的模型、数据和代码')
    # Evaluate the locked choice first. Do not re-rank on these results.
    for row in sorted(report['models'], key=lambda r: r['model'] != report['selected']):
        model = row['model']
        row.update(
            confirmation=score(model, tape, cut, len(tape.days)),
            stress=score(model, tape, cut, len(tape.days), 6),
            outOfSample=score(model, tape, tape.split, len(tape.days)),
        )
        print(model, *(brief(row[k]) for k in ('confirmation', 'stress', 'outOfSample')), flush=True)
    # A single run on the low-quality panel after all primary calculations.
    sample = panel('sample')
    report['sampleDiagnostic'] = dict(
        key='sample',
        model=report['selected'],
        symbols=sample.symbols,
        fingerprint=sample.fingerprint,
        warning='价格疑似拼接，成交量口径不明，仅作演练。不得用于实盘绩效判断。',
        **score(report['selected'], sample, sample.split, len(sample.days)),
    )
    report['phase'] = 'confirmed'
    print('Diagnostic only', report['selected'], brief(report['sampleDiagnostic']), flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--lock', action='store_true')
    mode.add_argument('--confirm', action='store_true')
    args = parser.parse_args()
    tape = panel('archive')
    cut = WARM + int((len(tape.days) - WARM) * 0.80)
    report = lock(tape, cut) if args.lock else confirm(tape, cut, json.loads(OUT.read_text()))
    temp = OUT.with_suffix('.json.tmp')
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    temp.replace(OUT)
