"""Validate and assemble a private, fully offline console. No server or secrets."""
import json
from pathlib import Path
from research import panel, write_report, DATASETS
from engine import ROOT, NAMES

def payload():
    tapes={}
    for key,(name,path,note) in DATASETS.items():
        if not (path/'manifest.json').exists():
            continue
        t = panel(key)
        f=ROOT/f'reports/{key}.json'
        r=json.loads(f.read_text()) if f.exists() else {}
        if r.get('fingerprint') != t.fingerprint:
            write_report(key)
            r=json.loads(f.read_text())
        experiments={}
        for label in ('reversal','momentum','audit','screen'):
            file=ROOT/'experiments'/f'{label}.json'
            if file.exists():
                group=json.loads(file.read_text())
                entry=group.get(key,{})
                if entry.get('fingerprint')==t.fingerprint:
                    experiments[label]=dict(entry,models=group.get('models'))
        tapes[key]=dict(experiments=experiments,name=name, note=note, symbols=t.symbols, days=t.days, excluded=t.excluded,
                        split=t.split, fingerprint=t.fingerprint,
                        data={s:[[bar[1:] for bar in t.data[s][day]] for day in t.days]
                              for s in t.symbols}, report=r)
    if not tapes:
        raise ValueError('请先恢复行情样本或导入自有历史数据')
    return dict(names=NAMES,tapes=tapes)

def build():
    folder=ROOT/'web'
    raw=json.dumps(payload(),separators=(',',':'),ensure_ascii=False,allow_nan=False).replace('<',r'\u003c')
    page=(folder/'index.html').read_text()
    code='\n;\n'.join((folder/n).read_text() for n in ('engine.js','import.js','charts.js','lab.js','app.js'))
    assert '</script' not in code.lower()
    page=page.replace('/*STYLE*/',(folder/'style.css').read_text()).replace('/*CODE*/',code).replace('/*PAYLOAD*/',raw)
    dest=ROOT/'Alpha-Printer.html'
    temp=dest.with_suffix('.html.tmp')
    temp.write_text(page,encoding='utf-8')
    temp.replace(dest)
    print(f'{dest} · {dest.stat().st_size:,} bytes')

if __name__=='__main__':
    build()
