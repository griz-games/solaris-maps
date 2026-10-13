#!/usr/bin/env python3
"""The opening again, but for ships: expand, build, and research for a fleet.

The companion to `econ_opening.py`. Same 32-player galaxies from the game's own
pipeline, same tick-for-tick rules, but the objective is the number of ships
produced by a horizon - cycle 5, 10 or 20 - and the player is allowed to do
what players actually do: send carriers one star out from what they hold,
claim what is nearer to them than to anyone else, and build on it.

The horizon is the whole question. On five cycles nothing that compounds can
pay back - an economy bought at tick 0 returns four payouts before the last
purchase that can still produce, and banking, terraforming and manufacturing 3
all land after the end - so the five-cycle optimum is carriers and cheap
industry and nothing else. The same search on twenty cycles wants economy and
science, and this study exists to say how much, and when the switch happens.

Rules added to those in econ_opening, each named for what it mirrors:

    ship.calculateStarShipsByTicks
        every tick, every owned star adds industry * (manufacturing + 5) / 20
        ships, rounded to 2 dp (galaxy.productionTicks is 20)
    starUpgrade.calculateCarrierCost, carrierCost "standard"
        2 * 10 + 5 = 25 credits, and the star must have a ship to put in it
    carrierTravel.getDistancePerTick, specialGalaxy.carrierSpeed 20
        a hop of d units lands ceil(d / 20) ticks after the carrier leaves
    distance.getHyperspaceDistance
        (hyperspace + 1.5) * 50 units; a carrier may only target a star in range
        of the one it is at
    starCapture.captureStar
        an unowned star has no ships; landing on it takes it, with 0 ships and
        0 infrastructure, and no credits change hands
    player.createHomeStarCarrier
        the player starts with one carrier, at the capital

Territory is the player's Voronoi cell: every star nearer their capital than
any other capital. That is where two players expanding towards each other
meet, and it is where "until they reach another player" stops the carriers.
Carriers always go for the unclaimed star in the cell that is fewest ticks
away by hyperspace hops through stars in the cell; a human queuing waypoints
does the same thing. No warp gates, no wormholes, no combat, no specialists,
and - the big one on a long horizon - no growth past the cell.

A strategy has five parts:

    carriers    extra carriers bought at tick 0, spread over the starting
                stars nearest to unclaimed ground
    ceiling     the most to pay for one industry while stars are still being
                claimed. Cheap industry keeps arriving with every capture, so
                a player who spends everything on the capital at tick 0 pays
                109 for what a fresh star sells at 28. Lifted once the cell is
                full, and at the last cycle boundary regardless
    theta       buy economy at a cycle boundary only while it costs no more
                than `theta` per payout it can still return before the last
                boundary at which credits can be spent. A payback rule: 10
                means it must repay its price in face value, 5 in half the
                time it has left
    science     the share of each boundary's credits spent on science, before
                anything else, cheapest slot first
    order       research order, as in econ_opening: M manufacturing,
                T terraforming, B banking, H hyperspace, X experimentation;
                `robin` cycles B, M, T a level at a time

Each horizon is searched by coordinate descent from a sensible start, then
every axis is swept once more through the optimum so the report can say how
much each choice is worth on its own. The optima are then all played on the
longest horizon, each planning for its own, to show what a short horizon costs
later and what a long one costs early.

Figures, all in figures/:

    ship-opening-axes-c<N>.svg   ships by the horizon along each strategy axis
                                 through that horizon's optimum
    ship-opening-horizons.svg    the optima played over the longest horizon:
                                 ships, industry, economy, science

Run:  python figures/ship_opening.py [--draws 100] [--horizons 5 10 20] [--report]
"""

from __future__ import annotations

import argparse
import heapq
import math
import multiprocessing
import random
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fronts_study  # noqa: E402
from econ_opening import (CARRIER_UPKEEP, CYCLE_TICKS, STARTING_TECH, TECHS,  # noqa: E402
                          banking_reward, experiment_points, experiment_rng,
                          infrastructure_cost, research_cost)
from study_figs import GRID, GROUND, INK, MUTED, SERIES  # noqa: E402

FONT = "system-ui,-apple-system,sans-serif"
OUT = Path(__file__).resolve().parent

# --------------------------------------------------------------------------
# The rules, from the game
# --------------------------------------------------------------------------

CARRIER_COST = 2 * 10 + 5                # calculateCarrierCost, "standard"
CARRIER_SPEED = 20.0                     # specialGalaxy.carrierSpeed, 32p template
LIGHT_YEAR = 50.0
INF = float("inf")


def hyperspace_range(level: int) -> float:
    return (level + 1.5) * LIGHT_YEAR


def hop_ticks(distance: float) -> int:
    return max(1, math.ceil(distance / CARRIER_SPEED))


def ships_per_tick(industry: int, manufacturing: int) -> float:
    # +(x).toFixed(2) - JS rounds half away from zero here; the values are
    # multiples of 0.05 so the difference from Python's round() is moot.
    return round(industry * (manufacturing + 5) / CYCLE_TICKS, 2)


# --------------------------------------------------------------------------
# Seats - a player's starting stars plus the cell they can claim
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Star:
    x: float
    y: float
    nr: tuple[int, int, int]            # economy, industry, science
    owned: bool                         # at tick 0
    capital: bool


@dataclass(frozen=True)
class Seat:
    seed: str
    player: str
    stars: tuple[Star, ...]
    distance: tuple[tuple[float, ...], ...]


def seats(draws: int, prefix: str = "econ") -> list[Seat]:
    """Every seat on every map. Same seeds as econ_opening, same galaxies."""
    result = []
    for n in range(draws):
        seed = f"{prefix}:{n}"
        galaxy = fronts_study.build(seed)
        stars = galaxy["stars"]
        capitals = {s["playerId"]: (s["location"]["x"], s["location"]["y"])
                    for s in stars if s.get("homeStar")}
        # Voronoi by capital: the cell is everything nearer to this capital
        # than to any other. Starting stars belong to their player regardless.
        cell: dict[str, list[dict]] = defaultdict(list)
        for s in stars:
            x, y = s["location"]["x"], s["location"]["y"]
            nearest = min(capitals, key=lambda p: (capitals[p][0] - x) ** 2
                                                  + (capitals[p][1] - y) ** 2)
            owner = s["playerId"]
            cell[owner if owner is not None else nearest].append(s)
        for player in galaxy["players"]:
            mine = sorted(cell[player["id"]], key=lambda s: (not s.get("homeStar"),
                                                             s["playerId"] is None))
            packed = tuple(Star(s["location"]["x"], s["location"]["y"],
                                (s["naturalResources"]["economy"],
                                 s["naturalResources"]["industry"],
                                 s["naturalResources"]["science"]),
                                s["playerId"] is not None, bool(s.get("homeStar")))
                           for s in mine)
            dist = tuple(tuple(math.hypot(a.x - b.x, a.y - b.y) for b in packed)
                         for a in packed)
            result.append(Seat(seed, player["id"], packed, dist))
    return result


# --------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------


def _robin(levels: int = 12, techs=("banking", "manufacturing", "terraforming"),
           first: tuple[tuple[str, int], ...] = ()) -> tuple[tuple[str, int], ...]:
    return first + tuple((tech, level) for level in range(2, levels + 1)
                         for tech in techs) + (("banking", 99),)


# Every order ends in a technology researched for good (level 99); the player
# only falls back to banking if that ever runs out.
ORDERS: dict[str, tuple[tuple[str, int], ...]] = {
    "none":          (("weapons", 99),),
    "M":             (("manufacturing", 99),),
    "B":             (("banking", 99),),
    "T":             (("terraforming", 99),),
    "H3 M":          (("hyperspace", 3), ("manufacturing", 99)),
    "M2 B":          (("manufacturing", 2), ("banking", 99)),
    "M2 T2 M":       (("manufacturing", 2), ("terraforming", 2), ("manufacturing", 99)),
    "B3 M":          (("banking", 3), ("manufacturing", 99)),
    "M2 T2 B":       (("manufacturing", 2), ("terraforming", 2), ("banking", 99)),
    "T2 B3 M3 B":    (("terraforming", 2), ("banking", 3), ("manufacturing", 3), ("banking", 99)),
    "B3 T2 M3 B":    (("banking", 3), ("terraforming", 2), ("manufacturing", 3), ("banking", 99)),
    "M2 B3 T2 M3 B": (("manufacturing", 2), ("banking", 3), ("terraforming", 2),
                      ("manufacturing", 3), ("banking", 99)),
    "B4 M3 T3 B":    (("banking", 4), ("manufacturing", 3), ("terraforming", 3), ("banking", 99)),
    "X2 B3 M3 B":    (("experimentation", 2), ("banking", 3), ("manufacturing", 3), ("banking", 99)),
    "robin":         _robin(),
    # Weapons in the rotation, for a game with neighbours: every level in turn;
    # weapons to 2 before the rotation starts; weapons twice per round.
    "robin W":       _robin(techs=("weapons", "banking", "manufacturing", "terraforming")),
    "W2 robin W":    _robin(techs=("weapons", "banking", "manufacturing", "terraforming"),
                            first=(("weapons", 2),)),
    "robin WW":      tuple(x for level in range(2, 13)
                           for x in (("weapons", 2 * level - 2), ("banking", level),
                                     ("weapons", 2 * level - 1), ("manufacturing", level),
                                     ("terraforming", level))) + (("banking", 99),),
}


@dataclass(frozen=True)
class Strategy:
    carriers: int          # extra carriers at tick 0
    ceiling: float         # max price for an industry while claiming
    theta: float           # economy price per payout it can still make
    science: float         # share of each boundary's credits on science
    order: str

    def label(self) -> str:
        ceiling = "none" if self.ceiling == INF else f"{self.ceiling:.0f}"
        return (f"carriers +{self.carriers}, ceiling {ceiling}, theta {self.theta:g}, "
                f"sci {self.science * 100:.0f}%, {self.order}")


AXES: dict[str, list] = {
    "carriers": [0, 1, 2, 3, 4],
    "ceiling": [30.0, 45.0, 60.0, 90.0, INF],
    "theta": [0.0, 2.5, 5.0, 10.0, 15.0, 20.0],
    "science": [0.0, 0.05, 0.10, 0.15, 0.20, 0.30],
    "order": list(ORDERS),
}
START = Strategy(carriers=2, ceiling=60.0, theta=5.0, science=0.05, order="M2 B")
NAIVE = Strategy(carriers=0, ceiling=INF, theta=0.0, science=0.0, order="M")


@dataclass
class Result:
    ships: float                        # produced over ticks 1..horizon
    per_cycle: list[tuple[float, int, int, int, int, int]]
    #   ships so far, industry, economy, science, stars held, credits unspent
    claimed: int
    claim_done: int | None              # tick the cell was full, if it was
    manufacturing: int
    banking: int
    terraforming: int
    weapons: int
    spent: dict[str, int]
    spent_at: list[dict[str, int]]      # cumulative, after the tick-0 purchases, then each boundary
    levels_at: list[tuple[int, int, int]]   # economy, industry, science bought so far, same points


def simulate(seat: Seat, strategy: Strategy, rng: random.Random,
             cycles: int, plan: int | None = None) -> Result:
    """One seat, one strategy, `cycles` cycles. `plan` is the horizon the
    player believes in, in cycles, when it differs from the one simulated."""
    horizon = cycles * CYCLE_TICKS
    plan_ticks = (plan or cycles) * CYCLE_TICKS
    stars = seat.stars
    dist = seat.distance
    n = len(stars)
    owned = [s.owned for s in stars]
    infra = [[0, 0, 0] for _ in stars]     # economy, industry, science
    ships = [0.0] * n
    for i, s in enumerate(stars):
        if s.capital:
            infra[i] = [fronts_study.STARTING_INFRASTRUCTURE[k]
                        for k in ("economy", "industry", "science")]
        if s.owned:
            ships[i] = fronts_study.STARTING_SHIPS
    level = dict(STARTING_TECH)
    progress = {t: 0.0 for t in TECHS}
    queue = list(ORDERS[strategy.order])
    credits = fronts_study.STARTING_CREDITS
    spent = {"economy": 0, "industry": 0, "science": 0, "carriers": 0}
    produced = 0.0
    claim_done: int | None = None
    # Running totals, so a tick costs a handful of operations rather than a
    # pass over every star.
    prod = [0.0] * n
    prod_total = 0.0
    total = [0, 0, 0]
    for i in range(n):
        if owned[i]:
            for k in range(3):
                total[k] += infra[i][k]
            prod[i] = ships_per_tick(infra[i][1], level["manufacturing"])
            prod_total += prod[i]

    # Carriers: [star index or None, arrival tick, remaining path, target]
    carriers: list[list] = []
    targeted: set[int] = set()

    def researching() -> str:
        while queue and level[queue[0][0]] >= queue[0][1]:
            queue.pop(0)
        return queue[0][0] if queue else "banking"

    def level_up(tech: str) -> None:
        nonlocal prod_total
        while progress[tech] >= research_cost(tech, level[tech]):
            progress[tech] -= research_cost(tech, level[tech])
            level[tech] += 1
            if tech == "manufacturing":
                for i in range(n):
                    if owned[i] and infra[i][1]:
                        prod[i] = ships_per_tick(infra[i][1], level[tech])
                prod_total = sum(prod)

    def unclaimed() -> list[int]:
        return [i for i in range(n) if not owned[i]]

    def paths_from(source: int) -> tuple[list[float], list[int]]:
        """Dijkstra in ticks over hyperspace hops between stars in the cell."""
        reach = hyperspace_range(level["hyperspace"])
        best = [INF] * n
        prev = [-1] * n
        best[source] = 0.0
        heap = [(0.0, source)]
        while heap:
            d, i = heapq.heappop(heap)
            if d > best[i]:
                continue
            row = dist[i]
            for j in range(n):
                if j == i or row[j] > reach:
                    continue
                nd = d + hop_ticks(row[j])
                if nd < best[j]:
                    best[j] = nd
                    prev[j] = i
                    heapq.heappush(heap, (nd, j))
        return best, prev

    def launch(carrier: list, tick: int) -> None:
        nxt = carrier[2].pop(0)
        carrier[1] = tick + hop_ticks(dist[carrier[0]][nxt])
        carrier[0] = None
        carrier.append(nxt)

    def retarget(carrier: list, tick: int) -> None:
        """Point an idle carrier at the nearest unclaimed star nobody else has."""
        here = carrier[0]
        best, prev = paths_from(here)
        options = [i for i in unclaimed() if i not in targeted and best[i] < INF]
        if not options:
            carrier[2] = []
            carrier[3] = None
            return
        target = min(options, key=lambda i: (best[i], dist[here][i]))
        path = []
        i = target
        while i != here:
            path.append(i)
            i = prev[i]
        path.reverse()
        carrier[2] = path
        carrier[3] = target
        targeted.add(target)
        launch(carrier, tick)

    def buy(kind: int, budget: float, limit: float = INF) -> int:
        """One purchase on the cheapest owned slot under `limit`; 0 if none."""
        nonlocal prod_total
        best_i, best_cost = -1, min(budget, limit) + 1
        for i in range(n):
            if not owned[i]:
                continue
            c = infrastructure_cost(("economy", "industry", "science")[kind],
                                    infra[i][kind], stars[i].nr[kind], level["terraforming"])
            if c < best_cost:
                best_i, best_cost = i, c
        if best_i < 0:
            return 0
        infra[best_i][kind] += 1
        total[kind] += 1
        if kind == 1:
            made = ships_per_tick(infra[best_i][1], level["manufacturing"])
            prod_total += made - prod[best_i]
            prod[best_i] = made
        return best_cost

    def spend_industry(tick: int) -> None:
        nonlocal credits
        limit = strategy.ceiling
        if claim_done is not None or tick >= plan_ticks - CYCLE_TICKS:
            limit = INF
        while True:
            cost = buy(1, credits, limit)
            if not cost:
                break
            credits -= cost
            spent["industry"] += cost

    def spend_boundary(boundary: int) -> None:
        nonlocal credits
        # Science first, from its share of what is in hand.
        budget = credits * strategy.science
        while budget > 0:
            cost = buy(2, budget)
            if not cost:
                break
            budget -= cost
            credits -= cost
            spent["science"] += cost
        # Economy that can still pay for itself: `theta` per payout that lands
        # before the last boundary at which credits can be spent.
        returns = plan_ticks // CYCLE_TICKS - 1 - boundary
        if returns > 0 and strategy.theta > 0:
            while True:
                cost = buy(0, credits, strategy.theta * returns)
                if not cost:
                    break
                credits -= cost
                spent["economy"] += cost
        spend_industry(boundary * CYCLE_TICKS)

    # Tick 0: the home carrier, the extra carriers, first purchases, first orders.
    capital = next(i for i, s in enumerate(stars) if s.capital)
    carriers.append([capital, 0, [], None])
    ships[capital] -= 1
    for _ in range(strategy.carriers):
        if credits < CARRIER_COST:
            break
        # Built where it is nearest to unclaimed ground nobody is heading for.
        free = [i for i in unclaimed() if i not in targeted]
        if not free:
            break
        homes = [i for i in range(n) if owned[i] and ships[i] >= 1]
        home = min(homes, key=lambda i: min(dist[i][j] for j in free))
        carriers.append([home, 0, [], None])
        ships[home] -= 1
        credits -= CARRIER_COST
        spent["carriers"] += CARRIER_COST
        retarget(carriers[-1], 0)
    retarget(carriers[0], 0)
    spend_boundary(0)
    per_cycle = []
    spent_at = [dict(spent)]
    levels_at = [tuple(total)]

    for tick in range(1, horizon + 1):
        # _moveCarriers: arrivals, then production.
        newly_claimed = False
        for c in carriers:
            if c[0] is None and c[1] == tick:
                c[0] = c.pop()
                if not owned[c[0]]:
                    owned[c[0]] = True
                    targeted.discard(c[0])
                    newly_claimed = True
                if c[2]:
                    launch(c, tick)
                else:
                    c[3] = None
                    retarget(c, tick)
        # The cell counts as full when no carrier can find anything left to
        # claim - a star marooned beyond hyperspace range does not keep the
        # price ceiling pinned.
        if claim_done is None and all(c[0] is not None and c[3] is None for c in carriers):
            claim_done = tick
        produced += prod_total

        at_boundary = tick % CYCLE_TICKS == 0
        if at_boundary:
            credits += total[0] * 10 + banking_reward(level["banking"], total[0])
            credits -= CARRIER_UPKEEP * len(carriers)
            tech = TECHS[rng.randrange(len(TECHS))]
            progress[tech] += experiment_points(level["experimentation"], total[2])
            level_up(tech)

        before = level["hyperspace"]
        tech = researching()
        progress[tech] += total[2]
        level_up(tech)
        if level["hyperspace"] != before:
            for c in carriers:
                if c[0] is not None and c[3] is None:
                    retarget(c, tick)

        if at_boundary:
            spend_boundary(tick // CYCLE_TICKS)
            per_cycle.append((produced, total[1], total[0], total[2], sum(owned), int(credits)))
            spent_at.append(dict(spent))
            levels_at.append(tuple(total))
        elif newly_claimed:
            spend_industry(tick)

    return Result(produced, per_cycle, sum(owned) - sum(s.owned for s in stars),
                  claim_done, level["manufacturing"], level["banking"],
                  level["terraforming"], level["weapons"], spent, spent_at, levels_at)


# --------------------------------------------------------------------------
# Search
# --------------------------------------------------------------------------

_SEATS: list[Seat] = []


def _init(all_seats: list[Seat]) -> None:
    global _SEATS
    _SEATS = all_seats


def _run(job: tuple[Strategy, int, int | None]) -> tuple[tuple, list[Result]]:
    strategy, cycles, plan = job
    return job, [simulate(seat, strategy, experiment_rng(seat), cycles, plan) for seat in _SEATS]


def summarise(results: list[Result]) -> dict:
    ships = [r.ships for r in results]
    done = [r.claim_done for r in results if r.claim_done is not None]
    last = [r.per_cycle[-1] for r in results]
    return {
        "mean": statistics.fmean(ships),
        "median": statistics.median(ships),
        "q1": statistics.quantiles(ships, n=4)[0],
        "q3": statistics.quantiles(ships, n=4)[2],
        "claimed": statistics.fmean(r.claimed for r in results),
        "done": len(done) / len(results),
        "done_tick": statistics.fmean(done) if done else None,
        "industry": statistics.fmean(pc[1] for pc in last),
        "economy": statistics.fmean(pc[2] for pc in last),
        "science": statistics.fmean(pc[3] for pc in last),
        "manufacturing": statistics.fmean(r.manufacturing for r in results),
        "banking": statistics.fmean(r.banking for r in results),
        "terraforming": statistics.fmean(r.terraforming for r in results),
        "spent": {k: statistics.fmean(r.spent[k] for r in results) for k in results[0].spent},
        "per_cycle": [tuple(statistics.fmean(r.per_cycle[c][k] for r in results) for k in range(6))
                      for c in range(len(results[0].per_cycle))],
    }


def evaluate(pool, jobs: list[tuple], cache: dict) -> None:
    todo = [j for j in dict.fromkeys(jobs) if j not in cache]
    for job, results in pool.imap_unordered(_run, todo):
        cache[job] = summarise(results)


def with_axis(base: Strategy, axis: str, value) -> Strategy:
    return Strategy(**{**base.__dict__, axis: value})


def descend(pool, cache: dict, start: Strategy, cycles: int, passes: int = 3) -> Strategy:
    """Coordinate descent: sweep each axis in turn, keep the best, repeat."""
    best = start
    for _ in range(passes):
        moved = False
        for axis, values in AXES.items():
            candidates = [with_axis(best, axis, v) for v in values]
            evaluate(pool, [(c, cycles, None) for c in candidates], cache)
            top = max(candidates, key=lambda s: cache[(s, cycles, None)]["mean"])
            if top != best:
                best, moved = top, True
        if not moved:
            break
    return best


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


def _value_name(value) -> str:
    if value == INF:
        return "none"
    if isinstance(value, float):
        return f"{value * 100:.0f}%" if value < 1 else f"{value:g}"
    return str(value)


def axes_figure(cache: dict, best: Strategy, cycles: int, draws: int, n_seats: int) -> str:
    """Panels: mean ships along each axis through the optimum."""
    width, height = 980.0, 520.0
    cols, rows = 3, 2
    pw, ph = width / cols, (height - 60) / rows
    body = [_t(0, 20, f"Ships produced by cycle {cycles} along each strategy axis, the other "
                      f"four held at the optimum - {draws} maps, {n_seats:,} seats", 14, INK, weight=600),
            _t(0, 38, f"Optimum: {best.label()}. Bars are the interquartile range over "
                      f"seats; the dot is the mean.", 11.5, MUTED)]
    all_vals = []
    for axis, values in AXES.items():
        for v in values:
            s = cache.get((with_axis(best, axis, v), cycles, None))
            if s:
                all_vals += [s["q1"], s["q3"]]
    span_v = max(all_vals) - min(all_vals)
    step = 10 ** math.floor(math.log10(span_v)) / 2
    y_lo = math.floor(min(all_vals) / step) * step
    y_hi = math.ceil(max(all_vals) / step) * step
    # Three panels across the top; the order panel has many labels and takes
    # two columns of the bottom row.
    layout = {"carriers": (0, 0, 1), "ceiling": (1, 0, 1), "theta": (2, 0, 1),
              "science": (0, 1, 1), "order": (1, 1, 2)}
    for axis, values in AXES.items():
        col, row, span = layout[axis]
        x0 = col * pw
        y0 = 60 + row * ph
        left, right, top, bottom = 56.0, 16.0, 26.0, 40.0
        w, h = pw * span - left - right, ph - top - bottom
        body.append(_t(x0 + left, y0 + 14, axis, 12, INK, weight=600))

        def py(val):
            return y0 + top + h - (val - y_lo) / (y_hi - y_lo) * h
        v = y_lo
        while v <= y_hi + 1e-6:
            body.append(f'<line x1="{x0 + left:.1f}" y1="{py(v):.1f}" x2="{x0 + left + w:.1f}" '
                        f'y2="{py(v):.1f}" stroke="{GRID}"/>')
            body.append(_t(x0 + left - 6, py(v) + 4, f"{v:,.0f}", 10, MUTED, "end"))
            v += step * 2
        stride = w / len(values)
        for j, value in enumerate(values):
            s = cache.get((with_axis(best, axis, value), cycles, None))
            x = x0 + left + stride * (j + 0.5)
            name = _value_name(value)
            if axis == "order" and len(values) > 8:
                # Long names in a crowded row: alternate two baselines.
                body.append(_t(x, y0 + top + h + 14 + 11 * (j % 2), name, 9, MUTED, "middle"))
            else:
                body.append(_t(x, y0 + top + h + 16, name, 10, MUTED, "middle"))
            if not s:
                continue
            colour = SERIES[1] if getattr(best, axis) == value else SERIES[0]
            body.append(f'<line x1="{x:.1f}" y1="{py(s["q1"]):.1f}" x2="{x:.1f}" '
                        f'y2="{py(s["q3"]):.1f}" stroke="{colour}" stroke-width="5" '
                        f'stroke-opacity="0.35" stroke-linecap="round"/>')
            body.append(f'<circle cx="{x:.1f}" cy="{py(s["mean"]):.1f}" r="3.2" fill="{colour}"/>')
            body.append(_t(x, py(s["mean"]) - 8, f"{s['mean']:,.0f}", 9, colour, "middle", 600))
        body.append(f'<line x1="{x0 + left:.1f}" y1="{y0 + top + h:.1f}" x2="{x0 + left + w:.1f}" '
                    f'y2="{y0 + top + h:.1f}" stroke="{MUTED}"/>')
    return _svg(width, height, "".join(body), f"Ships by cycle {cycles} along each strategy axis")


def horizons_figure(series: dict[str, list[tuple]], cycles: int, draws: int, n_seats: int) -> str:
    """Four panels, cycle by cycle, one line per optimum played to `cycles`."""
    width, height = 980.0, 380.0
    panels = (("ships produced", 0), ("industry", 1), ("economy", 2), ("science", 3))
    pw = width / 4
    body = [_t(0, 20, f"Each horizon's optimum played on for {cycles} cycles, planning for its "
                      f"own - mean over {n_seats:,} seats on {draws} maps", 14, INK, weight=600),
            _t(0, 38, "A player who optimises for cycle 5 and then keeps playing by the same "
                      "rules, against one who planned for the long game from tick 0.", 11.5, MUTED)]
    names = list(series)
    colours = {name: SERIES[k] for k, name in enumerate(names)}
    xs = list(range(1, cycles + 1))
    for k, (title, idx) in enumerate(panels):
        x0 = k * pw
        left, right, top, bottom = 52.0, 84.0, 74.0, 44.0
        w, h = pw - left - right, height - top - bottom
        means = {name: [pc[c - 1][idx] for c in xs] for name, pc in series.items()}
        hi = max(max(v) for v in means.values())
        step = 10 ** math.floor(math.log10(hi)) / 2
        y_hi = math.ceil(hi / step) * step
        body.append(_t(x0 + left, top - 10, title, 12, INK, weight=600))

        def px(c):
            return x0 + left + (c - 1) / (cycles - 1) * w

        def py(v):
            return top + h - v / y_hi * h
        v = 0.0
        while v <= y_hi + 1e-6:
            body.append(f'<line x1="{x0 + left:.1f}" y1="{py(v):.1f}" x2="{x0 + left + w:.1f}" '
                        f'y2="{py(v):.1f}" stroke="{GRID}"/>')
            body.append(_t(x0 + left - 6, py(v) + 4, f"{v:,.0f}", 10, MUTED, "end"))
            v += step * (2 if y_hi / step > 8 else 1)
        for c in xs:
            if c == 1 or c % 5 == 0:
                body.append(_t(px(c), top + h + 16, str(c), 10, MUTED, "middle"))
        body.append(_t(x0 + left + w / 2, top + h + 32, "cycle", 11, MUTED, "middle"))
        placed: list[float] = []
        for name, vals in sorted(means.items(), key=lambda kv: -kv[1][-1]):
            pts = " ".join(f"{px(c):.1f},{py(v):.1f}" for c, v in zip(xs, vals))
            body.append(f'<polyline points="{pts}" fill="none" stroke="{colours[name]}" '
                        f'stroke-width="2" stroke-linejoin="round"/>')
            y = py(vals[-1])
            for other in placed:
                if abs(y - other) < 12:
                    y = other + 12
            placed.append(y)
            body.append(_t(px(cycles) + 6, y + 4, name, 10.5, colours[name], weight=600))
    return _svg(width, height, "".join(body), "Optima across horizons")


# --------------------------------------------------------------------------


def print_row(strategy: Strategy, s: dict) -> None:
    done = f"{s['done'] * 100:.0f}%" + (f" @{s['done_tick']:.0f}" if s["done_tick"] else "")
    print(f"  {strategy.label():<58} {s['mean']:>7.0f} {s['median']:>7.0f} "
          f"{s['q1']:>6.0f}-{s['q3']:<6.0f} {s['claimed']:>5.1f} {done:>10} "
          f"{s['industry']:>5.1f} {s['economy']:>5.1f} {s['science']:>4.1f} "
          f"{s['manufacturing']:>4.2f} {s['banking']:>4.2f} {s['terraforming']:>4.2f}")


HEADER = (f"  {'strategy':<58} {'mean':>7} {'median':>7} {'q1-q3':>13} {'claim':>5} "
          f"{'cell full':>10} {'ind':>5} {'econ':>5} {'sci':>4} {'manu':>4} {'bank':>4} {'terr':>4}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--draws", type=int, default=100)
    parser.add_argument("--horizons", type=int, nargs="+", default=[5, 10, 20],
                        help="cycles to optimise for, one search each")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--no-figures", action="store_true")
    args = parser.parse_args()

    t0 = time.time()
    all_seats = seats(args.draws)
    print(f"{args.draws} maps, {len(all_seats)} seats, built in {time.time() - t0:.1f}s")
    cell = [len(s.stars) for s in all_seats]
    print(f"cell size: mean {statistics.fmean(cell):.1f} stars, "
          f"range {min(cell)}-{max(cell)} (6 of them held at tick 0)")

    cache: dict[tuple, dict] = {}
    optima: dict[int, Strategy] = {}
    with multiprocessing.Pool(None, _init, (all_seats,)) as pool:
        for cycles in args.horizons:
            t0 = time.time()
            evaluate(pool, [(NAIVE, cycles, None), (START, cycles, None)], cache)
            best = descend(pool, cache, START, cycles)
            for axis, values in AXES.items():
                evaluate(pool, [(with_axis(best, axis, v), cycles, None) for v in values], cache)
            optima[cycles] = best
            n_done = sum(1 for k in cache if k[1] == cycles)
            print(f"\n=== horizon: cycle {cycles} - {n_done} strategies in {time.time() - t0:.0f}s ===")
            print(f"Ships produced by cycle {cycles}:")
            print(HEADER)
            print_row(NAIVE, cache[(NAIVE, cycles, None)])
            print_row(best, cache[(best, cycles, None)])
            for axis, values in AXES.items():
                print(f"\n{axis}, the other four at the optimum:")
                print(HEADER)
                for v in values:
                    print_row(with_axis(best, axis, v), cache[(with_axis(best, axis, v), cycles, None)])
            spent = cache[(best, cycles, None)]["spent"]
            total = sum(spent.values())
            print("\noptimum spent " + ", ".join(f"{k} {v:.0f} ({v / total * 100:.0f}%)"
                                                 for k, v in spent.items()))
            print("  cycle   ships   ind  econ  sci  stars  unspent")
            for c, pc in enumerate(cache[(best, cycles, None)]["per_cycle"]):
                if c + 1 in (1, 2, 3, 5, 10, 15, 20) or c + 1 == cycles:
                    print(f"  {c + 1:>5} {pc[0]:>7.0f} {pc[1]:>5.1f} {pc[2]:>5.1f} {pc[3]:>4.1f} "
                          f"{pc[4]:>6.1f} {pc[5]:>8.0f}")
            if args.report:
                print(f"\nEverything evaluated at cycle {cycles}, ranked:")
                print(HEADER)
                for key in sorted((k for k in cache if k[1] == cycles and k[2] is None),
                                  key=lambda k: -cache[k]["mean"]):
                    print_row(key[0], cache[key])

        # Every optimum played to the longest horizon, planning for its own.
        longest = max(args.horizons)
        jobs = [(optima[c], longest, c) for c in args.horizons]
        evaluate(pool, jobs, cache)
        print(f"\n=== each optimum played for {longest} cycles, planning for its own horizon ===")
        marks = [c for c in (5, 10, 15, 20, 30, 40) if c <= longest]
        print(f"  {'planned for':<12} " + " ".join(f"{'ships c' + str(c):>10}" for c in marks)
              + f" {'ind':>5} {'econ':>5} {'sci':>4} {'manu':>4} {'bank':>4} {'terr':>4}")
        series = {}
        for c in args.horizons:
            s = cache[(optima[c], longest, c)]
            series[f"cycle {c} plan"] = s["per_cycle"]
            print(f"  {'cycle ' + str(c):<12} "
                  + " ".join(f"{s['per_cycle'][m - 1][0]:>10.0f}" for m in marks)
                  + f" {s['industry']:>5.1f} {s['economy']:>5.1f} {s['science']:>4.1f} "
                    f"{s['manufacturing']:>4.2f} {s['banking']:>4.2f} {s['terraforming']:>4.2f}")

    if not args.no_figures:
        for cycles, best in optima.items():
            (OUT / f"ship-opening-axes-c{cycles}.svg").write_text(
                axes_figure(cache, best, cycles, args.draws, len(all_seats)), encoding="utf-8")
        (OUT / "ship-opening-horizons.svg").write_text(
            horizons_figure(series, longest, args.draws, len(all_seats)), encoding="utf-8")
        print("\nwrote " + ", ".join(f"figures/ship-opening-axes-c{c}.svg" for c in optima)
              + ", figures/ship-opening-horizons.svg")


if __name__ == "__main__":
    main()
