"""spec.json -> one self-contained HTML report with charts and tables, rendered locally (no data leaves the machine).
Usage: report.py spec.json out.html"""
import json
import math
import pathlib
import sys
from html import escape

CSS = ("body{font:14px system-ui;max-width:860px;margin:2em auto;padding:0 1em}table{border-collapse:collapse}"
       "td,th{border:1px solid #ccc;padding:4px 8px;text-align:left}.r{display:flex;gap:8px;margin:3px 0}"
       ".l{width:180px;text-align:right}.t{flex:1}.b{background:#2f6fb0;height:16px}.v{width:130px}")


COLORS = ("#2f6fb0", "#e08a2e", "#4f9d69", "#b04a5a", "#7a68a6", "#8a7a5c", "#3d9ca8", "#999999")


def _svg(body, w=640, h=260):
    return f'<svg viewBox="0 0 {w} {h}" width="100%" font-size="11">{body}</svg>'


def bar(rows):
    top = max((v for _, v in rows), default=0) or 1
    return "".join(f'<div class="r"><div class="l">{escape(str(k))}</div><div class="t"><div class="b" style="width:{v / top:.1%}">'
                   f'</div></div><div class="v">{v:,}</div></div>' for k, v in rows)


def _label(v, room):
    """The exact value if it fits in `room` px (about 6 px a character), else 1.29B style."""
    full = f"{v:,}"
    if len(full) * 6 <= room:
        return full
    for size, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if v >= size:
            return f"{v / size:.3g}{unit}"
    return full


def _upright(rows, line):
    """column or line chart: x in the given order, y from zero."""
    top = max(v for _, v in rows) or 1
    step = 640 / len(rows)
    pts = [(step * (i + .5), 220 - 200 * v / top) for i, (_, v) in enumerate(rows)]
    if line:
        body = f'<polyline fill="none" stroke="{COLORS[0]}" stroke-width="2" points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}"/>'
        body += "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{COLORS[0]}"/>' for x, y in pts)
    else:
        body = "".join(f'<rect x="{x - step * .35:.1f}" y="{y:.1f}" width="{step * .7:.1f}" height="{220 - y:.1f}" fill="{COLORS[0]}"/>' for x, y in pts)
    body += "".join(f'<text x="{x:.1f}" y="{y - 6:.1f}" text-anchor="middle" paint-order="stroke" stroke="#fff" stroke-width="4">{_label(v, step)}<title>{v:,}</title></text>'
                    f'<text x="{x:.1f}" y="238" text-anchor="middle">{escape(str(k))}</text>' for (x, y), (k, v) in zip(pts, rows))
    return _svg(body)


def pie(rows):
    total = sum(v for _, v in rows)
    if len(rows) > len(COLORS) or not total:
        raise ValueError(f"pie takes 1 to {len(COLORS)} slices with a total above 0: group the rest as 'Other'")
    body, start = "", 0.0
    for i, (k, v) in enumerate(rows):
        share = v / total
        # a circle of circumference 100: each slice is one dash of that length
        body += (f'<circle r="15.915" cx="130" cy="130" fill="none" stroke="{COLORS[i]}" stroke-width="31.83" '
                 f'stroke-dasharray="{share * 100:.2f} {100 - share * 100:.2f}" stroke-dashoffset="{25 - start * 100:.2f}" '
                 f'transform="translate(130 130) scale(3.5) translate(-130 -130)"/>'
                 f'<rect x="300" y="{20 + i * 22}" width="12" height="12" fill="{COLORS[i]}"/>'
                 f'<text x="320" y="{30 + i * 22}">{escape(str(k))}: {v:,} ({share:.1%})</text>')
        start += share
    return _svg(body)


CHARTS = {"bar": bar, "column": lambda r: _upright(r, False), "line": lambda r: _upright(r, True), "pie": pie}


def chart(kind, rows):
    if kind not in CHARTS:
        raise ValueError(f"chart must be one of {sorted(CHARTS)}")
    if any(not math.isfinite(v) or v < 0 for _, v in rows):
        raise ValueError("charts take non-negative numbers")
    return CHARTS[kind](rows)


def table(rows):
    return "<table>" + "".join("<tr>" + "".join(f"<{t}>{escape(str(c))}</{t}>" for c in row) + "</tr>"
                               for i, row in enumerate(rows) for t in ["th" if i == 0 else "td"]) + "</table>"


def render(spec):
    out = [f'<!doctype html><meta charset="utf-8"><title>{escape(spec["title"])}</title><style>{CSS}</style>',
           f'<h1>{escape(spec["title"])}</h1><p>{escape(spec.get("note", ""))}</p>']
    for s in spec["sections"]:
        out.append(f'<h2>{escape(s["heading"])}</h2><p>{escape(s.get("text", ""))}</p>')
        out.append(chart(s.get("chart", "bar"), s["data"]) if s.get("data") else "")
        out.append(table(s["table"]) if s.get("table") else "")
    return "".join(out)


if __name__ == "__main__":
    src, dst = sys.argv[1:3]
    path = pathlib.Path(dst)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(json.loads(pathlib.Path(src).read_text())), encoding="utf-8")
    print(path.resolve())
