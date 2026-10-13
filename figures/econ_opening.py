#!/usr/bin/env python3
"""The opening economy in a 32-player game: what to buy, what to research.

A player opens with 1,000 credits, a capital at 5 economy / 2 science on
50/50/50 natural resources, and five empty stars whose resources the map
rolled. Every cycle they choose how to split their credits between economy and
science, and every tick their science pushes one technology forward. This
study draws 32-player galaxies the way the live game does - `fronts_study.build`
is the game's own pipeline, settings from
`server/config/game/settings/official/32player_capital_elimination.json` - and
plays every one of the 32 openings on every map under every strategy in a
grid, tick for tick, to see which strategy earns the most by the end of cycle 5.

The rules, from the game, each named for the function it mirrors:

    playerCycleRewards.calculatePlayerCreditsEndOfCycleRewards
        income = 10 * economy + bankingReward
    playerCycleRewards._getBankingReward, bankingReward "standard"
        round(banking * 75 + 0.15 * banking * economy)
    player.deductCarrierUpkeepCost, carrierUpkeepCost "standard"
        3 credits per carrier per cycle; a player starts with one
    starUpgrade._calculateInfrastructureCost, developmentCost "standard" (x2)
        max(1, floor(base * 2 * (current + 1) / (terraformed / 100)))
        base 2.5 economy, 5 industry, 20 science; terraformed = natural + 5 * terraforming
    research.conductResearch
        every tick, progress[researching] += total science
    researchProgress.getRequiredResearchProgress
        banking, experimentation: 100 * level ("standard")
        terraforming: 50 * level * (level + 1) ("cumulative", factor 1)
    research.conductExperiments, experimentationReward "experimental"
        every cycle, floor(50 * X + 0.15 * X * science) to one of the 8
        technologies at random
    gameTick._processTick
        cycle payout and experiments happen before that tick's research, and
        a cycle is 20 ticks (galaxy.productionTicks)

What is held fixed: the player keeps their six starting stars and buys no
industry, carriers or specialists. Expansion is a real part of the first five
cycles and is not modelled; it adds fresh, cheap economy slots, which can only
make economy look better relative to science than it does here.

Purchases go to the cheapest slot available, which is what the game's own
bulk-upgrade does and is optimal for anything priced per level. A "strategy" is
therefore just two things: how many science to buy at each cycle boundary, and
which technologies to research in what order.

Figures, all in figures/:

    econ-opening-science.svg   cycle-5 income against science bought at the
                               start, one line per research order, on the
                               left; the same at cycle 10 on the right
    econ-opening-levels.svg    where the economy ends up at cycle 5, level
                               against the star's natural resources
    econ-opening-report.txt    the full tables, as printed by --report

Run:  python figures/econ_opening.py [--draws 100] [--horizon 10] [--report]
"""

from __future__ import annotations

import argparse
import itertools
import math
import multiprocessing
import random
import statistics
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fronts_study  # noqa: E402
from study_figs import GRID, GROUND, INK, MUTED, SERIES  # noqa: E402

FONT = "system-ui,-apple-system,sans-serif"
OUT = Path(__file__).resolve().parent

# --------------------------------------------------------------------------
# The rules, from the game
# --------------------------------------------------------------------------

CYCLE_TICKS = 20                         # galaxy.productionTicks, 32p template
BANKING_MULTIPLIER = 75                  # constants.player.bankingCycleRewardMultiplier
BANKING_ECONOMY_SHARE = 0.15             # _getBankingReward, "standard"
CARRIER_UPKEEP = 3                       # deductCarrierUpkeepCost, "standard"
STARTING_CARRIERS = 1

DEVELOPMENT_EXPENSE = 2                  # developmentCost "standard"
INFRASTRUCTURE_BASE = {"economy": 2.5, "industry": 5.0, "science": 20.0}
TERRAFORM_STEP = 5                       # star.calculateTerraformedResource

PROGRESS_MULTIPLIER = 50                 # constants.research.progressMultiplier
EXPERIMENT_MULTIPLIER = 1                # constants.research.experimentationMultiplier
EXPERIMENT_SCIENCE_SHARE = 0.15          # conductExperiments, "experimental"

# researchCosts x researchCostProgressions from the 32p template. Only three
# of these ever move income, but experimentation can land on any of the eight,
# and its overflow has to go somewhere.
TECHS = ("scanning", "hyperspace", "terraforming", "experimentation",
         "weapons", "banking", "manufacturing", "specialists")
RESEARCH_BASE = {t: 2 * PROGRESS_MULTIPLIER for t in TECHS}
RESEARCH_BASE["weapons"] = 4 * PROGRESS_MULTIPLIER          # "expensive"
RESEARCH_BASE["specialists"] = 4 * PROGRESS_MULTIPLIER
CUMULATIVE = {"terraforming", "manufacturing", "weapons", "specialists"}

STARTING_TECH = dict(fronts_study.TECHNOLOGIES)


def research_cost(tech: str, level: int) -> float:
    """researchProgress.getRequiredResearchProgress - the cost of the next level."""
    base = RESEARCH_BASE[tech]
    if tech in CUMULATIVE:
        return 0.5 * base * (level * (level + 1))     # scalingFactor 1.0
    return level * base


def infrastructure_cost(kind: str, current: int, natural: int, terraforming: int) -> int:
    """starUpgrade._calculateInfrastructureCost for one purchase on one star."""
    terraformed = natural + TERRAFORM_STEP * terraforming if natural > 0 else 0
    if terraformed <= 0:
        return 10 ** 9                     # dead in this channel: never bought
    return max(1, math.floor(INFRASTRUCTURE_BASE[kind] * DEVELOPMENT_EXPENSE
                             * (current + 1) / (terraformed / 100)))


def banking_reward(banking: int, economy: int) -> int:
    # JS Math.round rounds half up; Python's round() rounds half to even.
    return math.floor(banking * BANKING_MULTIPLIER
                      + BANKING_ECONOMY_SHARE * banking * economy + 0.5)


def experiment_points(experimentation: int, science: int) -> int:
    return math.floor(experimentation * PROGRESS_MULTIPLIER * EXPERIMENT_MULTIPLIER
                      + EXPERIMENT_SCIENCE_SHARE * experimentation * science)


# --------------------------------------------------------------------------
# Openings - one per player per map
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Opening:
    seed: str
    player: str
    stars: tuple[tuple[int, int, int, int], ...]   # (nr_econ, nr_sci, econ, sci)


def openings(draws: int, prefix: str = "econ") -> list[Opening]:
    """Every seat on every map, built by the game's own pipeline."""
    result = []
    for n in range(draws):
        seed = f"{prefix}:{n}"
        galaxy = fronts_study.build(seed)
        for player in galaxy["players"]:
            mine = [s for s in galaxy["stars"] if s["playerId"] == player["id"]]
            stars = tuple(
                (s["naturalResources"]["economy"], s["naturalResources"]["science"],
                 s["infrastructure"]["economy"], s["infrastructure"]["science"])
                for s in sorted(mine, key=lambda s: not s["homeStar"]))
            result.append(Opening(seed, player["id"], stars))
    return result


# --------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------

# A research order is a list of (technology, target level). The player works
# down it, skipping any target experimentation has already handed them, and
# researches banking forever once it is exhausted. "T2 B" reads: terraforming
# to 2, then banking.
ORDERS: dict[str, tuple[tuple[str, int], ...]] = {
    "none":     (("weapons", 99),),
    "B":        (),
    "T2 B":     (("terraforming", 2),),
    "T3 B":     (("terraforming", 3),),
    "B2 T2 B":  (("banking", 2), ("terraforming", 2)),
    "B3 T2 B":  (("banking", 3), ("terraforming", 2)),
    "X2 B":     (("experimentation", 2),),
    "X2 T2 B":  (("experimentation", 2), ("terraforming", 2)),
    "T2 X2 B":  (("terraforming", 2), ("experimentation", 2)),
}
ORDER_COLOURS = {"none": MUTED, "B": SERIES[0], "T2 B": SERIES[2],
                 "T3 B": "#7c4dbd", "B2 T2 B": SERIES[1], "B3 T2 B": "#a33b12",
                 "X2 B": SERIES[3], "X2 T2 B": SERIES[4], "T2 X2 B": SERIES[5]}

# A science schedule is how many science to buy at each cycle boundary, tick 0
# first. Everything not spent on science goes on economy, cheapest slot first.
Schedule = tuple[int, ...]


@dataclass
class Result:
    income: list[int]                   # per cycle, cycle 1 first
    economy: list[int]
    science: list[int]
    banking: list[int]
    terraforming: list[int]
    stars: tuple[tuple[int, int, int, int], ...]   # state at the horizon
    spent_science: list[int]            # credits on science, cumulative, per cycle
    spent_economy: list[int]


def simulate(opening: Opening, order: tuple[tuple[str, int], ...],
             schedule: Schedule, cycles: int, rng: random.Random,
             credits: int = fronts_study.STARTING_CREDITS) -> Result:
    """One opening, one strategy, tick for tick, to the end of `cycles`."""
    stars = [list(s) for s in opening.stars]
    level = dict(STARTING_TECH)
    progress = {t: 0.0 for t in TECHS}
    queue = list(order)

    def researching() -> str:
        while queue and level[queue[0][0]] >= queue[0][1]:
            queue.pop(0)
        return queue[0][0] if queue else "banking"

    def total(index: int) -> int:
        return sum(s[index] for s in stars)

    def buy(kind: str, index: int, nr_index: int, budget: int) -> int:
        """One purchase on the cheapest slot; returns the cost, or 0 if none fits."""
        best, best_cost = None, budget + 1
        for s in stars:
            c = infrastructure_cost(kind, s[index], s[nr_index], level["terraforming"])
            if c < best_cost:
                best, best_cost = s, c
        if best is None:
            return 0
        best[index] += 1
        return best_cost

    def spend(boundary: int) -> None:
        nonlocal credits
        wanted = schedule[boundary] if boundary < len(schedule) else 0
        for _ in range(wanted):
            cost = buy("science", 3, 1, credits)
            if not cost:
                break
            credits -= cost
            spent["science"] += cost
        while True:
            cost = buy("economy", 2, 0, credits)
            if not cost:
                break
            credits -= cost
            spent["economy"] += cost

    def level_up(tech: str) -> None:
        while progress[tech] >= research_cost(tech, level[tech]):
            progress[tech] -= research_cost(tech, level[tech])
            level[tech] += 1

    spent = {"science": 0, "economy": 0}
    income, economy, science, banking, terraforming = [], [], [], [], []
    spent_science, spent_economy = [], []
    spend(0)
    for tick in range(1, cycles * CYCLE_TICKS + 1):
        at_boundary = tick % CYCLE_TICKS == 0
        if at_boundary:
            # The levels recorded are the ones this payout was computed with.
            # A level that lands on this tick's research is one tick too late.
            e, s = total(2), total(3)
            paid = e * 10 + banking_reward(level["banking"], e)
            credits += paid - CARRIER_UPKEEP * STARTING_CARRIERS
            income.append(paid)
            economy.append(e)
            science.append(s)
            banking.append(level["banking"])
            terraforming.append(level["terraforming"])
            spent_science.append(spent["science"])
            spent_economy.append(spent["economy"])
            # conductExperiments: one of the eight, uniformly.
            tech = TECHS[rng.randrange(len(TECHS))]
            progress[tech] += experiment_points(level["experimentation"], s)
            level_up(tech)
        tech = researching()
        progress[tech] += total(3)
        level_up(tech)
        if at_boundary:
            spend(tick // CYCLE_TICKS)

    return Result(income, economy, science, banking, terraforming,
                  tuple(tuple(s) for s in stars), spent_science, spent_economy)


def experiment_rng(opening: Opening) -> random.Random:
    """Common random numbers: every strategy sees the same experiment rolls."""
    return random.Random(f"{opening.seed}:{opening.player}:experiments")


# --------------------------------------------------------------------------
# The grid
# --------------------------------------------------------------------------


_SEATS: list[Opening] = []
_CYCLES = 0
_AT = 0


def _init(seats: list[Opening], cycles: int, at: int) -> None:
    global _SEATS, _CYCLES, _AT
    _SEATS, _CYCLES, _AT = seats, cycles, at


def _run(key: tuple[str, Schedule]) -> tuple[tuple[str, Schedule], list[list[int]]]:
    """One strategy over every seat: six per-seat columns."""
    order = ORDERS[key[0]]
    columns: list[list[int]] = [[], [], [], [], [], []]
    for opening in _SEATS:
        r = simulate(opening, order, key[1], _CYCLES, experiment_rng(opening))
        for column, value in zip(columns, (r.income[_AT - 1], r.income[-1], r.economy[_AT - 1],
                                           r.science[_AT - 1], r.banking[_AT - 1],
                                           r.terraforming[_AT - 1])):
            column.append(value)
    return key, columns


def evaluate(samples: list[Opening], strategies: list[tuple[str, Schedule]],
             cycles: int, at: int, workers: int | None = None) -> dict[tuple[str, Schedule], dict]:
    """Every strategy on every opening. Returns per-strategy summaries.

    `at` is the cycle the ranking is done on. Income at the horizon is kept as
    well, so the same run can show how the answer moves with a longer view.
    """
    summary = {}
    per_opening: dict[int, list[tuple[int, tuple[str, Schedule]]]] = defaultdict(list)
    with multiprocessing.Pool(workers, _init, (samples, cycles, at)) as pool:
        results = pool.imap_unordered(_run, strategies, chunksize=2)
        for key, (incomes, horizon, econ, sci, bank, terra) in results:
            for i, v in enumerate(incomes):
                per_opening[i].append((v, key))
            summary[key] = {
            "mean": statistics.fmean(incomes),
            "median": statistics.median(incomes),
            "q1": statistics.quantiles(incomes, n=4)[0],
            "q3": statistics.quantiles(incomes, n=4)[2],
            "horizon_mean": statistics.fmean(horizon),
            "economy": statistics.fmean(econ),
            "science": statistics.fmean(sci),
            "banking": statistics.fmean(bank),
            "terraforming": statistics.fmean(terra),
            "incomes": incomes,
        }
    # How often each strategy is the best available for a seat, and how much
    # it leaves on the table when it is not.
    wins: Counter = Counter()
    regret: dict[tuple[str, Schedule], list[int]] = defaultdict(list)
    for i, rows in per_opening.items():
        best = max(v for v, _ in rows)
        for v, key in rows:
            regret[key].append(best - v)
            if v == best:
                wins[key] += 1
    for key in summary:
        summary[key]["wins"] = wins[key] / len(samples)
        summary[key]["regret"] = statistics.fmean(regret[key])
        summary[key]["regret_max"] = max(regret[key])
    return summary


def science_first(k: int) -> Schedule:
    return (k,)


# --------------------------------------------------------------------------
# Drawing
# --------------------------------------------------------------------------


def _t(x, y, s, size=12, fill=INK, anchor="start", weight=400):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
            f'font-weight="{weight}" text-anchor="{anchor}">{s}</text>')


def _svg(w, h, body, title=""):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" '
            f'width="100%" font-family="{FONT}" role="img" aria-label="{title}">'
            f'<rect width="{w:.0f}" height="{h:.0f}" fill="{GROUND}"/>{body}</svg>')


def _panel(body: list[str], x0: float, y0: float, w: float, h: float,
           title: str, xs: list[int], series: list[tuple[str, str, list[float]]],
           y_lo: float, y_hi: float, y_step: float, x_label: str) -> None:
    """A line chart with a point per x, each line labelled at its end."""
    left, right, top, bottom = 52.0, 70.0, 30.0, 40.0
    pw, ph = w - left - right, h - top - bottom

    def px(x: int) -> float:
        return x0 + left + (x - xs[0]) / (xs[-1] - xs[0]) * pw

    def py(v: float) -> float:
        return y0 + top + ph - (v - y_lo) / (y_hi - y_lo) * ph

    body.append(_t(x0, y0 + 12, title, 13, INK, weight=600))
    v = y_lo
    while v <= y_hi + 1e-6:
        y = py(v)
        body.append(f'<line x1="{x0 + left:.1f}" y1="{y:.1f}" x2="{x0 + left + pw:.1f}" '
                    f'y2="{y:.1f}" stroke="{GRID}"/>')
        body.append(_t(x0 + left - 8, y + 4, f"{v:,.0f}", 11, MUTED, "end"))
        v += y_step
    for x in xs:
        body.append(_t(px(x), y0 + top + ph + 18, str(x), 11, MUTED, "middle"))
    body.append(f'<line x1="{x0 + left:.1f}" y1="{y0 + top + ph:.1f}" '
                f'x2="{x0 + left + pw:.1f}" y2="{y0 + top + ph:.1f}" stroke="{MUTED}"/>')
    body.append(_t(x0 + left + pw / 2, y0 + top + ph + 34, x_label, 11.5, MUTED, "middle"))

    # End labels are nudged apart so the nine lines stay readable where they
    # bunch, in order of their final value.
    ends = sorted(((vals[-1], label, colour) for label, colour, vals in series),
                  key=lambda e: -e[0])
    placed: list[float] = []
    for value, label, colour in ends:
        y = py(value)
        for other in placed:
            if abs(y - other) < 13:
                y = other + 13
        placed.append(y)
        body.append(_t(px(xs[-1]) + 8, y + 4, label, 11, colour, weight=600))

    for label, colour, vals in series:
        points = [(px(x), py(v)) for x, v in zip(xs, vals)]
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
        width = 2.6 if label == "B" else 1.8
        body.append(f'<polyline points="{pts}" fill="none" stroke="{colour}" '
                    f'stroke-width="{width}" stroke-linejoin="round" stroke-linecap="round"/>')
        for x, y in points:
            body.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.8" fill="{colour}" '
                        f'stroke="{GROUND}" stroke-width="1.2"/>')


def science_figure(summary: dict, ks: list[int], at: int, horizon: int,
                   draws: int, seats: int) -> str:
    """Side by side: the same grid read at cycle `at` and at the horizon."""
    width, height = 980.0, 430.0
    body = [_t(0, 20,
               f"Income at the end of a cycle against science bought at tick 0 - "
               f"{draws} maps, {seats:,} seats, mean over seats", 14, INK, weight=600),
            _t(0, 38, "Each line is a research order: B banking, T terraforming, "
                      "X experimentation; the number is the level reached before "
                      "moving on. All credits not spent on science buy economy.",
               11.5, MUTED)]
    orders = [o for o in ORDERS if o != "none"] + ["none"]
    for panel, (cycle, key) in enumerate(((at, "mean"), (horizon, "horizon_mean"))):
        series = []
        for o in orders:
            vals = [summary[(o, science_first(k))][key] for k in ks]
            series.append((o, ORDER_COLOURS[o], vals))
        flat = [v for _, _, vals in series for v in vals]
        step = 100 if max(flat) - min(flat) < 900 else 200
        lo = math.floor(min(flat) / step) * step
        hi = math.ceil(max(flat) / step) * step
        _panel(body, panel * width / 2, 56, width / 2, height - 56,
               f"credits per cycle at cycle {cycle}", ks, series, lo, hi, step,
               "science bought at tick 0")
    return _svg(width, height, "".join(body), "Opening income against science and research order")


def levels_figure(points: list[tuple[int, int]], at: int, price: float,
                  terraforming: float, draws: int, seats: int) -> str:
    """Economy level at cycle `at` against the star's natural economy.

    Every star of every seat under the winning strategy is a dot; the line is
    the rule that produces them, level = price * terraformed / 500, at the
    marginal price the average seat was paying by then.
    """
    width, height = 820.0, 440.0
    left, right, top, bottom = 60.0, 30.0, 74.0, 52.0
    pw, ph = width - left - right, height - top - bottom
    x_hi = 150
    y_hi = max(l for _, l in points) + 1

    def px(n: float) -> float:
        return left + n / x_hi * pw

    def py(l: float) -> float:
        return top + ph - l / y_hi * ph

    body = [_t(0, 20, f"Economy per star at cycle {at} under the best strategy - "
                      f"{draws} maps, {seats:,} seats", 14, INK, weight=600),
            _t(0, 38, "One dot per star, sized by how many stars sit there. The line is the "
                      "price rule: build wherever", 11.5, MUTED),
            _t(0, 53, "level / (NR + 5 x terraforming) is smallest, so level rises in step "
                      "with resources.", 11.5, MUTED)]
    for l in range(0, y_hi + 1, 2):
        y = py(l)
        body.append(f'<line x1="{left:.1f}" y1="{y:.1f}" x2="{left + pw:.1f}" y2="{y:.1f}" stroke="{GRID}"/>')
        body.append(_t(left - 8, y + 4, str(l), 11, MUTED, "end"))
    for n in range(0, x_hi + 1, 25):
        x = px(n)
        body.append(f'<line x1="{x:.1f}" y1="{top:.1f}" x2="{x:.1f}" y2="{top + ph:.1f}" stroke="{GRID}"/>')
        body.append(_t(x, top + ph + 18, str(n), 11, MUTED, "middle"))
    body.append(_t(left + pw / 2, top + ph + 38, "natural economy resources of the star",
                   11.5, MUTED, "middle"))
    body.append(f'<text x="14" y="{top + ph / 2:.1f}" font-size="11.5" fill="{MUTED}" '
                f'text-anchor="middle" transform="rotate(-90 14 {top + ph / 2:.1f})">economy</text>')

    counts = Counter(points)
    for (n, l), c in sorted(counts.items()):
        r = 1.0 + 0.55 * math.log(c, 2) if c > 1 else 1.0
        body.append(f'<circle cx="{px(n):.1f}" cy="{py(l):.1f}" r="{r:.1f}" '
                    f'fill="{SERIES[0]}" fill-opacity="0.45"/>')
    rule = [(n, min(y_hi, (n + TERRAFORM_STEP * terraforming) * price / 500))
            for n in range(0, x_hi + 1, 5)]
    pts = " ".join(f"{px(n):.1f},{py(l):.1f}" for n, l in rule)
    body.append(f'<polyline points="{pts}" fill="none" stroke="{SERIES[1]}" stroke-width="2" '
                f'stroke-dasharray="6 4"/>')
    body.append(_t(px(x_hi) - 6, py(rule[-1][1]) - 8,
                   f"level = {price:.0f} x (NR + {TERRAFORM_STEP * terraforming:.0f}) / 500",
                   11, SERIES[1], "end", weight=600))
    return _svg(width, height, "".join(body), "Economy level against natural resources")


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------


def label(key: tuple[str, Schedule]) -> str:
    order, schedule = key
    sched = "+".join(str(k) for k in schedule) if any(schedule) else "0"
    return f"{order:<9} sci {sched}"


def print_table(summary: dict, keys: list, at: int, horizon: int, top: int | None = None) -> None:
    rows = sorted(keys, key=lambda k: -summary[k]["mean"])
    if top:
        rows = rows[:top]
    print(f"{'strategy':<22} {'mean':>6} {'median':>6} {'q1-q3':>11} {'c' + str(horizon):>6} "
          f"{'econ':>5} {'sci':>4} {'bank':>5} {'terra':>5} {'wins':>5} {'regret':>7}")
    for k in rows:
        s = summary[k]
        print(f"{label(k):<22} {s['mean']:>6.0f} {s['median']:>6.0f} "
              f"{s['q1']:>5.0f}-{s['q3']:<5.0f} {s['horizon_mean']:>6.0f} "
              f"{s['economy']:>5.1f} {s['science']:>4.1f} {s['banking']:>5.2f} "
              f"{s['terraforming']:>5.2f} {s['wins'] * 100:>4.0f}% {s['regret']:>7.1f}")


def price_table(terraforming: int = 1) -> None:
    """Which economy level a star of given resources justifies at a given price."""
    prices = (25, 50, 75, 100, 125, 150)
    nrs = (10, 15, 20, 25, 30, 40, 50, 75, 100, 150)
    print(f"\nEconomy level to build up to, by the price of your next economy "
          f"(terraforming {terraforming}):")
    print(f"{'NR':>5} " + " ".join(f"{p:>5}c" for p in prices))
    for n in nrs:
        levels = []
        for p in prices:
            l = 0
            while infrastructure_cost("economy", l, n, terraforming) <= p:
                l += 1
            levels.append(l)
        print(f"{n:>5} " + " ".join(f"{l:>6}" for l in levels))


def science_price_table(terraforming: int = 1) -> None:
    print(f"\nPrice of the next science on a star (terraforming {terraforming}):")
    nrs = (10, 15, 20, 25, 30, 40, 50, 75, 100, 150)
    print(f"{'NR':>5} " + " ".join(f"{'#' + str(l + 1):>5}" for l in range(4)))
    for n in nrs:
        print(f"{n:>5} " + " ".join(f"{infrastructure_cost('science', l, n, terraforming):>5}"
                                    for l in range(4)))
    print("capital (NR 50, already at 2): "
          + ", ".join(f"#{l + 1} {infrastructure_cost('science', l, 50, terraforming)}"
                      for l in range(2, 5)))


# --------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--draws", type=int, default=100, help="maps to draw")
    parser.add_argument("--at", type=int, default=5, help="cycle the ranking is done on")
    parser.add_argument("--horizon", type=int, default=10,
                        help="cycles to simulate; income here is reported alongside")
    parser.add_argument("--max-science", type=int, default=6,
                        help="largest tick-0 science purchase in the grid")
    parser.add_argument("--report", action="store_true", help="print the full tables")
    parser.add_argument("--no-figures", action="store_true")
    args = parser.parse_args()

    t0 = time.time()
    seats = openings(args.draws)
    print(f"{args.draws} maps, {len(seats)} seats, built in {time.time() - t0:.1f}s")

    # Stage 1: science bought at tick 0, against every research order.
    ks = list(range(args.max_science + 1))
    grid = [(o, science_first(k)) for o in ORDERS for k in ks]
    t0 = time.time()
    summary = evaluate(seats, grid, args.horizon, args.at)
    print(f"stage 1: {len(grid)} strategies in {time.time() - t0:.1f}s")
    print(f"\nAll strategies, ranked on mean income at cycle {args.at}:")
    print_table(summary, grid, args.at, args.horizon, top=None if args.report else 12)

    # Stage 2: spread the science over the boundaries before the ranking cycle,
    # for the two orders that placed best. Buying later contributes fewer ticks
    # of research, but even a science bought after the cycle-4 payout has 19
    # ticks to tip a level over the line before the cycle-5 one.
    best_orders = []
    for o in sorted(ORDERS, key=lambda o: -max(summary[(o, science_first(k))]["mean"] for k in ks)):
        if o not in best_orders:
            best_orders.append(o)
        if len(best_orders) == 2:
            break
    schedules = [s for s in itertools.product(range(5), range(4), range(3), range(2), range(2))
                 if sum(s) <= 6]
    stage2 = [(o, s) for o in best_orders for s in schedules]
    t0 = time.time()
    summary2 = evaluate(seats, stage2, args.horizon, args.at)
    print(f"\nstage 2: {len(stage2)} strategies in {time.time() - t0:.1f}s")
    print(f"Science spread over cycle boundaries (tick 0 + c1 + c2 + c3 + c4), "
          f"ranked on mean income at cycle {args.at}:")
    print_table(summary2, stage2, args.at, args.horizon, top=None if args.report else 15)

    best = max(stage2, key=lambda k: summary2[k]["mean"])
    print(f"\nBest: {label(best)}  mean {summary2[best]['mean']:.0f} at cycle {args.at}, "
          f"{summary2[best]['horizon_mean']:.0f} at cycle {args.horizon}")

    # Where the economy lands under the best strategy, star by star, and the
    # price the average seat was paying for its last economy of cycle at-1.
    points: list[tuple[int, int]] = []
    last_prices: list[int] = []
    sci_placement: Counter = Counter()
    share_start: list[float] = []
    share_all: list[float] = []
    for opening in seats:
        r = simulate(opening, ORDERS[best[0]], best[1], args.at, experiment_rng(opening))
        terra = r.terraforming[-1]
        # Spending recorded at cycle 1 is the tick-0 purchase; at cycle `at`
        # it is everything that could still count towards that payout.
        share_start.append(r.spent_science[0] / (r.spent_science[0] + r.spent_economy[0]))
        share_all.append(r.spent_science[-1] / (r.spent_science[-1] + r.spent_economy[-1]))
        for index, (nr_e, nr_s, econ, sci) in enumerate(r.stars):
            points.append((nr_e, econ))
            bought = sci - fronts_study.STARTING_INFRASTRUCTURE["science"] if index == 0 else sci
            sci_placement["capital" if index == 0 else "other star"] += bought
        # The most expensive economy bought: the marginal price at the horizon.
        last_prices.append(max(infrastructure_cost("economy", econ - 1, nr_e, terra)
                               for nr_e, _, econ, _ in r.stars if econ))
    price = statistics.median(last_prices)
    terra_mean = summary2[best]["terraforming"]
    print(f"Marginal economy price by cycle {args.at}: median {price:.0f} credits "
          f"(q1-q3 {statistics.quantiles(last_prices, n=4)[0]:.0f}-"
          f"{statistics.quantiles(last_prices, n=4)[2]:.0f})")
    print(f"Where bought science went: {dict(sci_placement)}")
    print(f"Share of credits spent on science: at tick 0 {statistics.fmean(share_start) * 100:.0f}% "
          f"(q1-q3 {statistics.quantiles(share_start, n=4)[0] * 100:.0f}-"
          f"{statistics.quantiles(share_start, n=4)[2] * 100:.0f}%), "
          f"over everything spent before the cycle-{args.at} payout "
          f"{statistics.fmean(share_all) * 100:.0f}%")

    by_nr: dict[int, list[int]] = defaultdict(list)
    for n, l in points:
        by_nr[n].append(l)
    print(f"\nEconomy level at cycle {args.at} by natural economy resources (best strategy):")
    bands = ((10, 19), (20, 29), (30, 39), (40, 49), (50, 50), (51, 100), (101, 150))
    for lo, hi in bands:
        ls = [l for n, l in points if lo <= n <= hi]
        if ls:
            print(f"  NR {lo:>3}-{hi:<3}: mean {statistics.fmean(ls):.1f}, "
                  f"range {min(ls)}-{max(ls)}  ({len(ls)} stars)")

    price_table(1)
    price_table(2)
    science_price_table(1)

    if not args.no_figures:
        (OUT / "econ-opening-science.svg").write_text(
            science_figure(summary, ks, args.at, args.horizon, args.draws, len(seats)),
            encoding="utf-8")
        (OUT / "econ-opening-levels.svg").write_text(
            levels_figure(points, args.at, price, terra_mean, args.draws, len(seats)),
            encoding="utf-8")
        print("\nwrote figures/econ-opening-science.svg, figures/econ-opening-levels.svg")


if __name__ == "__main__":
    main()
