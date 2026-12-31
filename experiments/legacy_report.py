"""Read the archived V4 study for regression checks only."""

import json
from engine import ROOT
import strategies


def benchmark():
    file = ROOT / 'experiments' / 'fortnight.json'
    if not file.exists():
        return None
    report = json.loads(file.read_text())
    if report.get('phase') != 'confirmed' or report.get('window') != strategies.WINDOW:
        return None
    extra = ROOT / 'experiments' / 'confirmation.json'
    if extra.exists():
        info = json.loads(extra.read_text())
        if all(info.get(k) == report.get(k) for k in ('code', 'fingerprint')):
            for key, group in [('both', report), ('long', report.get('longOnly', {}))]:
                for row in group.get('models', []):
                    a = info[key].get(row['model'])
                    m = row['confirmation']
                    if (
                        a
                        and a['first'] == m['start']
                        and a['last'] == m['end']
                        and abs(a['ref'] - m['pnl']) < 1e-6
                    ):
                        m.update(month=a['month'], sides=a['sides'])
    walk = ROOT / 'experiments' / 'walkforward.json'
    if walk.exists():
        run = json.loads(walk.read_text())
        if run.get('fingerprint') == report['fingerprint'] and all(
            run.get(k) == report.get(k) for k in ('key', 'window', 'delay')
        ):
            run.pop('training', None)
            report['walk'] = run
    return report
