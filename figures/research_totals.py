#!/usr/bin/env python3
"""Total science a technology level costs to reach, under all three progressions.

`research_costs.py` draws the price tag on the research screen - what the *next*
level costs. This draws the bill: every point of science a player has to pour
into one technology to arrive at a level, summed from level 1. Three figures,
plain SVG in the study house style:

    research-totals.svg           the three progressions as the game ships them
                                  (standard, exponential medium, cumulative x1),
                                  linear axis
    research-totals-log.svg       the same three on a x10-per-gridline axis, where
                                  each law has a shape you can recognise
    research-totals-variants.svg  every setting in the dropdowns - one panel per
                                  progression, all three sharing one y axis

A level's total is the sum of `getRequiredResearchProgress` over every level
below it, because that call prices the step from `level` to `level + 1`. So the
total at level 1 is zero: a player starts there and has paid nothing. Science and
progress are the same currency at the default `sciencePointMultiplier` of 1 -
`conductResearch` adds `calculateTotalScience` to `tech.progress` each tick - so
"total science" and "total research progress" are one number.

Run:  python figures/research_totals.py [--tier standard] [--levels 10]
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from research_costs import (  # noqa: E402
    EXPENSE_MULTIPLIERS,
    EXPONENTIAL_GROWTH_FACTORS,
    FACTOR_COLOURS,
    PROGRESS_MULTIPLIER,
    SCALING_FACTORS,
    STANDARD_COLOUR,
    cumulative_cost,
    exponential_cost,
    standard_cost,
)
from study_figs import GRID, GROUND, INK, MUTED  # noqa: E402

FONT = "system-ui,-apple-system,sans-serif"

MAX_LEVEL = 10

# The settings the shipped templates actually use: `standard.json` is standard
# across the board, and every 32-player template is exponential/medium on all
# eight technologies. Cumulative at x1 is the third law at its steepest listed
# factor, which is how research_costs.py draws it too.
SHIPPED_GROWTH = "medium"
SHIPPED_SCALING = 1.0

# Exponential gets its own hue ramp for the same reason cumulative has one - soft
# to hard is an order, not three unrelated choices - and a different hue, so a
# curve's family is readable before its label is. Standard keeps the house
# orange, dashed, in both figures.
GROWTH_COLOURS = {"soft": "#7fcfae", "medium": "#1baf7a", "hard": "#0c6b4a"}


# --------------------------------------------------------------------------
# The numbers
# --------------------------------------------------------------------------


# Totals at the standard tier, taken from the upstream service itself rather
# than from this file's arithmetic: node strips the types off
# `common/src/services/researchProgress.ts`, it is handed the schema-default
# constants, and its answers are summed level by level. 480 totals were compared
# this way (3 tiers x 8 progressions x 20 levels) and all agreed; these two
# columns are kept so a later edit that quietly changes a curve fails here.
UPSTREAM_TOTALS = {                     # progression: (level 5, level 10)
    "standard": (1_000, 4_500),
    "exp soft": (576, 2_578),
    "exp medium": (812, 7_486),
    "exp hard": (1_116, 20_388),
    "cum x0.25": (800, 4_800),
    "cum x0.5": (1_200, 8_700),
    "cum x0.75": (1_600, 12_600),
    "cum x1": (2_000, 16_500),
}


def running_total(cost: Callable[[int], float], max_level: int) -> list[float]:
    """Total paid on arrival at each level from 1 to `max_level`.

    `cost(k)` prices the step from k to k+1, so arriving at level L costs the
    sum over k < L. Summed term by term rather than in closed form because the
    exponential progression floors every step.
    """
    totals = [0.0]
    for level in range(1, max_level):
        totals.append(totals[-1] + cost(level))
    return totals


# --------------------------------------------------------------------------
# Drawing
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Axis:
    """A y axis: where it starts and stops, and what to rule and label."""

    lo: float
    hi: float
    lines: tuple[tuple[float, str], ...]     # (value, label; "" rules unlabelled)
    log: bool

    def frac(self, v: float) -> float:
        if not self.log:
            return (v - self.lo) / (self.hi - self.lo)
        # A log axis cannot place zero, and the total at level 1 is zero, so
        # callers drop that point rather than clamping it onto the floor.
        return ((math.log10(max(v, self.lo)) - math.log10(self.lo))
                / (math.log10(self.hi) - math.log10(self.lo)))


def linear_axis(peak: float, step: float) -> Axis:
    top_v = math.ceil(peak / step) * step
    values = [i * step for i in range(int(round(top_v / step)) + 1)]
    return Axis(0.0, top_v, tuple((v, _money(v)) for v in values), False)


def log_axis(floor_v: float, peak: float) -> Axis:
    """Decades, labelled, with the 2-9 of each decade ruled but unlabelled.

    The minor lines are what make it legible as a log axis rather than a strange
    linear one: their spacing tightening towards each decade is the tell.
    """
    lo_e = math.floor(math.log10(floor_v))
    # Stop at the first minor line above the tallest curve rather than at the
    # next decade, which on a short run of levels would leave most of the panel
    # empty. The labelled lines are still exactly a decade apart.
    peak_e = math.floor(math.log10(peak))
    hi = next(m * 10.0 ** peak_e for m in range(1, 11)
              if m * 10.0 ** peak_e >= peak - 1e-9)
    lines = []
    for e in range(lo_e, peak_e + 2):
        for m in range(1, 10):
            v = m * 10.0 ** e
            if v > hi + 1e-6:
                break
            lines.append((v, _money(v) if m == 1 else ""))
    return Axis(10.0 ** lo_e, hi, tuple(lines), True)


def _t(x, y, s, size=12, fill=INK, anchor="start", weight=400):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
            f'font-weight="{weight}" text-anchor="{anchor}">{s}</text>')


def _svg(w, h, body, title=""):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" '
            f'width="100%" font-family="{FONT}" role="img" aria-label="{title}">'
            f'<rect width="{w:.0f}" height="{h:.0f}" fill="{GROUND}"/>{body}</svg>')


def _money(v: float) -> str:
    return f"{v:,.0f}"


Series = tuple[str, str, bool, list[float]]     # label, colour, dashed, totals


def _panel(x0: float, y0: float, w: float, h: float, levels: Sequence[int],
           series: Sequence[Series], axis: Axis, label_y: bool,
           tick_every: int) -> list[str]:
    """One set of axes with its lines, each line labelled where it ends."""
    lo_l, hi_l = levels[0], levels[-1]

    def px(level: int) -> float:
        return x0 + (level - lo_l) / (hi_l - lo_l) * w

    def py(v: float) -> float:
        return y0 + h - axis.frac(v) * h

    body: list[str] = []
    for value, text in axis.lines:
        y = py(value)
        stroke = GRID if text else "#efeee9"
        body.append(f'<line x1="{x0:.1f}" y1="{y:.1f}" x2="{x0 + w:.1f}" '
                    f'y2="{y:.1f}" stroke="{stroke}"/>')
        if text and label_y:
            body.append(_t(x0 - 10, y + 4, text, 11, MUTED, "end"))
    for level in levels:
        if (level - lo_l) % tick_every:
            continue
        x = px(level)
        body.append(f'<line x1="{x:.1f}" y1="{y0:.1f}" x2="{x:.1f}" '
                    f'y2="{y0 + h:.1f}" stroke="{GRID}"/>')
        body.append(_t(x, y0 + h + 20, str(level), 11, MUTED, "middle"))

    body.append(f'<line x1="{x0:.1f}" y1="{y0 + h:.1f}" x2="{x0 + w:.1f}" '
                f'y2="{y0 + h:.1f}" stroke="{MUTED}"/>')
    body.append(_t(x0 + w / 2, y0 + h + 40, "technology level", 11.5, MUTED,
                   "middle"))

    ends: list[tuple[float, str, str]] = []
    for label, colour, dashed, totals in series:
        points = [(px(l), py(v)) for l, v in zip(levels, totals)]
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
        dash = ' stroke-dasharray="5 4"' if dashed else ""
        body.append(f'<polyline points="{pts}" fill="none" stroke="{colour}" '
                    f'stroke-width="2" stroke-linejoin="round" '
                    f'stroke-linecap="round"{dash}/>')
        # Every level is a discrete arrival, so every level gets a mark; the
        # paper ring keeps them apart where curves cross or start together.
        for x, y in points:
            body.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" '
                        f'fill="{colour}" stroke="{GROUND}" stroke-width="1.4"/>')
        if label:
            ends.append((points[-1][1], label, colour))

    # Two laws can finish a level apart in value and a few pixels apart on the
    # page. Labels are nudged down the y axis until they clear each other, in
    # the order the curves end, so the top-to-bottom order still reads true.
    prev = -1e9
    for y, label, colour in sorted(ends):
        y = max(y, prev + 15.0)
        body.append(_t(x0 + w + 9, y + 4, label, 12, colour, weight=600))
        prev = y

    return body


def chart(title: str, subtitle: str, levels: Sequence[int],
          series: Sequence[Series], axis: Axis, tick_every: int = 1,
          right: float = 168.0) -> str:
    """A single-panel figure: title, one subtitle line, one set of axes."""
    width, height = 860.0, 500.0
    left, top, bottom = 86.0, 74.0, 52.0
    body = [_t(0, 20, title, 14, INK, weight=600),
            _t(0, 40, subtitle, 11.5, MUTED)]
    body += _panel(left, top, width - left - right, height - top - bottom,
                   levels, series, axis, True, tick_every)
    return _svg(width, height, "".join(body), title)


def panels_chart(title: str, subtitle: str, levels: Sequence[int],
                 groups: Sequence[tuple[str, Sequence[Series]]], axis: Axis,
                 tick_every: int) -> str:
    """Small multiples: one panel per progression, one shared y axis.

    The axis is shared and drawn once, on the left, because the comparison the
    figure is for is *between* the panels - three laws priced off the same base,
    read against the same gridlines.
    """
    width, height = 1080.0, 520.0
    left, right, bottom = 86.0, 20.0, 52.0
    gap, label_room = 30.0, 54.0
    # One subtitle line per newline in `subtitle`; the panels start below the
    # last of them, so a longer note pushes the plots down rather than off the
    # right edge of the viewBox, where an SVG simply loses it.
    notes = subtitle.split(chr(10))
    top = 88.0 + 17.0 * (len(notes) - 1)
    plot_h = height - top - bottom
    panel_w = (width - left - right - gap * (len(groups) - 1)) / len(groups)

    body = [_t(0, 20, title, 14, INK, weight=600)]
    body += [_t(0, 40 + 17 * i, line, 11.5, MUTED)
             for i, line in enumerate(notes)]
    for i, (heading, series) in enumerate(groups):
        x0 = left + i * (panel_w + gap)
        body.append(_t(x0, top - 14, heading, 12.5, INK, weight=600))
        body += _panel(x0, top, panel_w - label_room, plot_h, levels, series,
                       axis, i == 0, tick_every)
    return _svg(width, height, "".join(body), title)


# --------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tier", default="standard",
                        choices=sorted(EXPENSE_MULTIPLIERS),
                        help="expense tier the technology is priced at")
    parser.add_argument("--levels", type=int, default=MAX_LEVEL,
                        help="highest technology level to draw")
    args = parser.parse_args()

    base = EXPENSE_MULTIPLIERS[args.tier] * PROGRESS_MULTIPLIER
    top = args.levels
    levels = list(range(1, top + 1))

    standard = running_total(lambda k: standard_cost(k, base), top)
    exponential = {name: running_total(
        lambda k, g=growth: exponential_cost(k, base, g), top)
        for name, growth in EXPONENTIAL_GROWTH_FACTORS.items()}
    cumulative = {f: running_total(
        lambda k, s=f: cumulative_cost(k, base, s), top)
        for f in SCALING_FACTORS}

    # The totals are sums of positive costs, so they can only rise, and every
    # law charges the same flat base for level 1 - the curves must part company
    # at level 3, not before. Cheap asserts, but they are the two properties the
    # figures are read for.
    for totals in (standard, *exponential.values(), *cumulative.values()):
        assert all(b >= a for a, b in zip(totals, totals[1:])), totals
        assert totals[0] == 0.0 and totals[1] == base, totals[:2]

    if args.tier == "standard" and top >= 10:
        drawn = {"standard": standard}
        drawn |= {f"exp {n}": t for n, t in exponential.items()}
        drawn |= {f"cum x{f:g}": t for f, t in cumulative.items()}
        for name, (at_5, at_10) in UPSTREAM_TOTALS.items():
            assert (drawn[name][4], drawn[name][9]) == (at_5, at_10), name

    shipped: list[Series] = [
        ("Standard", STANDARD_COLOUR, True, standard),
        (f"Cumulative x{SHIPPED_SCALING:g}", FACTOR_COLOURS[SHIPPED_SCALING],
         False, cumulative[SHIPPED_SCALING]),
        (f"Exponential x{EXPONENTIAL_GROWTH_FACTORS[SHIPPED_GROWTH]:g}",
         GROWTH_COLOURS[SHIPPED_GROWTH], False, exponential[SHIPPED_GROWTH]),
    ]
    groups = [
        ("Standard", [("", STANDARD_COLOUR, True, standard)]),
        ("Exponential", [(f"x{EXPONENTIAL_GROWTH_FACTORS[n]:g}",
                          GROWTH_COLOURS[n], False, exponential[n])
                         for n in ("soft", "medium", "hard")]),
        ("Cumulative", [(f"x{f:g}", FACTOR_COLOURS[f], False, cumulative[f])
                        for f in SCALING_FACTORS]),
    ]

    peak = max(t[-1] for _, _, _, t in shipped)
    all_peak = max(t[-1] for _, series in groups for _, _, _, t in series)
    # The finest round step that still leaves a readable number of gridlines.
    # Fine matters here: the early levels sit low on this axis, and they are the
    # ones a player is actually choosing between.
    decade = 10.0 ** math.floor(math.log10(peak))
    steps = (decade / 4, decade / 2, decade, decade * 2, decade * 5)
    step = next(v for v in steps if peak / v <= 7)
    title = "Total science spent to reach a technology level"
    common = (f"{args.tier} tier: level 1 costs {_money(base)}. "
              "A level's total is every step below it added up, so level 1 is "
              "zero - nothing has been paid on arrival.")
    figures = {
        "research-totals.svg": chart(
            title, common, levels, shipped, linear_axis(peak, step)),
        # Level 1 is dropped: its total is zero, which a log axis has no room
        # for. Straight lines are the point of the figure - on this axis the
        # exponential law is one, and the other two bend.
        "research-totals-log.svg": chart(
            title + " - labelled gridlines are x10 apart", common, levels[1:],
            [(lab, col, dash, t[1:]) for lab, col, dash, t in shipped],
            log_axis(base, peak)),
        "research-totals-variants.svg": panels_chart(
            title + ", every setting in the dropdown",
            common + chr(10) + "The y axis is logarithmic: labelled gridlines are x10 apart,"
            " the faint ones the x2 to x9 in between.",
            levels[1:],
            [(head, [(lab, col, dash, t[1:]) for lab, col, dash, t in series])
             for head, series in groups],
            log_axis(base, all_peak), 1 if top <= 10 else 2),
    }

    out = Path(__file__).resolve().parent
    for name, svg in figures.items():
        (out / name).write_text(svg, encoding="utf-8")
        print(f"wrote {out / name}")

    print(f"\n{args.tier} tier, progressMultiplierConfig = {_money(base)}"
          "\ntotal science to reach each level\n")
    columns = [("standard", standard)]
    columns += [(f"exp {n}", exponential[n]) for n in EXPONENTIAL_GROWTH_FACTORS]
    columns += [(f"cum x{f:g}", cumulative[f]) for f in SCALING_FACTORS]
    print("level".rjust(6) + "".join(n.rjust(11) for n, _ in columns))
    for i, level in enumerate(levels):
        print(str(level).rjust(6)
              + "".join(_money(t[i]).rjust(11) for _, t in columns))


if __name__ == "__main__":
    main()
