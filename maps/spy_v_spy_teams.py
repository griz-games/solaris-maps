#!/usr/bin/env python3
"""Build Spy v Spy for teams: 24 players in six teams of four, on six grown pods.

The pods are spy_v_spy_irregular.py's, grown, seated and priced by its code:
four players to a pod, a pulsar at the middle, a black hole post over each
player's shoulder and a gateway beside each player. Only the pricing inputs
differ - ordinary stars on the base game's 10-50, and binaries rolled by
percentage like the other special stars (see ORDINARY_NR). Every per-player band that
map holds, this one holds too - check() there runs here, all but its wormhole
checks, which assume its own deal. What this file decides is which team each
seat belongs to, and where the wormholes go.

Who sits where
    Six teams, six pods, four seats to a pod, and no pod seats two players of
    one team. So every pod is a four-way fight between four different teams,
    and every team is split over four pods and has nobody in the other two.
    Which two is a cycle: put the pods in a ring, and the pod at position i is
    the one without teams i and i+1. That is as even as six into four goes -
    every pair of teams shares two or three pods, never one and never four.
    (Fifteen pairs and thirty-six shared pods: it cannot be the same for all.)

Where the wormholes go
    spy_v_spy_irregular deals each pod's eight wormhole ends round-robin over
    the other pods, which needs the pod count less one to divide eight. Five
    does not, so here the links are dealt by team, and not every pair of pods
    is linked.

    A player's link is the map's theme: a team's four gateways open into the
    two pods it has nobody in, two into each, and each lands on a post watching
    a different resident. It follows that

      * every pod is spied on by exactly the two teams not seated in it, two
        posts each, and each of its four players has one post on them;
      * a team can see every pod on the map - four by living there, the other
        two through its posts - and spies on four different enemy teams;
      * a player's gateway never opens beside a teammate;
      * a pod's four gateways reach four different pods, and its four posts
        are reached from the same four: every pod but the one opposite it in
        the cycle. So each pod is linked twice to each of four pods, once each
        way, and not at all to the fifth.

    Every rule here is stated round the cycle, so turning the cycle one step
    carries the teams and the links onto themselves: every pod and every team
    stands in the same place in the map's design. Every link runs gateway to
    post.

Team balance
    Which seat in a pod goes to which of its four teams, and which pod takes
    which position in the cycle, change nothing about the stars. They are
    chosen last, by search, so the teams' summed openings, reach, territory and
    road come out as level as the pods allow.

Run:  python maps/spy_v_spy_teams.py               # 24 players, 6 teams of 4
      python maps/spy_v_spy_teams.py --render      # and the figures
      python maps/spy_v_spy_teams.py --search 12   # rank master seeds
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from maps import spy_v_spy_irregular as grown                 # noqa: E402
from solarismap import generate, geometry, model, validate   # noqa: E402

dist = geometry.dist
point_of = grown.point_of
spread = grown.spread

# --------------------------------------------------------------------------
# CONFIG
# --------------------------------------------------------------------------

# The ":6" is the winner of `--search 12` on the base-game resources below:
# per-player spreads summing to 1.57 against 1.67 for the bare seed, and team
# spreads to 0.30. Two of the twelve were rejected, one on a per-player band and
# one on a team band.
SEED = "spy-v-spy-teams:6"

N_TEAMS = 6
TEAM_SIZE = grown.PLAYERS_PER_POD                       # 4: one player in each pod a team is in
N_PODS = N_TEAMS
N_PLAYERS = N_TEAMS * TEAM_SIZE                         # 24

OUTPUT = ROOT / "out" / "spy_v_spy_teams.json"

# Resources, set to the base game's rather than spy_v_spy_irregular's. An
# ordinary star is the game's own 10-50 a channel, and every kind of special
# star is a percentage roll - nebula, asteroid field and binary alike - where
# the 36p makes a binary of every star with a channel over 48.
ORDINARY_NR = (10, 50)
SPECIAL_PERCENTAGE = 15.0                               # of each pod's field, each kind

# What every player starts with in the bank, where spy_v_spy_irregular gives 500
# and 5. Technologies are left as that map sets them.
STARTING_CREDITS = 1000
STARTING_SPECIALIST_TOKENS = 10

# The cycle, relative to team t. Team t sits in the pods at positions t+1 to
# t+4 and has nobody at t or t-1. A member's gateway is fixed by which of the
# four they sit in: (position of the pod it opens into, team of the player
# whose post it lands on), both counted from t.
#
#   sits at t+1  ->  pod t,   watching team t+5
#   sits at t+2  ->  pod t,   watching team t+4
#   sits at t+3  ->  pod t-1, watching team t+2
#   sits at t+4  ->  pod t-1, watching team t+1
#
# The pod at t seats t+2..t+5 and the pod at t-1 seats t+1..t+4, so every
# watched team really is in the pod watched. Three things follow, and the table
# is the one that gives all three:
#
#   * two gateways into each missing pod, watching four different teams;
#   * the pod at position i hears from team i on its i+4 and i+5 residents and
#     from team i+1 on its i+2 and i+3 - each of its four players exactly once;
#   * the four players in the pod at position q reach q+1, q+2, q+4 and q+5:
#     every pod but the opposite one, once each. Any other split of members
#     between t and t-1 makes a pod's gateways double up on one pod instead.
SPY_ROUTES = {1: (0, 5), 2: (0, 4), 3: (-1, 2), 4: (-1, 1)}

# What the teams are levelled on: the per-player measures spy_v_spy_irregular
# bands, summed over each team's four players.
TEAM_MEASURES = ("openings", "wealth", "territory", "core_ticks",
                 "economy", "industry", "science")
SEATING_RESTARTS = 6                                    # hill-climbs per cycle order

# Team totals, (max - min) / mean over the six teams. Set off the first build
# with margin, and over the twelve seeds of `--search 12` they rejected one.
# As with spy_v_spy_irregular's bands, a seed that fails one wants another
# seed, not a wider band.
MAX_TEAM_SPREAD = {
    "openings": 0.20,
    "wealth": 0.08,
    "territory": 0.15,
    "core_ticks": 0.12,
    "economy": 0.12,
    "industry": 0.12,
    "science": 0.12,
}

# Cosmetic - Solaris assigns its own colours and shapes - but it is what makes
# the mix readable in a figure: one colour per team, and the four members of a
# team drawn in four different shapes, so colour and shape name a player.
TEAM_COLOURS = [("Red", "#ff5a5a"), ("Yellow", "#f2d44e"), ("Green", "#7bd66b"),
                ("Cyan", "#4fd0e0"), ("Blue", "#7c8cff"), ("Magenta", "#e070e0")]
MEMBER_SHAPES = grown.SEAT_SHAPES
POD_NAMES = "ABCDEF"


# --------------------------------------------------------------------------
# Seating the teams
# --------------------------------------------------------------------------


def player_values(stars: list[dict]) -> dict[tuple[int, int], dict[str, float]]:
    """Each seat's per-player measures, keyed by (pod, seat)."""
    m = grown.measure(stars)
    capitals = {s["playerId"]: s for s in stars if s["homeStar"]}
    out: dict[tuple[int, int], dict[str, float]] = {}
    for index, player_id in enumerate(m["owned"]):
        capital = capitals[player_id]
        row = {key: m[key][index] for key in ("openings", "wealth", "territory", "core_ticks")}
        row.update({name: values[index] for name, values in m["channels"].items()})
        out[(capital["_pod"], capital["_seat"])] = row
    return out


def residents(position: int) -> list[int]:
    """The four teams seated in the pod at `position` of the cycle."""
    return [(position + k) % N_TEAMS for k in range(2, 2 + TEAM_SIZE)]


def team_totals(values: dict[tuple[int, int], dict[str, float]],
                team_of: dict[tuple[int, int], int]) -> dict[str, list[float]]:
    totals = {key: [0.0] * N_TEAMS for key in TEAM_MEASURES}
    for seat, team in team_of.items():
        for key in TEAM_MEASURES:
            totals[key][team] += values[seat][key]
    return totals


def seating_score(values, team_of) -> float:
    totals = team_totals(values, team_of)
    return sum(spread(totals[key]) for key in TEAM_MEASURES)


def seat_teams(values: dict[tuple[int, int], dict[str, float]]
               ) -> tuple[list[int], dict[tuple[int, int], int]]:
    """The cycle order and the seat-to-team assignment with the most level teams.

    Two free choices, neither of which moves a star. The cycle order decides
    which teams share which pods - 60 distinct orders once rotations and
    reflections are set aside, few enough to try them all. Within a pod, which
    seat goes to which of its four teams is 24 ways a pod and 24^6 over the
    map, too many to try, so it is hill-climbed: swap two seats in a pod while
    that levels the teams, from a few deterministic starts.
    """
    rng = generate.Rng(f"{SEED}:teams")
    best: tuple[float, list[int], dict[tuple[int, int], int]] | None = None
    for rest in itertools.permutations(range(1, N_PODS)):
        if rest[0] > rest[-1]:
            continue                            # the same cycle read the other way round
        order = [0, *rest]
        for restart in range(SEATING_RESTARTS):
            team_of: dict[tuple[int, int], int] = {}
            for position, pod in enumerate(order):
                teams = residents(position)
                if restart:
                    rng.shuffle(teams)
                for seat, team in enumerate(teams):
                    team_of[(pod, seat)] = team
            score = seating_score(values, team_of)
            while True:
                move, move_score = None, score
                for pod in range(N_PODS):
                    for a, b in itertools.combinations(range(TEAM_SIZE), 2):
                        team_of[(pod, a)], team_of[(pod, b)] = team_of[(pod, b)], team_of[(pod, a)]
                        trial = seating_score(values, team_of)
                        team_of[(pod, a)], team_of[(pod, b)] = team_of[(pod, b)], team_of[(pod, a)]
                        if trial < move_score - 1e-12:
                            move, move_score = (pod, a, b), trial
                if move is None:
                    break
                pod, a, b = move
                team_of[(pod, a)], team_of[(pod, b)] = team_of[(pod, b)], team_of[(pod, a)]
                score = move_score
            if best is None or score < best[0] - 1e-12:
                best = (score, list(order), dict(team_of))
    assert best is not None
    return best[1], best[2]


# --------------------------------------------------------------------------
# Assembly
# --------------------------------------------------------------------------


def deal_team_wormholes(stars: list[dict], order: list[int],
                        team_of: dict[tuple[int, int], int]) -> None:
    """Every player's gateway to the post SPY_ROUTES names."""
    position = {pod: index for index, pod in enumerate(order)}
    seat_of = {(pod, team): seat for (pod, seat), team in team_of.items()}
    posts = {(s["_pod"], s["_slot"] // 2): s for s in stars if s["_role"] == "post"}
    gates = {(s["_pod"], s["_slot"] // 2): s for s in stars if s["_role"] == "gateway"}
    for (pod, seat), team in sorted(team_of.items()):
        into, watched = SPY_ROUTES[(position[pod] - team) % N_TEAMS]
        target = order[(team + into) % N_TEAMS]
        model.link_wormhole(gates[(pod, seat)],
                            posts[(target, seat_of[(target, (team + watched) % N_TEAMS)])])


def build() -> tuple[list[dict], list[dict], list[dict]]:
    grown.SEED = SEED
    grown.configure(N_PODS, round_robin=False)
    grown.NR_MIN, grown.NR_MAX = ORDINARY_NR
    grown.TERRAIN_PERCENTAGES = {"isNebula": SPECIAL_PERCENTAGE,
                                 "isAsteroidField": SPECIAL_PERCENTAGE}
    grown.BINARY_PERCENTAGE = SPECIAL_PERCENTAGE
    grown.STARTING_CREDITS = STARTING_CREDITS
    grown.STARTING_CREDITS_SPECIALISTS = STARTING_SPECIALIST_TOKENS
    stars, players = grown.build(deal=None)

    order, team_of = seat_teams(player_values(stars))
    deal_team_wormholes(stars, order, team_of)

    position = {pod: index for index, pod in enumerate(order)}
    by_id = {p["id"]: p for p in players}
    members: list[list[str]] = [[] for _ in range(N_TEAMS)]
    for capital in sorted((s for s in stars if s["homeStar"]), key=lambda s: int(s["playerId"])):
        pod, seat = capital["_pod"], capital["_seat"]
        team = team_of[(pod, seat)]
        capital["_team"] = team
        members[team].append(capital["playerId"])
        alias, value = TEAM_COLOURS[team]
        player = by_id[capital["playerId"]]
        player["colour"] = {"alias": alias, "value": value}
        # Offset 1..4 round the cycle from the team: each member a different one.
        player["shape"] = MEMBER_SHAPES[(position[pod] - team) % N_TEAMS - 1]
    for star in stars:
        if star["playerId"] is not None and not star["homeStar"]:
            star["_team"] = next(c["_team"] for c in stars
                                 if c["homeStar"] and c["playerId"] == star["playerId"])

    teams = [{"id": str(team + 1), "name": f"Team {team + 1}", "players": members[team],
              "_order": order} for team in range(N_TEAMS)]
    return stars, players, teams


# --------------------------------------------------------------------------
# Measurements and checks
# --------------------------------------------------------------------------


def team_measures(stars: list[dict], teams: list[dict]) -> dict[str, list[float]]:
    m = grown.measure(stars)
    index = {player_id: i for i, player_id in enumerate(m["owned"])}
    rows = {key: m[key] for key in ("openings", "wealth", "territory", "core_ticks")}
    rows.update(m["channels"])
    return {key: [sum(rows[key][index[p]] for p in team["players"]) for team in teams]
            for key in TEAM_MEASURES}


def links(stars: list[dict]) -> list[tuple[dict, dict]]:
    """(gateway, post) for every wormhole, read off the stars."""
    by_id = {s["id"]: s for s in stars}
    return [(by_id[s["wormHoleToStarId"]], s) for s in stars
            if s["isBlackHole"] and s["wormHoleToStarId"] is not None]


def check(stars: list[dict], players: list[dict], teams: list[dict]) -> None:
    """The per-player bands, then everything the team layer promises.

    Read off the finished stars and teams, not off the seating that produced
    them, so a mistake in the dealing cannot also hide in the checking.
    """
    # spy_v_spy_irregular's wormhole checks are skipped - they assume its own
    # round-robin deal - and every link is checked below instead.
    grown.check(stars, players, wormholes=False)

    failures: list[str] = []

    def require(condition: bool, message: str) -> None:
        if not condition:
            failures.append(message)

    # --- every wormhole ---------------------------------------------------
    by_id = {s["id"]: s for s in stars}
    order = teams[0]["_order"]
    position = {pod: index for index, pod in enumerate(order)}
    per_way = {pair: 0 for pair in itertools.permutations(range(N_PODS), 2)}
    ends = 0
    for star in stars:
        if star["wormHoleToStarId"] is None:
            continue
        ends += 1
        other = by_id[star["wormHoleToStarId"]]
        require(other["wormHoleToStarId"] == star["id"],
                f"wormhole {star['id']} -> {other['id']} is not reciprocal")
        require(other["_pod"] != star["_pod"], f"wormhole {star['id']} does not leave its pod")
        require(star["isBlackHole"] != other["isBlackHole"],
                f"wormhole {star['id']} <-> {other['id']} is not gateway to post")
        if not star["isBlackHole"]:
            per_way[(star["_pod"], other["_pod"])] += 1
    require(ends == 2 * N_PLAYERS, f"{ends} wormhole ends, expected {2 * N_PLAYERS}")
    for (a, b), count in per_way.items():
        expected = 0 if (position[b] - position[a]) % N_PODS == N_PODS // 2 else 1
        require(count == expected,
                f"pod {POD_NAMES[a]} has {count} gateway(s) into pod {POD_NAMES[b]}, "
                f"expected {expected}")

    team_of_player = {p: int(t["id"]) - 1 for t in teams for p in t["players"]}
    capitals = {s["playerId"]: s for s in stars if s["homeStar"]}
    owner_at = {(c["_pod"], c["_seat"]): pid for pid, c in capitals.items()}
    pod_teams = {pod: [team_of_player[pid] for (p, _), pid in owner_at.items() if p == pod]
                 for pod in range(N_PODS)}

    require(len(teams) == N_TEAMS, f"{len(teams)} teams, expected {N_TEAMS}")
    require(sorted(team_of_player) == sorted(capitals),
            "teams do not cover every player exactly once")
    for team in teams:
        require(len(team["players"]) == TEAM_SIZE,
                f"{team['name']} has {len(team['players'])} players, expected {TEAM_SIZE}")
        pods = {capitals[p]["_pod"] for p in team["players"]}
        require(len(pods) == TEAM_SIZE,
                f"{team['name']} is in {len(pods)} pods, expected one player in each of {TEAM_SIZE}")

    # --- the mix: four different teams in every pod -----------------------
    for pod, seated in pod_teams.items():
        require(len(set(seated)) == TEAM_SIZE,
                f"pod {POD_NAMES[pod]} seats teams {sorted(t + 1 for t in seated)}, "
                f"expected four different ones")
    for a, b in itertools.combinations(range(N_TEAMS), 2):
        shared = sum(1 for seated in pod_teams.values() if a in seated and b in seated)
        require(shared in (2, 3),
                f"teams {a + 1} and {b + 1} share {shared} pods, expected 2 or 3")

    # --- the spies --------------------------------------------------------
    spies_in: dict[int, list[int]] = {pod: [] for pod in range(N_PODS)}
    watched_by: dict[int, list[int]] = {team: [] for team in range(N_TEAMS)}
    # Each link as its own pod sees it: the spy's team, the pod it opens into
    # and the team it watches, all counted round the cycle from that pod.
    seen_from: dict[int, list[tuple[int, int, int]]] = {pod: [] for pod in range(N_PODS)}
    for gateway, post in links(stars):
        require(gateway["_role"] == "gateway" and post["_role"] == "post",
                f"wormhole {gateway['id']} <-> {post['id']} is not a player's gateway "
                f"to a player's post")
        spy = team_of_player[owner_at[(gateway["_pod"], gateway["_slot"] // 2)]]
        mark = team_of_player[owner_at[(post["_pod"], post["_slot"] // 2)]]
        require(spy not in pod_teams[post["_pod"]],
                f"gateway {gateway['id']} opens into pod {POD_NAMES[post['_pod']]}, "
                f"where Team {spy + 1} already has a player")
        spies_in[post["_pod"]].append(spy)
        watched_by[spy].append(mark)
        here = position[gateway["_pod"]]
        seen_from[gateway["_pod"]].append(((spy - here) % N_TEAMS,
                                           (position[post["_pod"]] - here) % N_PODS,
                                           (mark - here) % N_TEAMS))
    for pod, spies in spies_in.items():
        absent = sorted(set(range(N_TEAMS)) - set(pod_teams[pod]))
        require(sorted(spies) == sorted(absent * 2),
                f"pod {POD_NAMES[pod]} is spied on by teams {sorted(t + 1 for t in spies)}, "
                f"expected each of {[t + 1 for t in absent]} twice")
    for team, marks in watched_by.items():
        require(len(set(marks)) == TEAM_SIZE and team not in marks,
                f"Team {team + 1} watches teams {sorted(t + 1 for t in marks)}, "
                f"expected four different enemies")

    # --- every pod alike --------------------------------------------------
    # Teams are numbered round the same cycle as the pods, so if turning the
    # cycle one step carries the design onto itself, every pod's links read
    # the same from where it stands.
    for pod in range(N_PODS):
        require(sorted((t - position[pod]) % N_TEAMS for t in pod_teams[pod])
                == list(range(2, 2 + TEAM_SIZE)),
                f"pod {POD_NAMES[pod]} does not seat the four teams after it in the cycle")
    shapes = {tuple(sorted(seen)) for seen in seen_from.values()}
    require(len(shapes) == 1,
            f"pods' links differ round the cycle: {len(shapes)} different patterns")

    # --- level teams ------------------------------------------------------
    for key, values in team_measures(stars, teams).items():
        require(spread(values) <= MAX_TEAM_SPREAD[key],
                f"team {key} spread {spread(values):.3f} is over the "
                f"{MAX_TEAM_SPREAD[key]:.2f} band ({min(values):.0f}..{max(values):.0f})")

    if failures:
        raise SystemExit("team check failed:\n  " + "\n  ".join(failures))


def report(stars: list[dict], players: list[dict], teams: list[dict]) -> None:
    grown.report(stars, players)

    team_of_player = {p: int(t["id"]) - 1 for t in teams for p in t["players"]}
    capitals = {s["playerId"]: s for s in stars if s["homeStar"]}
    owner_at = {(c["_pod"], c["_seat"]): pid for pid, c in capitals.items()}
    order = teams[0]["_order"]

    print()
    print(f"teams               {N_TEAMS} of {TEAM_SIZE}; every pod seats four different teams")
    print(f"cycle               pods {' '.join(POD_NAMES[p] for p in order)}  "
          f"(neighbours share three teams, the rest two)")
    print(f"links               each pod twice to every pod but the one opposite in the cycle, "
          f"once each way")
    print()
    print(f"  {'pod':<5}{'seats teams':<16}{'spied on by':<14}")
    for pod in range(N_PODS):
        seated = sorted(team_of_player[owner_at[(pod, seat)]] + 1 for seat in range(TEAM_SIZE))
        absent = sorted(set(range(1, N_TEAMS + 1)) - set(seated))
        print(f"  {POD_NAMES[pod]:<5}{' '.join(map(str, seated)):<16}"
              f"{' '.join(map(str, absent))} (2 posts each)")
    print()
    print(f"  {'team':<8}{'colour':<9}{'players (pod)':<36}spies watch")
    for team in teams:
        t = int(team["id"]) - 1
        where = "  ".join(f"{p}({POD_NAMES[capitals[p]['_pod']]})" for p in team["players"])
        marks = []
        for gateway, post in links(stars):
            if team_of_player[owner_at[(gateway["_pod"], gateway["_slot"] // 2)]] == t:
                mark = owner_at[(post["_pod"], post["_slot"] // 2)]
                marks.append(f"{mark}(T{team_of_player[mark] + 1})")
        print(f"  {team['name']:<8}{TEAM_COLOURS[t][0]:<9}{where:<36}{' '.join(sorted(marks))}")
    print()
    print(f"{'team fairness':<24}{'spread':>8}{'worst':>9}{'best':>9}   band")
    for key, values in team_measures(stars, teams).items():
        print(f"  {key:<22}{spread(values):>8.3f}{min(values):>9.0f}{max(values):>9.0f}"
              f"   <= {MAX_TEAM_SPREAD[key]:.2f}")


# --------------------------------------------------------------------------
# Figures
# --------------------------------------------------------------------------


def render_figures(data: dict, stars: list[dict], teams: list[dict]) -> None:
    """The whole ring in team colours, and one pod with its spy links named.

    `stars` is the build's own list, scratch fields and all: the written JSON
    carries no roles, and the callouts need to know which star is whose.
    """
    from solarismap import render

    out_dir = OUTPUT.parent
    stem = OUTPUT.stem
    cores = {s["_pod"]: s for s in stars if s["_role"] == "core"}
    team_of_player = {p: int(t["id"]) - 1 for t in teams for p in t["players"]}
    capitals = {s["playerId"]: s for s in stars if s["homeStar"]}
    owner_at = {(c["_pod"], c["_seat"]): pid for pid, c in capitals.items()}
    by_id = {s["id"]: s for s in stars}
    pod_reach = max(dist(point_of(s), point_of(cores[s["_pod"]])) for s in stars)

    def marks(ctx, scale: float = 1.0, labels: bool = True):
        for pod, core in cores.items():
            cx, cy = point_of(core)
            yield ctx.circle(cx, cy, 40 * scale, ctx.palette.amber, 2.4 * scale, 0.95)
            if labels:
                yield ctx.text(cx, cy - 72 * scale, f"pod {POD_NAMES[pod]}", 34 * scale,
                               ctx.palette.amber, weight="700")
        for post in (s for s in stars if s["_role"] == "post"):
            cx, cy = point_of(post)
            yield ctx.circle(cx, cy, grown.POST_TERRAIN_SCAN, ctx.palette.green, 1.6, 0.30,
                             dash="14 10")
            yield ctx.circle(cx, cy, grown.POST_SCAN, ctx.palette.green, 1.4, 0.20,
                             dash="6 12")

    # The whole ring is ~9000u across, so anything sized for one pod vanishes.
    # Text and rings are scaled off the view box, and every capital gets a ring
    # in its team's colour so four colours to a pod read without zooming in.
    # The legend goes in the middle of the ring, which is empty - the pods sit
    # round the origin - and each pod's name on the side facing it, clear of the
    # capitals.
    def legend(ctx):
        size = ctx.view_box[2] / 70
        y = -size * 1.4 * (len(teams) + 1) / 2
        yield ctx.text(0, y, "teams", size, ctx.palette.paper, weight="700")
        for team in teams:
            t = int(team["id"]) - 1
            pods = " ".join(sorted(POD_NAMES[capitals[p]["_pod"]] for p in team["players"]))
            y += size * 1.4
            yield ctx.text(0, y, f"{team['name']}: pods {pods}", size, TEAM_COLOURS[t][1],
                           weight="700")
        for pod, core in cores.items():
            cx, cy = point_of(core)
            inward = math.atan2(-cy, -cx)
            yield ctx.text(cx + (pod_reach + size) * math.cos(inward),
                           cy + (pod_reach + size) * math.sin(inward) + size / 3,
                           f"pod {POD_NAMES[pod]}", size * 1.2, ctx.palette.amber, weight="700")
        for capital in capitals.values():
            cx, cy = point_of(capital)
            yield ctx.circle(cx, cy, grown.POD_RADIUS_CAP + 40,
                             TEAM_COLOURS[team_of_player[capital["playerId"]]][1], size / 6, 0.9)

    def ring_marks(ctx):
        return (list(marks(ctx, scale=ctx.view_box[2] / 2400, labels=False))
                + list(legend(ctx)))

    whole = render.draw(data, render.Options(resources=True, ships=False, margin=260.0),
                        annotate_over=ring_marks)
    target = out_dir / f"{stem}.svg"
    target.write_text(whole, encoding="utf-8")
    print(f"wrote {target}  ({target.stat().st_size / 1024:.0f} KB, the whole ring)")

    min_x, min_y, width, height = grown._view_box(whole)
    sidecar = out_dir / f"{stem}_targets.json"
    sidecar.write_text(json.dumps({
        "width": round(width, 2), "height": round(height, 2),
        "targets": [{"label": f"Pod {POD_NAMES[pod]}",
                     "x": round((point_of(core)[0] - min_x) / width, 5),
                     "y": round((point_of(core)[1] - min_y) / height, 5),
                     "r": round(pod_reach * 1.35 / width, 5)}
                    for pod, core in sorted(cores.items())]}, indent=1), encoding="utf-8")
    print(f"wrote {sidecar}  ({len(cores)} jump targets)")

    # One pod up close: whose seat is whose, and where every wormhole end in it goes.
    focus = 0
    fx, fy = point_of(cores[focus])
    span = max(dist(point_of(s), (fx, fy)) for s in stars if s["_pod"] == focus)

    def callouts(ctx):
        named = []
        for star in stars:
            if star["_pod"] != focus:
                continue
            if star["homeStar"]:
                team = team_of_player[star["playerId"]]
                named.append((star, f"Team {team + 1}", TEAM_COLOURS[team][1]))
            elif star["_role"] == "post":
                gateway = by_id[star["wormHoleToStarId"]]
                spy = team_of_player[owner_at[(gateway["_pod"], gateway["_slot"] // 2)]]
                named.append((star, f"post: Team {spy + 1}'s spy, from pod "
                              f"{POD_NAMES[gateway['_pod']]}", TEAM_COLOURS[spy][1]))
            elif star["_role"] == "gateway":
                post = by_id[star["wormHoleToStarId"]]
                owner = team_of_player[owner_at[(star["_pod"], star["_slot"] // 2)]]
                mark = team_of_player[owner_at[(post["_pod"], post["_slot"] // 2)]]
                named.append((star, f"Team {owner + 1}'s gateway to pod "
                              f"{POD_NAMES[post['_pod']]}, watching Team {mark + 1}",
                              TEAM_COLOURS[owner][1]))
        for star, label, colour in named:
            cx, cy = point_of(star)
            angle = math.atan2(cy - fy, cx - fx)
            lx, ly = cx + 150 * math.cos(angle), cy + 150 * math.sin(angle)
            anchor = "start" if lx >= cx else "end"
            yield ctx.line(cx, cy, lx, ly, ctx.palette.muted, 1.4, 0.75)
            yield ctx.text(lx + (8 if anchor == "start" else -8), ly + 7, label, 22,
                           colour, anchor=anchor, weight="700")

    pod = render.draw(data, render.Options(resources=True, ships=True, margin=80.0,
                                           focus=(fx, fy, span + 420)),
                      annotate_over=lambda ctx: list(marks(ctx)) + list(callouts(ctx)))
    target = out_dir / f"{stem}_pod.svg"
    target.write_text(pod, encoding="utf-8")
    print(f"wrote {target}  ({target.stat().st_size / 1024:.0f} KB, pod {POD_NAMES[focus]} "
          f"annotated)")


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def search(draws: int) -> None:
    """Grow the map from `draws` master seeds and rank them on fairness."""
    global SEED
    original = SEED
    rows = []
    for draw in range(draws):
        SEED = f"{original}:{draw}" if draw else original
        try:
            stars, players, teams = build()
            check(stars, players, teams)
        except SystemExit as failed:
            print(f"  {SEED:<22} rejected: {str(failed).splitlines()[-1].strip()[:80]}")
            continue
        m = grown.measure(stars)
        players_score = sum(spread(m[key]) for _, key, _ in grown.BANDS)
        team_score = sum(spread(v) for v in team_measures(stars, teams).values())
        rows.append((players_score + team_score, players_score, team_score, SEED))
        print(f"  {SEED:<22} players {players_score:.2f}  teams {team_score:.3f}")
    SEED = original
    if not rows:
        raise SystemExit("no seed produced a map inside the bands")
    rows.sort()
    print(f"\n{'seed':<22}{'total':>8}{'players':>9}{'teams':>8}")
    for total, players_score, team_score, seed in rows:
        print(f"{seed:<22}{total:>8.2f}{players_score:>9.2f}{team_score:>8.3f}")
    print(f"\nfairest of {draws}: SEED = {rows[0][3]!r}")


def main() -> None:
    global OUTPUT
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--render", action="store_true", help="also draw the figures")
    parser.add_argument("--search", type=int, metavar="N", default=None,
                        help="grow the map from N master seeds, rank them, and stop")
    args = parser.parse_args()
    if args.output is not None:
        OUTPUT = args.output
    if args.search is not None:
        search(args.search)
        return

    stars, players, teams = build()
    check(stars, players, teams)
    report(stars, players, teams)

    galaxy_json = model.galaxy(stars, players, carriers=[], teams=teams)
    verdict = validate.validate(galaxy_json)
    for warning in verdict.warnings:
        print(f"warning             {warning}")
    verdict.raise_for_errors()

    model.write(OUTPUT, galaxy_json)
    print(f"\nwrote {OUTPUT}  ({OUTPUT.stat().st_size / 1024:.0f} KB)  "
          f"validated against Solaris's rules")

    if args.render:
        render_figures(galaxy_json, stars, teams)


if __name__ == "__main__":
    main()
