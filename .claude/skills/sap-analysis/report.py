"""spec.json -> one self-contained HTML report with bar charts and tables. Usage: report.py spec.json out.html"""
import json
import pathlib
import sys
from html import escape

CSS = ("body{font:14px system-ui;max-width:860px;margin:2em auto;padding:0 1em}table{border-collapse:collapse}"
       "td,th{border:1px solid #ccc;padding:4px 8px;text-align:left}.r{display:flex;gap:8px;margin:3px 0}"
       ".l{width:180px;text-align:right}.t{flex:1}.b{background:#2f6fb0;height:16px}.v{width:130px}")


def bars(rows):
    if any(v < 0 for _, v in rows):
        raise ValueError("bars take non-negative values")
    top = max((v for _, v in rows), default=0) or 1
    return "".join(f'<div class="r"><div class="l">{escape(str(k))}</div><div class="t"><div class="b" style="width:{v / top:.1%}">'
                   f'</div></div><div class="v">{v:,}</div></div>' for k, v in rows)


def table(rows):
    return "<table>" + "".join("<tr>" + "".join(f"<{t}>{escape(str(c))}</{t}>" for c in row) + "</tr>"
                               for i, row in enumerate(rows) for t in ["th" if i == 0 else "td"]) + "</table>"


def render(spec):
    out = [f'<!doctype html><meta charset="utf-8"><title>{escape(spec["title"])}</title><style>{CSS}</style>',
           f'<h1>{escape(spec["title"])}</h1><p>{escape(spec.get("note", ""))}</p>']
    for s in spec["sections"]:
        out.append(f'<h2>{escape(s["heading"])}</h2><p>{escape(s.get("text", ""))}</p>')
        out.append(bars(s["bars"]) if s.get("bars") else "")
        out.append(table(s["table"]) if s.get("table") else "")
    return "".join(out)


if __name__ == "__main__":
    src, dst = sys.argv[1:3]
    path = pathlib.Path(dst)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(json.loads(pathlib.Path(src).read_text())), encoding="utf-8")
    print(path.resolve())
