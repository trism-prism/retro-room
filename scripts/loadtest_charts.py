"""Render docs/loadtest/*.svg from the CSVs scripts/loadtest.py wrote. No dependencies: plain SVG.

    python scripts/loadtest_charts.py

Palette: the first three slots of the validated categorical palette (they pass every pair in both modes), with
dark steps selected through prefers-color-scheme. Light orange/aqua are under 3:1 on white, so every series is
also named at its line end, and docs/LOADTEST.md carries the same numbers as tables. Color follows the
configuration: "2 workers, durable commit" is the same orange in both charts.
"""

import csv
import math
import statistics
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

DIR = Path(__file__).resolve().parent.parent / "docs" / "loadtest"
SERIES = [
    ("ramp-w1.csv", "1 worker, durable commit", 1),
    ("ramp-w2.csv", "2 workers, durable commit", 2),
    ("ramp-w1-async.csv", "1 worker, async commit", 3),
]
W, H = 720, 420
L, R, T, B = 64, 190, 64, 52  # plot margins; the right one holds the end labels

STYLE = """<style>
  .root { --surface:#ffffff; --text:#191919; --muted:#666666; --grid:#e6e6e6; --axis:#bdbdbd;
          --s1:#257de0; --s2:#f47230; --s3:#00b894; }
  @media (prefers-color-scheme: dark) {
    .root { --surface:#191919; --text:#efefef; --muted:#9c9c9c; --grid:#2e2e2e; --axis:#555555;
            --s1:#338ced; --s2:#e76624; --s3:#00a888; }
  }
  text { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; fill: var(--text); }
  .muted { fill: var(--muted); font-size: 12px; }
  .title { font-size: 16px; font-weight: 600; }
  .label { font-size: 12px; }
  .grid { stroke: var(--grid); stroke-width: 1; }
  .axis { stroke: var(--axis); stroke-width: 1; }
  .line { fill: none; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
  .whisker { stroke-width: 1.5; stroke-linecap: round; }
  .dot { stroke: var(--surface); stroke-width: 2; }
</style>"""


def read(name: str) -> list[dict]:
    path = DIR / name
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def by_rate(rows: list[dict], field: str) -> list[tuple[float, float, float, float]]:
    """(rate, median, min, max) of `field` over the repeats at each rate."""
    groups: dict[float, list[float]] = defaultdict(list)
    for r in rows:
        groups[float(r["target_ops_s"])].append(float(r[field]))
    return [(k, statistics.median(v), min(v), max(v)) for k, v in sorted(groups.items())]


class LogScale:
    def __init__(self, lo: float, hi: float, a: float, b: float) -> None:
        self.lo, self.hi, self.a, self.b = math.log10(lo), math.log10(hi), a, b

    def __call__(self, v: float) -> float:
        v = min(max(v, 10**self.lo), 10**self.hi)
        return self.a + (math.log10(v) - self.lo) / (self.hi - self.lo) * (self.b - self.a)


def frame(title: str, subtitle: str) -> list[str]:
    return [(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
             f'class="root" role="img" aria-labelledby="t d">'), STYLE,
            f'<title id="t">{title}</title><desc id="d">{subtitle}</desc>',
            f'<rect width="{W}" height="{H}" fill="var(--surface)"/>',
            f'<text x="{L}" y="24" class="title">{title}</text>',
            f'<text x="{L}" y="42" class="muted">{subtitle}</text>']


def y_axis(out: list[str], y: Callable[[float], float], ticks: list[float], label: str, right: float) -> None:
    for v in ticks:
        out.append(f'<line class="grid" x1="{L}" x2="{right}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>')
        out.append(f'<text x="{L - 8}" y="{y(v) + 4:.1f}" class="muted" text-anchor="end">{v:,.0f}</text>')
    mid = (T + H - B) / 2
    out.append(f'<text x="14" y="{mid}" class="muted" text-anchor="middle" transform="rotate(-90 14 {mid})">'
               f'{label}</text>')


def latency_chart() -> str:
    x = LogScale(8, 160, L, W - R)
    y = LogScale(20, 10000, H - B, T)
    out = frame("p99 round trip vs offered load, one board",
                "8 sockets, open-loop note.move. Dot: median of 3 runs of 10 s; whisker: their min and max.")
    y_axis(out, y, [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000], "p99 round trip, ms (log scale)", W - R)
    for v in [10, 20, 30, 40, 50, 65, 80, 100, 125, 150]:
        out.append(f'<text x="{x(v):.1f}" y="{H - B + 18}" class="muted" text-anchor="middle">{v}</text>')
    out.append(f'<line class="axis" x1="{L}" x2="{W - R}" y1="{H - B}" y2="{H - B}"/>')
    out.append(f'<text x="{(L + W - R) / 2}" y="{H - 12}" class="muted" text-anchor="middle">'
               f'offered load, ops/s on one board (log scale)</text>')
    ends = []
    for f, name, slot in SERIES:
        pts = by_rate(read(f), "p99_ms")
        if not pts:
            continue
        for a, _, lo, hi in pts:
            dx = (slot - 2) * 4  # dodge: series that share a rate don't hide each other's whiskers
            out.append(f'<line class="whisker" x1="{x(a) + dx:.1f}" x2="{x(a) + dx:.1f}" y1="{y(lo):.1f}" y2="{y(hi):.1f}" '
                       f'stroke="var(--s{slot})"/>')
        path = " ".join(f"{'M' if i == 0 else 'L'}{x(a):.1f},{y(m):.1f}" for i, (a, m, _, _) in enumerate(pts))
        out.append(f'<path class="line" d="{path}" stroke="var(--s{slot})"/>')
        for a, m, _, _ in pts:
            out.append(f'<circle class="dot" cx="{x(a):.1f}" cy="{y(m):.1f}" r="4" fill="var(--s{slot})"/>')
        ends.append([y(pts[-1][1]), name, slot])
    ends.sort()
    for i in range(1, len(ends)):  # end labels never overlap
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 16)
    for ly, name, slot in ends:
        out.append(f'<circle cx="{W - R + 14}" cy="{ly:.1f}" r="4" fill="var(--s{slot})"/>')
        out.append(f'<text x="{W - R + 24}" y="{ly + 4:.1f}" class="label">{name}</text>')
    out.append("</svg>")
    return "\n".join(out)


def boards_chart() -> str:
    rows = read("boards.csv")
    right = W - 40
    top_ms = 700
    y = lambda v: (H - B) - min(v, top_ms) / top_ms * (H - B - T)
    out = frame("Many boards at once, each at 20 ops/s",
                "2 workers, durable commit, every board at 20 ops/s with 8 sockets. One 15 s run per point.")
    y_axis(out, y, [0, 100, 200, 300, 400, 500, 600, 700], "p99 round trip, ms", right)
    band = (right - L) / max(1, len(rows))
    for i, r in enumerate(rows):
        cx = L + band * (i + 0.5)
        top, base = y(float(r["p99_ms"])), H - B
        bw = 24
        out.append(f'<path d="M{cx - bw / 2:.1f},{base} V{top + 4:.1f} Q{cx - bw / 2:.1f},{top:.1f} '
                   f'{cx - bw / 2 + 4:.1f},{top:.1f} H{cx + bw / 2 - 4:.1f} Q{cx + bw / 2:.1f},{top:.1f} '
                   f'{cx + bw / 2:.1f},{top + 4:.1f} V{base} Z" fill="var(--s2)"/>')
        out.append(f'<text x="{cx:.1f}" y="{top - 8:.1f}" class="label" text-anchor="middle">'
                   f'{float(r["p99_ms"]):,.0f} ms</text>')
        out.append(f'<text x="{cx:.1f}" y="{base + 18}" class="muted" text-anchor="middle">'
                   f'{r["boards"]} board{"s" if r["boards"] != "1" else ""} · {float(r["achieved_ops_s"]):.0f} ops/s'
                   f'</text>')
    out.append(f'<line class="axis" x1="{L}" x2="{right}" y1="{H - B}" y2="{H - B}"/>')
    out.append(f'<text x="{(L + right) / 2}" y="{H - 12}" class="muted" text-anchor="middle">'
               f'boards running at once · total ops/s served</text>')
    out.append("</svg>")
    return "\n".join(out)


def main() -> None:
    (DIR / "latency.svg").write_text(latency_chart(), encoding="utf-8")
    if read("boards.csv"):
        (DIR / "boards.svg").write_text(boards_chart(), encoding="utf-8")
    print("wrote", ", ".join(sorted(p.name for p in DIR.glob("*.svg"))))


if __name__ == "__main__":
    main()
