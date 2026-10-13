#!/usr/bin/env python3
"""Hub-and-spoke logistics in Solaris: loop the feeders, or time them?

Five feeder stars at unequal distances from a hub, a carrier on each, and one
carrier running the hub to a front-line star further out. Every feeder carrier
loops feeder -> hub (drop all) -> feeder (collect all); the front carrier loops
hub (collect all) -> front (drop all). The question is whether the feeder
carriers should simply loop as fast as they can, or be held so that they land
on the hub together, on the tick the front carrier collects.

The simulation re-implements the part of `server/services/gameTick.ts` that
matters, tick for tick, with ships tracked as parcels stamped with the tick
they were built, so the latency from production to landing at the front is
measured rather than inferred:

    _moveCarriers   a carrier at a star with delayTicks on its next waypoint
                    decrements it and skips the tick; otherwise it launches and
                    covers specialGalaxy.carrierSpeed (10) per tick, arriving on
                    the tick the remaining distance is <= one tick's travel.
                    Arrivals are sorted ships-desc then distance-asc.
    then            combat (none here), waypoint DROPS, ship production,
                    waypoint COLLECTS. So a carrier landing on a feeder takes
                    that tick's production with it, and a hub arrival collects
                    everything dropped there the same tick.
    actions         fire on arrival only. A carrier waiting out a delay at a
                    star collects nothing while it waits.
    dropAll         leaves 1 ship on the carrier; collectAll takes floor().
    delayTicks      is decremented in place, and _arriveAtStar pushes the same
                    waypoint object back onto a looped route. A delay on a loop
                    therefore fires exactly once.
    self-hops       a waypoint from a star to itself is accepted (the client's
                    check against it is commented out in map-rendering/src/
                    waypoints.ts) and costs exactly one tick every lap. k of
                    them is the only wait that survives looping.

Five ways of running the same carriers:

    loop            no delays. The phase of each loop is wherever its carrier
                    happened to be when the loop was set.
    delays          hold each carrier with delayTicks so all land on the hub
                    together. Solaris consumes the delays on the first lap.
    together        the same schedule, held with self-hops instead, so it
                    persists: everyone every slowest-round-trip ticks.
    harmonic        held with self-hops to a multiple of the FRONT carrier's
                    round trip, feeder by feeder, so no feeder waits for a
                    slower one. Identical to `together` when the front leg is
                    the longest leg in the system.
    two-fronts      plain loops, plus a second front carrier half a lap
                    behind the first. No timing at all; 25 credits.

And, beyond scheduling, other shapes the same stars could be run in:

    milk run        one carrier calls at every feeder in turn and drops the
                    lot on the hub; one front carrier as before.
    direct          no hub: each feeder carrier flies straight to the front.
                    Needs the hyperspace range for the longest hop.
    direct x2       the same with two carriers per feeder, half a lap apart.
    warp gates      hub and spoke with a gate on the hub and on the front:
                    carriers cover the front leg at three times the speed
                    (constants.distances.warpSpeedMultiplier) when both ends
                    have a gate owned by the player or an ally.
    specialist      hub and spoke with a x2-speed specialist on the front
                    carrier (Smuggler, Raider or Coward: local speed 2).

Figures, all in figures/:

    logistics-setup.svg       the stars, the legs and the words used for them
    logistics-timeline.svg    what every carrier does, tick by tick, loop
                              against timed, and what piles up at the hub
    logistics-legs.svg        where a ship's time goes under each plan
    logistics-phases.svg      a plain loop at every phase, against the plans
    logistics-shapes.svg      the other shapes, scored the same way

Run:  python figures/logistics.py [--front 148 58] [--ticks 240] [--phases 400]
"""

from __future__ import annotations

import argparse
import math
import random
import statistics
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from study_figs import GRID, GROUND, INK, MUTED, SERIES  # noqa: E402

FONT = "system-ui,-apple-system,sans-serif"

# --------------------------------------------------------------------------
# The rules, from the game
# --------------------------------------------------------------------------

CARRIER_SPEED = 10.0        # settings/user/standard.json specialGalaxy.carrierSpeed
PRODUCTION_TICKS = 20       # settings/user/standard.json galaxy.productionTicks
MANUFACTURING = 1


def ships_per_tick(industry: int, manufacturing: int = MANUFACTURING,
                   production_ticks: int = PRODUCTION_TICKS) -> float:
    """ship.ts calculateStarShipsByTicks for one tick, toFixed(2) and all."""
    return round(industry * (manufacturing + 5) / production_ticks, 2)


def travel_ticks(distance: float, speed: float = CARRIER_SPEED) -> int:
    return math.ceil(distance / speed)


def hyperspace_level(distance: float) -> int:
    """rules.hyperspace_level_for: the level whose range (level + 1.5) light
    years of 50 units covers the hop."""
    return max(1, math.ceil(distance / 50.0 - 1.5))


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

@dataclass
class Star:
    id: str
    x: float
    y: float
    industry: int
    warp_gate: bool = False
    ships_actual: float = 0.0
    ships: int = 0
    # Fractional counts are fine: they are the tail of a tick's production
    # that floor() has not released yet.
    parcels: list[Parcel] = field(default_factory=list)


@dataclass
class Parcel:
    """Some ships built on one star on one tick, and every transfer since."""
    built: int
    count: float
    origin: str
    stamps: tuple[tuple[str, str, int], ...] = ()   # (collect|drop, star, tick)

    def split(self, count: float) -> Parcel:
        self.count -= count
        return Parcel(self.built, count, self.origin, self.stamps)

    def stamped(self, kind: str, star: str, tick: int) -> Parcel:
        return Parcel(self.built, self.count, self.origin,
                      (*self.stamps, (kind, star, tick)))


@dataclass
class Waypoint:
    source: str
    destination: str
    action: str                 # "collectAll" | "dropAll" | "nothing"
    delay: int = 0              # delayTicks as the server holds it


@dataclass
class Carrier:
    id: str
    orbiting: str | None
    x: float
    y: float
    waypoints: list[Waypoint]
    looped: bool = True
    ships: int = 1
    speed_mult: float = 1.0      # a specialist's local speed modifier
    parcels: list[Parcel] = field(default_factory=list)
    distance_to_destination: float = 0.0


@dataclass
class Landing:
    tick: int
    count: int
    parcels: list[Parcel]


class Game:
    def __init__(self, stars: Sequence[Star], carriers: Sequence[Carrier],
                 front: str, speed: float = CARRIER_SPEED) -> None:
        self.stars = {s.id: s for s in stars}
        self.carriers = list(carriers)
        self.front = front
        self.speed = speed
        self.tick = 0
        self.landings: list[Landing] = []
        self.hub_drops: list[tuple[int, str, int]] = []   # (tick, carrier, ships)
        # Per tick, after the tick: each carrier as ("at", star) or
        # ("to", star), and the hub's whole-ship count.
        self.trace: list[list[tuple[str, str]]] = []
        self.hub_ships: list[int] = []

    # ---- one tick of gameTick._moveCarriers, plus production ----------

    def step(self) -> None:
        self.tick += 1
        transit: list[Carrier] = []
        for c in self.carriers:
            if not c.waypoints:
                continue
            wp = c.waypoints[0]
            if wp.delay and c.orbiting:
                wp.delay -= 1
                continue
            dest = self.stars[wp.destination]
            c.distance_to_destination = math.hypot(c.x - dest.x, c.y - dest.y)
            transit.append(c)

        transit.sort(key=lambda c: (-c.ships, c.distance_to_destination))

        arrivals: list[tuple[Carrier, Star, Waypoint]] = []
        for c in transit:
            wp = c.waypoints[0]
            if c.orbiting is not None:
                wp.source = c.orbiting
                if c.orbiting != wp.destination:
                    src = self.stars[c.orbiting]
                    c.x, c.y = src.x, src.y
                    c.orbiting = None
            dest = self.stars[wp.destination]
            # carrierTravel.getDistancePerTick: carrierSpeed, times the
            # specialist's modifier, times 3 when both ends of the leg have
            # a warp gate (both are ours here, so always allied).
            warp = self.stars[wp.source].warp_gate and dest.warp_gate
            per_tick = self.speed * c.speed_mult * (3.0 if warp else 1.0)
            if c.distance_to_destination <= per_tick:
                c.waypoints.pop(0)
                c.orbiting = dest.id
                c.x, c.y = dest.x, dest.y
                if c.looped and c.waypoints:
                    wp.source = c.waypoints[-1].destination
                    c.waypoints.append(wp)     # delay stays at 0: consumed
                arrivals.append((c, dest, wp))
            else:
                # distance.ts getNextLocationTowardsLocation: a polar step.
                angle = math.atan2(dest.y - c.y, dest.x - c.x)
                c.x += per_tick * math.cos(angle)
                c.y += per_tick * math.sin(angle)

        arrivals = [a for a in arrivals if a[0].orbiting and a[0].ships > 0]
        for c, star, wp in arrivals:
            if wp.action == "dropAll":
                self._drop_all(c, star)
        self._produce()
        for c, star, wp in arrivals:
            if wp.action == "collectAll":
                self._collect_all(c, star)

        self.trace.append([("at", c.orbiting) if c.orbiting
                           else ("to", c.waypoints[0].destination)
                           for c in self.carriers])
        hub = self.stars.get("hub")
        self.hub_ships.append(hub.ships if hub else 0)

    def _produce(self) -> None:
        for star in self.stars.values():
            if star.industry <= 0:
                continue
            built = ships_per_tick(star.industry)
            star.ships_actual += built
            star.ships = math.floor(star.ships_actual)
            star.parcels.append(Parcel(self.tick, built, star.id))

    def _drop_all(self, c: Carrier, star: Star) -> None:
        dropped = c.ships - 1
        parcels = [p.stamped("drop", star.id, self.tick) for p in c.parcels]
        if star.id == self.front:
            self.landings.append(Landing(self.tick, dropped, parcels))
        else:
            star.parcels.extend(parcels)
            self.hub_drops.append((self.tick, c.id, dropped))
        star.ships_actual += dropped
        star.ships = math.floor(star.ships_actual)
        c.ships = 1
        c.parcels = []

    def _collect_all(self, c: Carrier, star: Star) -> None:
        taken = star.ships
        c.ships += taken
        star.ships_actual -= taken
        star.ships = math.floor(star.ships_actual)
        # Oldest ships leave first; the last parcel may be split.
        need = float(taken)
        while need > 1e-9 and star.parcels:
            head = star.parcels[0]
            if head.count <= need + 1e-9:
                star.parcels.pop(0)
                need -= head.count
            else:
                head = head.split(need)
                need = 0.0
            c.parcels.append(head.stamped("collect", star.id, self.tick))

    def run(self, ticks: int) -> None:
        for _ in range(ticks):
            self.step()

    def unlanded_built_before(self, tick: int) -> float:
        """Ships built up to `tick` that are still somewhere in the pipeline."""
        total = 0.0
        for holder in (*self.stars.values(), *self.carriers):
            if isinstance(holder, Star) and holder.id == self.front:
                continue
            total += sum(p.count for p in holder.parcels if p.built <= tick)
        return total


# --------------------------------------------------------------------------
# The scenario and the four schedules
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Scenario:
    # Not multiples of the carrier speed on purpose: a star exactly n ticks
    # away can take n + 1 in the game too, once the polar steps have drifted
    # a hair past it, and that hair would masquerade as a scheduling effect.
    feeder_distances: tuple[float, ...] = (38.0, 57.0, 79.0, 98.0, 118.0)
    feeder_industry: int = 5
    hub_industry: int = 8
    front_distance: float = 148.0

    @property
    def feeder_ticks(self) -> tuple[int, ...]:
        return tuple(travel_ticks(d) for d in self.feeder_distances)

    @property
    def front_ticks(self) -> int:
        return travel_ticks(self.front_distance)

    @property
    def rate(self) -> float:
        return (len(self.feeder_distances) * ships_per_tick(self.feeder_industry)
                + ships_per_tick(self.hub_industry))

    def feeder_positions(self) -> list[tuple[float, float]]:
        """Fanned out on the far side of the hub from the front."""
        n = len(self.feeder_distances)
        return [(d * math.cos(math.pi * (0.5 + (i + 0.5) / n)),
                 d * math.sin(math.pi * (0.5 + (i + 0.5) / n)))
                for i, d in enumerate(self.feeder_distances)]

    def direct_distances(self) -> list[float]:
        """Feeder to front as the crow flies, skipping the hub."""
        return [math.hypot(self.front_distance - x, y)
                for x, y in self.feeder_positions()]


@dataclass(frozen=True)
class Plan:
    """One carrier's schedule: a one-shot delay before its first departure
    (its phase), and a wait it should repeat every lap at its far-from-cargo
    end - the hub for a feeder, the front for the front carrier - because
    actions fire on arrival, so a carrier waiting where it just collected is
    holding ships that could be moving."""
    phase: int = 0
    wait: int = 0


def stars_for(sc: Scenario, gates: bool = False) -> list[Star]:
    hub = Star("hub", 0.0, 0.0, sc.hub_industry, warp_gate=gates)
    front = Star("front", sc.front_distance, 0.0, 0, warp_gate=gates)
    feeders = [Star(f"f{i + 1}", x, y, sc.feeder_industry)
               for i, (x, y) in enumerate(sc.feeder_positions())]
    return [hub, front, *feeders]


def route(here: Star, there: Star, out_action: str, back_action: str,
          plan: Plan, wait_at_there: bool, mechanism: str) -> list[Waypoint]:
    """here -> there -> here, looped, starting at `here`. The per-lap wait
    goes at whichever end the carrier drops at (`there` for a feeder, its
    own `here` for the front carrier), so it never sits on cargo. `mechanism`
    is how that wait is expressed: "delay" puts it in delayTicks on the
    waypoint leaving that end, which Solaris honours once (and the front
    carrier's would share a waypoint with its phase, so only the phase is
    ever felt); "loiter" spells it as that many self-hops, honoured every
    lap."""
    out = Waypoint(here.id, there.id, out_action, delay=plan.phase)
    back = Waypoint(there.id, here.id, back_action)
    if mechanism == "loiter":
        hops = [Waypoint(s, s, "nothing")
                for s in [there.id if wait_at_there else here.id] * plan.wait]
        return [out, *hops, back] if wait_at_there else [out, back, *hops]
    if mechanism == "delay":
        if wait_at_there:
            back.delay = plan.wait
        return [out, back]
    raise ValueError(mechanism)


def front_carriers(hub: Star, front: Star, fronts: Sequence[Plan],
                   mechanism: str, speed_mult: float = 1.0) -> list[Carrier]:
    return [Carrier(f"front{k + 1}", "front", front.x, front.y,
                    route(front, hub, "collectAll", "dropAll", plan,
                          wait_at_there=False, mechanism=mechanism),
                    speed_mult=speed_mult)
            for k, plan in enumerate(fronts)]


def build(sc: Scenario, feeders: Sequence[Plan], fronts: Sequence[Plan],
          mechanism: str, gates: bool = False,
          front_speed: float = 1.0) -> Game:
    """Hub and spoke. Every carrier starts at the far end of its route -
    feeders on their feeder, front carriers on the front - so the first
    thing each does is head for the hub. `gates` puts a warp gate on the hub
    and the front; `front_speed` is a specialist on the front carrier(s)."""
    stars = stars_for(sc, gates)
    hub, front = stars[0], stars[1]
    carriers = [Carrier(f"c{i + 1}", s.id, s.x, s.y,
                        route(s, hub, "dropAll", "collectAll", feeders[i],
                              wait_at_there=True, mechanism=mechanism))
                for i, s in enumerate(stars[2:])]
    carriers += front_carriers(hub, front, fronts, mechanism, front_speed)
    return Game(stars, carriers, "front")


def build_direct(sc: Scenario, per_feeder: int = 1) -> Game:
    """No hub. Each feeder's carriers fly straight to the front and back,
    `per_feeder` of them spread evenly round the lap. The hub still has
    industry, so it keeps one front carrier of its own."""
    stars = stars_for(sc)
    hub, front = stars[0], stars[1]
    carriers = []
    for i, s in enumerate(stars[2:]):
        lap = 2 * travel_ticks(math.hypot(front.x - s.x, front.y - s.y))
        for k in range(per_feeder):
            carriers.append(Carrier(
                f"c{i + 1}{'abcdef'[k]}", s.id, s.x, s.y,
                route(s, front, "dropAll", "collectAll",
                      Plan(round(k * lap / per_feeder), 0), True, "delay")))
    carriers += front_carriers(hub, front, [Plan(0, 0)], "delay")
    return Game(stars, carriers, "front")


def build_milk_run(sc: Scenario) -> Game:
    """One carrier calls at every feeder in turn, nearest first round the
    fan, then drops everything on the hub; the usual front carrier."""
    stars = stars_for(sc)
    hub, front = stars[0], stars[1]
    order = stars[2:]
    wps = []
    prev = hub
    for s in order:
        wps.append(Waypoint(prev.id, s.id, "collectAll"))
        prev = s
    wps.append(Waypoint(prev.id, hub.id, "dropAll"))
    carriers = [Carrier("milk", "hub", hub.x, hub.y, wps)]
    carriers += front_carriers(hub, front, [Plan(0, 0)], "delay")
    return Game(stars, carriers, "front")


def shapes(sc: Scenario) -> dict[str, Game]:
    return {
        "loop": build(sc, *plan_loop(sc), "delay"),
        "two-fronts": build(sc, *plan_two_fronts(sc), "delay"),
        "milk-run": build_milk_run(sc),
        "direct": build_direct(sc, 1),
        "direct-x2": build_direct(sc, 2),
        "gates": build(sc, *plan_loop(sc), "delay", gates=True),
        "specialist": build(sc, *plan_loop(sc), "delay", front_speed=2.0),
    }


SHAPES = (("loop", "hub and spoke, plain loop", "6 carriers"),
          ("two-fronts", "hub and spoke, second front carrier", "7 carriers"),
          ("milk-run", "one carrier calls at every feeder, then the hub",
           "2 carriers"),
          ("direct", "no hub: each feeder straight to the front",
           "6 carriers, needs hyperspace {hs}"),
          ("direct-x2", "no hub, two carriers per feeder",
           "11 carriers, needs hyperspace {hs}"),
          ("gates", "hub and spoke, warp gates on hub and front",
           "6 carriers + 2 gates"),
          ("specialist", "hub and spoke, x2-speed specialist on the front carrier",
           "6 carriers + a Smuggler or Raider"))


def plan_loop(sc: Scenario, phases: Sequence[int] | None = None,
              front_phase: int = 0) -> tuple[list[Plan], list[Plan]]:
    phases = phases or [0] * len(sc.feeder_distances)
    return [Plan(p, 0) for p in phases], [Plan(front_phase, 0)]


def plan_two_fronts(sc: Scenario) -> tuple[list[Plan], list[Plan]]:
    """Plain loops and a second front carrier half a lap behind the first,
    so the hub is emptied twice per front round trip."""
    feeders, fronts = plan_loop(sc)
    return feeders, [*fronts, Plan(sc.front_ticks, 0)]


def plan_together(sc: Scenario) -> tuple[list[Plan], list[Plan]]:
    """Everyone lands on the hub every P ticks, P the slowest round trip in
    the system, and the front carrier lands on the same tick."""
    ft, tf = sc.feeder_ticks, sc.front_ticks
    first = max(max(ft), tf)
    period = 2 * first
    return ([Plan(first - t, period - 2 * t) for t in ft],
            [Plan(first - tf, period - 2 * tf)])


def plan_harmonic(sc: Scenario) -> tuple[list[Plan], list[Plan]]:
    """The front carrier loops freely, landing on the hub every 2 * T_F. Each
    feeder is held to the smallest multiple of that its own round trip fits
    in, phased so its landings fall on front-carrier landings."""
    ft, tf = sc.feeder_ticks, sc.front_ticks
    pf = 2 * tf
    plans = []
    for t in ft:
        period = pf * math.ceil(2 * t / pf)
        # First hub landing on the earliest front landing (tf + n * pf) >= t.
        first = tf + pf * max(0, math.ceil((t - tf) / pf))
        plans.append(Plan(first - t, period - 2 * t))
    return plans, [Plan(0, 0)]


ARMS = (("loop", "plain loop", SERIES[0]),
        ("delays", "timed with the delay field (forgotten after one lap)",
         SERIES[1]),
        ("together", "timed with hub pauses, everyone lands together", SERIES[2]),
        ("harmonic", "timed with hub pauses, each feeder matched to the front carrier",
         SERIES[3]),
        ("two-fronts", "plain loop, second front carrier", SERIES[4]))


def games(sc: Scenario) -> dict[str, Game]:
    return {
        "loop": build(sc, *plan_loop(sc), "delay"),
        "delays": build(sc, *plan_together(sc), "delay"),
        "together": build(sc, *plan_together(sc), "loiter"),
        "harmonic": build(sc, *plan_harmonic(sc), "loiter"),
        "two-fronts": build(sc, *plan_two_fronts(sc), "delay"),
    }


# --------------------------------------------------------------------------
# Measurement
# --------------------------------------------------------------------------

STAGES = (("waiting where it was built", "#7fb0e8"),
          ("waiting at the hub", "#2a78d6"),
          ("in transit", "#c9c8c2"))


def stages(parcel: Parcel, landed: int) -> tuple[float, float, float]:
    """Ticks a parcel spent waiting where it was built, waiting at any star
    it was dropped on along the way, and aboard a carrier. The stamps
    alternate collect, drop, collect, drop ... and the last drop is the
    landing, so after a collect the parcel is in transit and after a drop it
    is waiting."""
    stamps = parcel.stamps
    assert stamps[0][0] == "collect" and stamps[-1][2] == landed
    origin_wait = stamps[0][2] - parcel.built
    relay_wait = transit = 0.0
    for (kind, _, t1), (_, _, t2) in zip(stamps, stamps[1:]):
        if kind == "collect":
            transit += t2 - t1
        else:
            relay_wait += t2 - t1
    return origin_wait, relay_wait, transit


def latency(game: Game, built_from: int, built_to: int) -> dict:
    """Ticks from being built to landing at the front, over ships built
    inside a window, split by leg. The run must be long enough for every one
    of them to have landed, or the mean is flattered."""
    stuck = game.unlanded_built_before(built_to)
    if stuck > 1.0:
        raise RuntimeError(f"{stuck:.1f} ships built by tick {built_to} are "
                           f"still in the pipeline at tick {game.tick}")
    legs = [0.0] * len(STAGES)
    weight = worst = 0.0
    for l in game.landings:
        for p in l.parcels:
            if built_from <= p.built <= built_to:
                for i, leg in enumerate(stages(p, l.tick)):
                    legs[i] += leg * p.count
                weight += p.count
                worst = max(worst, l.tick - p.built)
    legs = [x / weight for x in legs] if weight else [float("nan")] * len(STAGES)
    return {"mean": sum(legs), "legs": legs, "worst": worst, "ships": weight}


def summarise(game: Game, ticks: int, window: tuple[int, int]) -> dict:
    lat = latency(game, *window)
    drops = [l.count for l in game.landings if l.tick > window[0]]
    return {
        "delivered": sum(l.count for l in game.landings),
        "mean_latency": lat["mean"],
        "legs": lat["legs"],
        "worst_latency": lat["worst"],
        "landings": len(drops),
        "mean_landing": statistics.mean(drops) if drops else 0.0,
        "max_landing": max(drops) if drops else 0,
    }


# --------------------------------------------------------------------------
# Figures
# --------------------------------------------------------------------------

def _t(x, y, s, size=12, fill=INK, anchor="start", weight=400):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
            f'font-weight="{weight}" text-anchor="{anchor}">{s}</text>')


def _svg(w, h, body, title=""):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" '
            f'width="100%" font-family="{FONT}" role="img" aria-label="{title}">'
            f'<rect width="{w:.0f}" height="{h:.0f}" fill="{GROUND}"/>{body}</svg>')


def figure_setup(sc: Scenario) -> str:
    """The stars at the simulation's distances, every leg labelled with its
    ticks, and the words the other figures use. The fan is laid out for
    reading, not copied from the simulation - only the distances matter."""
    width, height = 820.0, 600.0
    scale = 1.9
    hx, hy = 330.0, 250.0
    angles = (100.0, 137.5, 175.0, 212.5, 250.0)

    body = [_t(0, 16, "The setup: five feeders, a hub, and the front", 13, INK,
               weight=600)]
    for i, (d, deg) in enumerate(zip(sc.feeder_distances, angles)):
        a = math.radians(deg)
        fx, fy = hx + d * scale * math.cos(a), hy + d * scale * math.sin(a)
        t = sc.feeder_ticks[i]
        body.append(f'<line x1="{fx:.1f}" y1="{fy:.1f}" x2="{hx:.1f}" y2="{hy:.1f}" '
                    f'stroke="{SERIES[0]}" stroke-width="1.6" opacity="0.7"/>')
        body.append(f'<circle cx="{fx:.1f}" cy="{fy:.1f}" r="6" fill="{GROUND}" '
                    f'stroke="{INK}" stroke-width="1.6"/>')
        # The nearest feeder sits under the hub; its label goes to the right
        # so it does not run into the next feeder's.
        if i == 0:
            lx, anchor = fx + 11, "start"
        else:
            lx, anchor = fx - 11, "end"
        body.append(_t(lx, fy + 4, f"feeder {i + 1}", 11, INK, anchor))
        body.append(_t(lx, fy + 18, f"{t} ticks from the hub", 11, SERIES[0],
                       anchor, weight=600))
        body.append(_t(lx, fy + 31, f"{d:.0f} units, "
                       f"{ships_per_tick(sc.feeder_industry):g} ships built a tick",
                       9.5, MUTED, anchor))
    Fx, Fy = hx + sc.front_distance * scale, hy
    body.append(f'<line x1="{hx:.1f}" y1="{hy:.1f}" x2="{Fx:.1f}" y2="{Fy:.1f}" '
                f'stroke="{SERIES[1]}" stroke-width="2.2"/>')
    body.append(_t((hx + Fx) / 2, hy - 10, f"{sc.front_ticks} ticks from the hub",
                   11, SERIES[1], "middle", weight=600))
    body.append(_t((hx + Fx) / 2, hy + 18, "the front leg", 10.5, SERIES[1],
                   "middle"))
    body.append(f'<circle cx="{hx:.1f}" cy="{hy:.1f}" r="9" fill="{GROUND}" '
                f'stroke="{INK}" stroke-width="2"/>')
    body.append(_t(hx + 14, hy - 12, "hub", 12, INK, weight=600))
    body.append(_t(hx + 14, hy - 25, f"{sc.hub_industry} industry, "
                   f"{ships_per_tick(sc.hub_industry):g} ships a tick", 9.5, MUTED))
    body.append(f'<rect x="{Fx - 7:.1f}" y="{Fy - 7:.1f}" width="14" height="14" '
                f'fill="{GROUND}" stroke="{INK}" stroke-width="2"/>')
    body.append(_t(Fx + 14, Fy + 4, "front star", 12, INK, weight=600))
    body.append(_t(Fx + 14, Fy + 17, "where the ships need to be", 9.5, MUTED))

    # The words, under the picture.
    gy = 420.0
    terms = [
        ("leg", ["one trip between two stars. A carrier covers 10 units a tick, so a",
                 "leg takes distance / 10 ticks, rounded up. Feeder 3 is 79 units",
                 "from the hub: 8 ticks."]),
        ("front leg", ["the hub-to-front trip. Everything keys off its length in ticks,",
                       "because the front carrier's round trip (2 x "
                       f"{sc.front_ticks} = {2 * sc.front_ticks} ticks here)",
                       "is how often the hub gets emptied."]),
        ("round trip", ["there and back. A looping carrier lands on the hub once per",
                        "round trip: feeder 1 every 8 ticks, feeder 5 every 24."]),
        ("hub pause", ["a waypoint from the hub to itself, action Do Nothing. Costs one",
                       "tick, and unlike the delay field it repeats every lap.",
                       "Ten of them hold a carrier at the hub for ten ticks."]),
        ("phase", ["where a loop is in its lap when you set it. Two loops of the",
                   "same length stay in step, or out of step, forever."]),
        ("built to landed", ["the ticks between a ship being built on a feeder and being",
                             "dropped on the front star. The number the plans are judged by."]),
    ]
    col_w = 410.0
    for k, (term, lines) in enumerate(terms):
        x = (k % 2) * col_w
        y = gy + (k // 2) * 54
        body.append(_t(x, y, term, 11, INK, weight=600))
        for j, line in enumerate(lines):
            body.append(_t(x + 92, y + j * 13.5, line, 10, INK))
    body.append(_t(0, height - 8,
                   "Distances and industry are the simulation's. Nothing here is "
                   "special: any hub with several feeders and one road to the front "
                   "is this picture.", 11, MUTED))
    return _svg(width, height, "".join(body), "The setup")


def figure_timeline(sc: Scenario, arms: Sequence[str], ticks: int) -> str:
    """One panel per plan, stacked on a shared tick axis: a row per carrier
    showing where it is on every tick, front-carrier hub landings ruled
    across, and beneath it the ships sitting on the hub after each tick. The
    picture the leg figure sums up."""
    width = 820.0
    left, right = 96.0, 36.0
    row_h, pile_h = 15.0, 64.0
    top = 44.0
    pw = width - left - right
    labels = dict((k, l) for k, l, _ in ARMS)
    gs = games(sc)
    traces = {}
    peak = 1
    for key in arms:
        g = gs[key]
        g.run(ticks)
        traces[key] = g
        peak = max(peak, max(g.hub_ships[:ticks]))
    peak = math.ceil(peak / 50) * 50

    def px(t):
        return left + t / ticks * pw

    body = [_t(0, 16, f"Tick by tick, front {sc.front_ticks} ticks out: what each "
                      "carrier is doing, and what is sitting on the hub",
               13, INK, weight=600)]
    y = top
    for key in arms:
        g = traces[key]
        n_rows = len(g.carriers)
        rows_h = n_rows * row_h
        body.append(_t(0, y - 8, labels[key], 12, INK, weight=600))
        front_ids = [i for i, c in enumerate(g.carriers) if c.id.startswith("front")]
        names = [f"feeder {i + 1}" for i in range(n_rows - len(front_ids))]
        names += ["front carrier"] if len(front_ids) == 1 else \
                 [f"front carrier {k + 1}" for k in range(len(front_ids))]
        landings = sorted({t for t in range(1, ticks) for i in front_ids
                           if g.trace[t][i] == ("at", "hub")
                           and g.trace[t - 1][i][0] == "to"})
        py0 = y + rows_h + 12
        for t in landings:
            body.append(f'<line x1="{px(t):.1f}" y1="{y:.1f}" x2="{px(t):.1f}" '
                        f'y2="{py0 + pile_h:.1f}" stroke="{SERIES[1]}" '
                        f'stroke-dasharray="3 3" opacity="0.8"/>')
        for r in range(n_rows):
            ry = y + r * row_h
            colour = SERIES[4] if r in front_ids[1:] else SERIES[0]
            body.append(_t(left - 8, ry + row_h - 4, names[r], 10, INK, "end"))
            # Runs of the same state become bars.
            t = 0
            while t < ticks:
                state = g.trace[t][r]
                t2 = t
                while t2 + 1 < ticks and g.trace[t2 + 1][r] == state:
                    t2 += 1
                kind, star = state
                if kind == "to" and star == "hub":
                    fill, op = colour, 0.9
                elif kind == "to":
                    fill, op = colour, 0.35
                elif star == "hub" and t2 > t:
                    fill, op = MUTED, 0.45
                else:
                    fill, op = None, 0
                if fill:
                    body.append(f'<rect x="{px(t):.1f}" y="{ry + 2:.1f}" '
                                f'width="{px(t2 + 1) - px(t):.1f}" '
                                f'height="{row_h - 4:.1f}" fill="{fill}" '
                                f'opacity="{op}"/>')
                if (kind == "at" and star == "hub" and t > 0
                        and g.trace[t - 1][r][0] == "to"):
                    body.append(f'<circle cx="{px(t):.1f}" cy="{ry + row_h / 2:.1f}" '
                                f'r="3" fill="{INK}"/>')
                t = t2 + 1

        # Ships on the hub after each tick.
        body.append(_t(left - 8, py0 + pile_h / 2 + 4, "ships on hub", 10, MUTED,
                       "end"))
        body.append(f'<line x1="{px(0):.1f}" y1="{py0 + pile_h:.1f}" '
                    f'x2="{px(ticks):.1f}" y2="{py0 + pile_h:.1f}" stroke="{MUTED}"/>')
        body.append(f'<line x1="{px(0):.1f}" y1="{py0:.1f}" x2="{px(ticks):.1f}" '
                    f'y2="{py0:.1f}" stroke="{GRID}"/>')
        pts = [f"{px(0):.1f},{py0 + pile_h:.1f}"]
        for t in range(ticks):
            yv = py0 + pile_h - g.hub_ships[t] / peak * pile_h
            pts.append(f"{px(t):.1f},{yv:.1f}")
            pts.append(f"{px(t + 1):.1f},{yv:.1f}")
        pts.append(f"{px(ticks):.1f},{py0 + pile_h:.1f}")
        body.append(f'<polygon points="{" ".join(pts)}" fill="{SERIES[0]}" '
                    f'opacity="0.35"/>')
        body.append(_t(px(ticks) + 4, py0 + 4, str(peak), 9.5, MUTED))
        body.append(_t(px(ticks) + 4, py0 + pile_h + 3, "0", 9.5, MUTED))
        top_pile = max(g.hub_ships[:ticks])
        body.append(_t(px(ticks) - 4, py0 + 10, f"peaks at {top_pile}", 10, INK,
                       "end", weight=600))
        y = py0 + pile_h + 40

    axis_y = y - 40
    for t in range(0, ticks + 1, 10):
        body.append(_t(px(t), axis_y + 14, str(t), 9.5, MUTED, "middle"))
    body.append(_t(px(ticks / 2), axis_y + 28, "tick", 10, MUTED, "middle"))

    ly = y + 6
    legend = [(SERIES[0], 0.9, "to the hub, loaded"),
              (SERIES[0], 0.35, "back out, empty"),
              (MUTED, 0.45, "pausing at the hub"),
              (INK, 1.0, "lands on the hub")]
    cursor = 0.0
    for fill, op, text in legend:
        if fill == INK:
            body.append(f'<circle cx="{cursor + 6:.1f}" cy="{ly - 4:.1f}" r="3" '
                        f'fill="{INK}"/>')
        else:
            body.append(f'<rect x="{cursor:.1f}" y="{ly - 10:.1f}" width="12" '
                        f'height="11" fill="{fill}" opacity="{op}"/>')
        body.append(_t(cursor + 17, ly, text, 10.5, INK))
        cursor += 17 + len(text) * 5.6 + 18
    body.append(f'<line x1="{cursor:.1f}" y1="{ly - 10:.1f}" x2="{cursor:.1f}" '
                f'y2="{ly + 1:.1f}" stroke="{SERIES[1]}" stroke-dasharray="3 3"/>')
    body.append(_t(cursor + 8, ly, "a front carrier lands on the hub and collects",
                   10.5, INK))
    height = ly + 30
    body.append(_t(0, height - 8,
                   "Same stars and carriers in every panel; only the waypoints differ. "
                   "Stars start empty, so the first lap carries little. A timed feeder's "
                   "late start is its one-off delay to get in step.",
                   11, MUTED))
    return _svg(width, height, "".join(body), "Tick by tick")


def figure_legs(results: dict[str, dict[str, dict]],
                scenarios: dict[str, Scenario], window: tuple[int, int]) -> str:
    """Where a ship's time goes, arm by arm: one stacked bar per arm, one
    panel per scenario. The bar's length is the mean built-to-landed time;
    its segments are the legs. Timing a feeder moves ticks from the hub
    segment to the feeder segment, and the question is only whether more
    leave than arrive."""
    width = 820.0
    left, right, top = 360.0, 60.0, 34.0
    row_h, gap = 22.0, 30.0
    pw = width - left - right
    hi = max(r["mean_latency"] for arms in results.values() for r in arms.values())
    hi = math.ceil(hi / 5) * 5
    head = 22.0
    block_h = head + len(ARMS) * row_h + gap
    height = top + len(results) * block_h + 80

    def px(v):
        return left + v / hi * pw

    body = [_t(0, 16, "Mean ticks from built to landed on the front, by leg",
               13, INK, weight=600)]
    for v in range(0, hi + 1, 5):
        body.append(f'<line x1="{px(v):.1f}" y1="{top - 4:.1f}" x2="{px(v):.1f}" '
                    f'y2="{top + len(results) * block_h - gap + 6:.1f}" '
                    f'stroke="{GRID}"/>')
        body.append(_t(px(v), top + len(results) * block_h - gap + 22, str(v),
                       10.5, MUTED, "middle"))
    body.append(_t(left + pw / 2, top + len(results) * block_h - gap + 38,
                   "mean ticks, built to landed", 11, MUTED, "middle"))

    for i, (name, arms) in enumerate(results.items()):
        sc = scenarios[name]
        y0 = top + i * block_h
        ft = ", ".join(str(t) for t in sc.feeder_ticks)
        body.append(_t(0, y0 + 12, f"front {sc.front_ticks} ticks out, feeders {ft}",
                       12, INK, weight=600))
        for j, (key, label, colour) in enumerate(ARMS):
            r = arms[key]
            y = y0 + head + j * row_h + 4
            body.append(_t(left - 10, y + row_h - 8, label, 10.5, INK, "end"))
            x = left
            for (stage, fill), ticks in zip(STAGES, r["legs"]):
                w = px(ticks) - px(0)
                if w > 0:
                    body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" '
                                f'height="{row_h - 6:.1f}" fill="{fill}"/>')
                x += w
            body.append(_t(x + 6, y + row_h - 8, f"{r['mean_latency']:.1f}", 10.5,
                           INK))

    ly = height - 34
    cursor = 0.0
    for stage, fill in STAGES:
        body.append(f'<rect x="{cursor:.1f}" y="{ly - 10:.1f}" width="12" '
                    f'height="12" fill="{fill}"/>')
        body.append(_t(cursor + 17, ly, stage, 11, INK))
        cursor += 17 + len(stage) * 5.8 + 22
    body.append(_t(0, height - 8,
                   f"Ships built in ticks {window[0]}-{window[1]}, all landed. The "
                   "loop is drawn at phase zero; see the phase figure for its spread. "
                   "carrierSpeed 10, productionTicks 20, manufacturing 1.", 11, MUTED))
    return _svg(width, height, "".join(body), "Built-to-landed time by leg")


def figure_shapes(results: dict[str, dict[str, dict]],
                  scenarios: dict[str, Scenario], window: tuple[int, int]) -> str:
    """The alternatives to hub and spoke, scored the same way as the plans:
    one stacked bar per shape, one block per scenario, with what each shape
    costs written under its name."""
    width = 820.0
    left, right, top = 330.0, 60.0, 34.0
    row_h, gap, head = 30.0, 34.0, 22.0
    pw = width - left - right
    hi = max(r["mean_latency"] for arms in results.values() for r in arms.values())
    hi = math.ceil(hi / 5) * 5
    block_h = head + (len(SHAPES) + 1) * row_h + gap   # + the no-carrier row
    height = top + len(results) * block_h + 96

    def px(v):
        return left + v / hi * pw

    body = [_t(0, 16, "Other ways to run the same stars: mean ticks from built "
                      "to landed on the front", 13, INK, weight=600)]
    for v in range(0, hi + 1, 5):
        body.append(f'<line x1="{px(v):.1f}" y1="{top - 4:.1f}" x2="{px(v):.1f}" '
                    f'y2="{top + len(results) * block_h - gap + 6:.1f}" '
                    f'stroke="{GRID}"/>')
        body.append(_t(px(v), top + len(results) * block_h - gap + 22, str(v),
                       10.5, MUTED, "middle"))
    body.append(_t(left + pw / 2, top + len(results) * block_h - gap + 38,
                   "mean ticks, built to landed (lower is better)", 11, MUTED,
                   "middle"))

    for i, (name, arms) in enumerate(results.items()):
        sc = scenarios[name]
        y0 = top + i * block_h
        ft = ", ".join(str(t) for t in sc.feeder_ticks)
        hs = max(hyperspace_level(d) for d in sc.direct_distances())
        body.append(_t(0, y0 + 12, f"front {sc.front_ticks} ticks out, feeders {ft}",
                       12, INK, weight=600))
        for j, (key, label, cost) in enumerate(SHAPES):
            r = arms[key]
            y = y0 + head + j * row_h + 4
            body.append(_t(left - 10, y + 9, label, 10.5, INK, "end"))
            body.append(_t(left - 10, y + 21, cost.format(hs=hs), 9.5, MUTED, "end"))
            x = left
            for (stage, fill), t in zip(STAGES, r["legs"]):
                w = px(t) - px(0)
                if w > 0:
                    body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" '
                                f'height="{row_h - 8:.1f}" fill="{fill}"/>')
                x += w
            body.append(_t(x + 6, y + row_h - 12, f"{r['mean_latency']:.1f}", 10.5,
                           INK))
        # The one that needs no carriers at all.
        y = y0 + head + len(SHAPES) * row_h + 4
        body.append(_t(left - 10, y + 9, "industry built on the front star itself",
                       10.5, INK, "end"))
        body.append(_t(left - 10, y + 21, "no carriers", 9.5, MUTED, "end"))
        body.append(_t(left + 6, y + row_h - 12,
                       f"0. Built where they are needed; every tick above is "
                       f"{sc.rate:.1f} ships not at the front.", 10.5, INK))

    ly = height - 50
    cursor = 0.0
    for stage, fill in STAGES:
        body.append(f'<rect x="{cursor:.1f}" y="{ly - 10:.1f}" width="12" '
                    f'height="12" fill="{fill}"/>')
        body.append(_t(cursor + 17, ly, stage, 11, INK))
        cursor += 17 + len(stage) * 5.8 + 22
    body.append(_t(0, height - 24,
                   f"Ships built in ticks {window[0]}-{window[1]}, all landed; the "
                   "same stars, industry and production in every row. Loops at "
                   "phase zero. carrierSpeed 10, productionTicks 20,", 11, MUTED))
    body.append(_t(0, height - 8,
                   "manufacturing 1. Warp gates: 10000 / terraformed resources "
                   "credits each at standard prices; a x2 specialist: 5 specialist "
                   "tokens; a carrier: 25 credits.", 11, MUTED))
    return _svg(width, height, "".join(body), "Other shapes")


def figure_phases(samples: dict[str, list[float]], marks: dict[str, dict[str, float]],
                  scenarios: dict[str, Scenario]) -> str:
    """Where a plain loop lands depending on where its carriers happened to be
    when the loop was set: one strip per scenario, each dot a random phase,
    with the timed schedules marked."""
    width = 820.0
    left, right, top = 200.0, 40.0, 40.0
    row_h = 74.0
    pw = width - left - right
    lo = min(min(v) for v in samples.values())
    hi = max(max(v) for v in samples.values())
    for m in marks.values():
        lo, hi = min(lo, *m.values()), max(hi, *m.values())
    pad = (hi - lo) * 0.06
    lo, hi = lo - pad, hi + pad
    height = top + len(samples) * row_h + 108

    def px(v):
        return left + (v - lo) / (hi - lo) * pw

    body = [_t(0, 16, "Mean ticks from built to landed on the front: a plain "
                      "loop at every phase, against the timed schedules",
               13, INK, weight=600)]
    for k in range(6):
        v = lo + (hi - lo) * k / 5
        body.append(f'<line x1="{px(v):.1f}" y1="{top - 4:.1f}" x2="{px(v):.1f}" '
                    f'y2="{top + len(samples) * row_h - 10:.1f}" stroke="{GRID}"/>')
        body.append(_t(px(v), top + len(samples) * row_h + 6, f"{v:.0f}", 10.5,
                       MUTED, "middle"))
    body.append(_t(left + pw / 2, top + len(samples) * row_h + 22,
                   "mean ticks, built to landed (lower is better)", 11, MUTED,
                   "middle"))

    rng = random.Random(7)
    for i, (name, values) in enumerate(samples.items()):
        y = top + i * row_h + row_h / 2
        sc = scenarios[name]
        ft = ", ".join(str(t) for t in sc.feeder_ticks)
        body.append(_t(left - 12, y - 4, f"front {sc.front_ticks} ticks out",
                       12, INK, "end"))
        body.append(_t(left - 12, y + 12, f"feeders {ft}", 10.5, MUTED, "end"))
        for v in values:
            jitter = (rng.random() - 0.5) * (row_h - 30)
            body.append(f'<circle cx="{px(v):.1f}" cy="{y + jitter:.1f}" r="2.6" '
                        f'fill="{SERIES[0]}" opacity="0.35"/>')
        med = statistics.median(values)
        body.append(f'<line x1="{px(med):.1f}" y1="{y - row_h / 2 + 8:.1f}" '
                    f'x2="{px(med):.1f}" y2="{y + row_h / 2 - 8:.1f}" '
                    f'stroke="{SERIES[0]}" stroke-width="2.5"/>')
        # Two schedules that come out identical (they do whenever the front
        # leg is the longest) share one bar, split top and bottom.
        placed: list[tuple[float, str]] = []
        for key, label, colour in ARMS[1:]:
            v = marks[name][key]
            twin = [c for pv, c in placed if abs(pv - v) < 0.05]
            y1, y2 = y - row_h / 2 + 8, y + row_h / 2 - 8
            if twin:
                y1 = y
            body.append(f'<line x1="{px(v):.1f}" y1="{y1:.1f}" '
                        f'x2="{px(v):.1f}" y2="{y2:.1f}" '
                        f'stroke="{colour}" stroke-width="2.5"/>')
            placed.append((v, colour))

    ly = height - 68
    legend = [("plain loop: one dot per random phase, bar at the median", SERIES[0]),
              *((label, colour) for _, label, colour in ARMS[1:])]
    for j, (label, colour) in enumerate(legend):
        x = (j % 2) * 410
        yy = ly + (j // 2) * 16
        body.append(f'<rect x="{x:.1f}" y="{yy - 10:.1f}" width="3" height="12" '
                    f'fill="{colour}"/>')
        body.append(_t(x + 10, yy, label, 11, INK))
    body.append(_t(0, height - 8,
                   "A loop's phase is where its carriers were when the loop was set. "
                   "Every feeder's and the front carrier's phase is drawn uniformly; "
                   "nothing else changes between dots.", 11, MUTED))
    return _svg(width, height, "".join(body), "Loop phase against timed schedules")


# --------------------------------------------------------------------------


def check_mechanics() -> None:
    """The facts the comparison rests on, exercised on a two-star system:
    travel is ceil(distance / speed) ticks with no dead tick between landing
    and launching, a delayTicks on a looped route fires once, a self-hop
    costs one tick on every lap, and warp gates and speed specialists
    multiply the distance per tick."""
    def two_star(waypoints: list[Waypoint]) -> Game:
        a = Star("a", 0.0, 0.0, 5)
        b = Star("b", 38.0, 0.0, 0)
        return Game([a, b], [Carrier("c", "a", 0.0, 0.0, waypoints)], "b")

    def landings(g: Game, ticks: int = 60) -> list[int]:
        g.run(ticks)
        return [l.tick for l in g.landings]

    plain = landings(two_star([Waypoint("a", "b", "dropAll"),
                               Waypoint("b", "a", "collectAll")]))
    assert plain == [4, 12, 20, 28, 36, 44, 52, 60], plain

    delayed = landings(two_star([Waypoint("a", "b", "dropAll"),
                                 Waypoint("b", "a", "collectAll", delay=3)]))
    assert delayed == [4, 15, 23, 31, 39, 47, 55], delayed   # +3 once, then +0

    hopped = landings(two_star([Waypoint("a", "b", "dropAll"),
                                Waypoint("b", "b", "nothing"),
                                Waypoint("b", "b", "nothing"),
                                Waypoint("b", "b", "nothing"),
                                Waypoint("b", "a", "collectAll")]))
    assert hopped == [4, 15, 26, 37, 48, 59], hopped          # +3 every lap

    # Warp gates at both ends: 38 units at 30 a tick is 2 ticks, so a 4-tick
    # lap; a x2 specialist alone: 38 at 20 a tick, also 2 ticks.
    gated = two_star([Waypoint("a", "b", "dropAll"), Waypoint("b", "a", "collectAll")])
    for star in gated.stars.values():
        star.warp_gate = True
    assert landings(gated, 20) == [2, 6, 10, 14, 18], landings
    fast = two_star([Waypoint("a", "b", "dropAll"), Waypoint("b", "a", "collectAll")])
    fast.carriers[0].speed_mult = 2.0
    assert landings(fast, 20) == [2, 6, 10, 14, 18], landings


def print_plan(sc: Scenario, label: str, plans: Sequence[Plan],
               fronts: Sequence[Plan]) -> None:
    print(f"  {label}:")
    for i, (t, p) in enumerate(zip(sc.feeder_ticks, plans)):
        print(f"    feeder {i + 1} ({t} ticks out, round trip {2 * t}): "
              f"first departure delayed {p.phase}, then {p.wait} pause(s) at the "
              f"hub each lap -> lands every {2 * t + p.wait}")
    tf = sc.front_ticks
    for front in fronts:
        print(f"    front carrier ({tf} ticks out, round trip {2 * tf}): first "
              f"departure delayed {front.phase}, then {front.wait} pause(s) at the "
              f"front each lap -> lands on the hub every {2 * tf + front.wait}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--front", type=float, nargs="*", default=[148.0, 58.0],
                        help="front-line distance(s) from the hub, world units")
    parser.add_argument("--ticks", type=int, default=240, help="ticks to run")
    parser.add_argument("--phases", type=int, default=400,
                        help="random loop phases to sample per scenario")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()

    check_mechanics()

    ticks = args.ticks
    # Latency is read off ships built well after the first lap and long
    # enough before the end that every one of them has landed; latency()
    # refuses to report otherwise.
    window = (3 * PRODUCTION_TICKS, ticks - 5 * PRODUCTION_TICKS)

    scenarios = {f"front{int(d)}": Scenario(front_distance=d) for d in args.front}
    results: dict[str, dict[str, dict]] = {}
    shaped: dict[str, dict[str, dict]] = {}
    samples: dict[str, list[float]] = {}
    marks: dict[str, dict[str, float]] = {}

    for name, sc in scenarios.items():
        gs = games(sc)
        for g in gs.values():
            g.run(ticks)
        results[name] = {k: summarise(g, ticks, window) for k, g in gs.items()}
        marks[name] = {k: results[name][k]["mean_latency"] for k in gs if k != "loop"}

        gs = shapes(sc)
        for g in gs.values():
            g.run(ticks)
        shaped[name] = {k: summarise(g, ticks, window) for k, g in gs.items()}

        rng = random.Random(args.seed)
        draws = []
        for _ in range(args.phases):
            phases = [rng.randrange(2 * t) for t in sc.feeder_ticks]
            g = build(sc, *plan_loop(sc, phases, rng.randrange(2 * sc.front_ticks)),
                      "delay")
            g.run(ticks)
            draws.append(latency(g, *window)["mean"])
        samples[name] = draws

    out = Path(__file__).resolve().parent
    first = next(iter(scenarios.values()))
    figures = {
        "logistics-setup.svg": figure_setup(first),
        "logistics-timeline.svg": figure_timeline(
            first, ("loop", "harmonic", "two-fronts"), 90),
        "logistics-legs.svg": figure_legs(results, scenarios, window),
        "logistics-phases.svg": figure_phases(samples, marks, scenarios),
        "logistics-shapes.svg": figure_shapes(shaped, scenarios, window),
    }
    for fname, svg in figures.items():
        (out / fname).write_text(svg, encoding="utf-8")
        print(f"wrote {out / fname}")

    for name, sc in scenarios.items():
        print(f"\n{name}: feeders {sc.feeder_ticks} ticks out, front "
              f"{sc.front_ticks}, {sc.rate:.2f} ships built per tick, "
              f"ships built in ticks {window[0]}-{window[1]}")
        header = ("arm".ljust(58) + "landed".rjust(8) + "mean lat".rjust(10)
                  + "worst".rjust(7) + "landings".rjust(10) + "mean drop".rjust(11)
                  + "max drop".rjust(10)
                  + "   legs: waiting where built, waiting at hub, in transit")

        def row(label, r):
            print(label.ljust(58) + str(r["delivered"]).rjust(8)
                  + f"{r['mean_latency']:.1f}".rjust(10)
                  + f"{r['worst_latency']:.0f}".rjust(7)
                  + str(r["landings"]).rjust(10)
                  + f"{r['mean_landing']:.1f}".rjust(11)
                  + str(r["max_landing"]).rjust(10)
                  + "   " + ", ".join(f"{x:.1f}" for x in r["legs"]))

        print(header)
        for key, label, _ in ARMS:
            row(label, results[name][key])
        print("-- other shapes")
        for key, label, _ in SHAPES:
            row(label, shaped[name][key])
        hs = [hyperspace_level(d) for d in sc.direct_distances()]
        print(f"   direct hops: {[travel_ticks(d) for d in sc.direct_distances()]} "
              f"ticks, hyperspace levels {hs}")
        d = samples[name]
        q = statistics.quantiles(d, n=20)
        print(f"loop over {len(d)} random phases: mean latency min {min(d):.1f}, "
              f"5% {q[0]:.1f}, median {statistics.median(d):.1f}, "
              f"95% {q[-1]:.1f}, max {max(d):.1f}")
        print_plan(sc, "everyone lands together", *plan_together(sc))
        print_plan(sc, "each feeder matched to the front carrier", *plan_harmonic(sc))


if __name__ == "__main__":
    main()
