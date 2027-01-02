"""Build pickups.html: every free agent ranked for 8-cat, with game details."""
import json
import os
import statistics as st
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from espn_api.basketball import League
from espn_api.basketball.constant import PRO_TEAM_MAP

YEAR = 2027  # ESPN's name for the 2026-27 season
VIEWS = {"last_7": "Last 7", "projected": "Projected", "last_15": "Last 15", "total": "Season"}
COUNTING = ["PTS", "REB", "AST", "STL", "BLK", "3PM"]
PERCENT = {"FG%": ("FGM", "FGA"), "FT%": ("FTM", "FTA")}

league = League(
    league_id=int(os.environ["LEAGUE_ID"]),
    year=YEAR,
    espn_s2=os.getenv("ESPN_S2") or None,
    swid=os.getenv("SWID") or None,
)
players = league.free_agents(size=1000)

# ESPN's list includes waiver players; ask which ones, and when they clear
query = {"players": {"filterStatus": {"value": ["WAIVERS"]}, "limit": 500,
                     "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}}
raw = league.espn_request.league_get(
    params={"view": "kona_player_info", "scoringPeriodId": league.current_week},
    headers={"x-fantasy-filter": json.dumps(query)})
waivers = {e["id"]: e.get("waiverProcessDate") for e in raw.get("players", [])
           if e.get("status") == "WAIVERS"}
print(f"{len(waivers)} players on waivers")
today = date.today()

# NBA team -> upcoming games over the next 7 days
schedule = {}
for team_id, periods in league.pro_schedule.items():
    games = []
    for period in periods.values():
        for g in period:
            when = datetime.fromtimestamp(g["date"] / 1000)
            if today <= when.date() <= today + timedelta(days=7):
                home = g.get("homeProTeamId") == team_id
                other = g.get("awayProTeamId" if home else "homeProTeamId")
                games.append({"d": f"{when:%Y-%m-%d}", "t": g["date"],
                              "opp": ("vs " if home else "@ ") + PRO_TEAM_MAP.get(other, "?")})
    schedule[PRO_TEAM_MAP.get(team_id)] = sorted(games, key=lambda x: x["t"])


API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/"
LOG_DAYS = 30


def get(path):
    try:
        with urllib.request.urlopen(API + path, timeout=20) as r:
            return json.load(r)
    except Exception as error:
        print(f"Warning: {path}: {error}")
        return {}


def code(team):
    return PRO_TEAM_MAP.get(int(team.get("id", 0)), team["abbreviation"])


def box_scores():
    """Per player game logs, plus who played in each game, from ESPN box scores."""
    days = [f"scoreboard?dates={today - timedelta(days=n):%Y%m%d}" for n in range(LOG_DAYS + 1)]
    with ThreadPoolExecutor(8) as ex:
        events = [e for board in ex.map(get, days) for e in board.get("events", [])
                  if e["status"]["type"]["completed"]]
        summaries = list(ex.map(get, [f"summary?event={e['id']}" for e in events]))
    logs, games = {}, []
    for event, summary in zip(events, summaries):
        teams = summary.get("boxscore", {}).get("players", [])
        abbrs = [code(t["team"]) for t in teams]
        for t in teams:
            team = code(t["team"])
            block = t["statistics"][0]
            labels = block.get("labels") or block.get("names")
            played = {}
            for row in block["athletes"]:
                if row.get("didNotPlay") or not row.get("stats"):
                    continue
                line = dict(zip(labels, row["stats"]))
                pid = int(row["athlete"]["id"])
                try:
                    minutes = int(float(line.get("MIN")))
                except (TypeError, ValueError):  # ESPN uses "--" for no data
                    continue
                if not minutes:
                    continue
                played[pid] = (row["athlete"]["displayName"], minutes)
                logs.setdefault(pid, []).append({
                    "when": event["date"], "team": team, "game": len(games),
                    "opp": next((a for a in abbrs if a != team), "?"),
                    **{k: line.get(k, "-") for k in
                       ["MIN", "PTS", "REB", "AST", "STL", "BLK", "3PT", "FG", "FT"]}})
            games.append((team, played))
    print(f"Loaded {len(events)} finished games")
    return logs, games


def regulars(games):
    """Who averages 20+ minutes for each team."""
    latest, minutes = {}, {}
    for team, played in reversed(games):  # oldest first
        for pid, (name, m) in played.items():
            latest[pid] = (team, name)
            minutes.setdefault((pid, team), []).append(m)
    return {pid: (team, name) for pid, (team, name) in latest.items()
            if st.mean(minutes[pid, team]) >= 20}


def zscores(values):
    mean, sd = st.mean(values), st.pstdev(values) or 1
    return [(v - mean) / sd for v in values]


def scores(view):
    pool = [(i, p.stats[f"{YEAR}_{view}"]["avg"]) for i, p in enumerate(players)
            if p.stats.get(f"{YEAR}_{view}", {}).get("avg")]
    if not pool:
        return {}
    total = [0.0] * len(pool)
    columns = [[a.get(c, 0) for _, a in pool] for c in COUNTING]
    for made, att in PERCENT.values():
        base = sum(a.get(made, 0) for _, a in pool) / (sum(a.get(att, 0) for _, a in pool) or 1)
        columns.append([a.get(made, 0) - base * a.get(att, 0) for _, a in pool])
    for column in columns:
        total = [t + z for t, z in zip(total, zscores(column))]
    return {i: (t, a) for t, (i, a) in zip(total, pool)}


ranked = {view: scores(view) for view in VIEWS}
logs, games_played = box_scores()
stars = regulars(games_played)

# Injured teammates right now, including players on fantasy rosters
injured = {}
for p in players + [p for t in league.teams for p in t.roster]:
    if p.injuryStatus in ("OUT", "DAY_TO_DAY", "SUSPENSION"):
        injured.setdefault(p.proTeam, {})[p.name] = p.injuryStatus


def game_log(pid):
    rows = sorted(logs.get(pid, []), key=lambda r: r["when"], reverse=True)
    for r in rows:
        team, played = games_played[r["game"]]
        r["out"] = [name for other, (t, name) in stars.items()
                    if t == team and other != pid and other not in played]
    return [{k: v for k, v in r.items() if k not in ("game", "team")} for r in rows]

def made(value):
    try:
        return float(str(value).split("-")[0])
    except ValueError:
        return 0.0


# What each team allows per game compared with the league average
allowed, seen = {}, {}
for rows in logs.values():
    for r in rows:
        totals = allowed.setdefault(r["opp"], dict.fromkeys(COUNTING, 0.0))
        seen.setdefault(r["opp"], set()).add(r["game"])
        for c in COUNTING:
            totals[c] += made(r.get("3PT" if c == "3PM" else c))
per_game = {t: {c: v / len(seen[t]) for c, v in totals.items()} for t, totals in allowed.items()}
league_avg = {c: st.mean(v[c] for v in per_game.values()) if per_game else 0 for c in COUNTING}


def estimate(player, matchup):
    opp = matchup.split()[-1]
    recent = [player.stats.get(f"{YEAR}_{v}", {}).get("avg") for v in ("last_7", "last_15")]
    recent = [a for a in recent if a]
    if not recent or player.injuryStatus in ("OUT", "SUSPENSION"):
        return None
    est = {k: st.mean(a.get(k, 0) for a in recent) for k in COUNTING + ["FGM", "FGA", "FTM", "FTA"]}
    for c in COUNTING:
        if opp in per_game and league_avg[c]:
            factor = 1 + 0.5 * (per_game[opp][c] / league_avg[c] - 1)  # half weight
            est[c] *= min(1.15, max(0.85, factor))

    # How he did without the regulars who are out now, compared with when they played
    out = {n for n, status in injured.get(player.proTeam, {}).items() if status != "DAY_TO_DAY"}
    rows = logs.get(player.playerId, [])
    without, with_them = [], []
    for r in rows:
        team, played = games_played[r["game"]]
        if team != player.proTeam:
            continue
        sat = any(name in out and t == team and pid not in played for pid, (t, name) in stars.items())
        (without if sat else with_them).append(r)
    if len(without) >= 2 and len(with_them) >= 2:
        weight = len(without) / (len(without) + 4)  # small samples count less
        for c in COUNTING:
            key = "3PT" if c == "3PM" else c
            diff = st.mean(made(r[key]) for r in without) - st.mean(made(r[key]) for r in with_them)
            est[c] = max(0, est[c] + weight * diff)
    # How he has played in this arena compared with all his games
    here = arena_games(player, matchup)
    if here:
        everything = [line for _, line in past[player.playerId]]
        weight = len(here) / (len(here) + 10)  # few visits barely move it
        for c in COUNTING:
            diff = st.mean(stat(x, c) for x in here) - st.mean(stat(x, c) for x in everything)
            est[c] = max(0, est[c] + weight * diff)
    for pct, (m, a) in PERCENT.items():
        est[pct] = est[m] / est[a] if est[a] else 0
    return est


LOG_URL = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/"
SEASONS = [YEAR - 2, YEAR - 1, YEAR]


def history(pid):
    """Every game over three seasons, tagged with the arena (home team's code)."""
    rows = []
    for season in SEASONS:
        try:
            with urllib.request.urlopen(f"{LOG_URL}{pid}/gamelog?season={season}", timeout=20) as r:
                log = json.load(r)
            labels, events = log.get("labels") or log["names"], log["events"]
            for kind in log.get("seasonTypes", []):
                if "preseason" in kind.get("displayName", "").lower():
                    continue
                for category in kind.get("categories", []):
                    for item in category.get("events", []):
                        info = events.get(item["eventId"])
                        line = dict(zip(labels, item["stats"]))
                        if not info or not made(line.get("MIN")):
                            continue
                        side = info.get("opponent" if info.get("atVs") == "@" else "team")
                        if side:
                            rows.append((code({"abbreviation": "?", **side}), line))
        except Exception as error:
            print(f"Warning: history {pid} {season}: {error}")
    return pid, rows


rostered = [p for t in league.teams for p in t.roster]
playing_ids = [p.playerId for p in players + rostered if schedule.get(p.proTeam)
               and p.stats.get(f"{YEAR}_last_15", {}).get("avg")]
with ThreadPoolExecutor(8) as ex:
    past = dict(ex.map(history, playing_ids))
print(f"Loaded {sum(map(len, past.values()))} past games for {len(past)} players")


def arena_of(player, opp):
    side, other = opp.split()
    return other if side == "@" else player.proTeam


def arena_games(player, opp):
    arena = arena_of(player, opp)
    return [line for where, line in past.get(player.playerId, []) if where == arena]


def stat(line, c):
    return made(line.get("3PT" if c == "3PM" else c))


def rank(pool):
    if not pool:
        return {}
    total = [0.0] * len(pool)
    columns = [[a[c] for _, a in pool] for c in COUNTING]
    for m, att in PERCENT.values():
        base = sum(a[m] for _, a in pool) / (sum(a[att] for _, a in pool) or 1)
        columns.append([a[m] - base * a[att] for _, a in pool])
    for column in columns:
        total = [t + z for t, z in zip(total, zscores(column))]
    return {i: (t, a) for t, (i, a) in zip(total, pool)}


matchups = {}
for day in sorted({g["d"] for games in schedule.values() for g in games}):
    pool = []
    for i, p in enumerate(players):
        game = next((g for g in schedule.get(p.proTeam, []) if g["d"] == day), None)
        est = game and estimate(p, game["opp"])
        if est:
            pool.append((i, est))
    for i, (score, a) in rank(pool).items():
        matchups[i, day] = {"score": round(score, 1),
                            **{c: round(a.get(c, 0), 2) for c in ("FGM", "FGA", "FTM", "FTA")},
                            **{c: round(a[c], 1) for c in COUNTING},
                            **{c: round(a[c], 3) for c in PERCENT}}

def arena_summary(player, opp):
    here = arena_games(player, opp)
    if not here:
        return None
    return {"n": len(here), **{c: round(st.mean(stat(x, c) for x in here), 1) for c in COUNTING}}


data = []
for i, p in enumerate(players):
    games = schedule.get(p.proTeam, [])
    stats = {}
    for view in VIEWS:
        if i in ranked[view]:
            score, a = ranked[view][i]
            stats[view] = {"score": round(score, 1),
                           **{c: round(a.get(c, 0), 2) for c in ("FGM", "FGA", "FTM", "FTA")},
                           **{c: round(a.get(c, 0), 1) for c in COUNTING},
                           **{c: round(a.get(c, 0), 3) for c in PERCENT}}
    data.append({
        "name": p.name,
        "team": p.proTeam,
        "pos": getattr(p, "position", ""),
        "injury": p.injuryStatus if isinstance(p.injuryStatus, str) else "",
        "owned": getattr(p, "percent_owned", None),
        "id": p.playerId,
        "waiver": p.playerId in waivers,
        "clears": waivers.get(p.playerId),
        "games": [{**g, "est": matchups.get((i, g["d"])), "arena": arena_summary(p, g["opp"])} for g in games],
        "log": game_log(p.playerId),
        "mates": [f"{n} ({s.replace('_', ' ')})" for n, s in injured.get(p.proTeam, {}).items() if n != p.name],
        "stats": stats,
    })

def roster_entry(p):
    """Same details as a free agent card, for a player on a fantasy team."""
    def line(a):
        return {**{c: round(a.get(c, 0), 2) for c in ("FGM", "FGA", "FTM", "FTA")},
                **{c: round(a.get(c, 0), 1) for c in COUNTING},
                **{c: round(a.get(c, 0), 3) for c in PERCENT}}

    games = []
    for g in schedule.get(p.proTeam, []):
        est = estimate(p, g["opp"])
        games.append({**g, "est": line(est) if est else None, "arena": arena_summary(p, g["opp"])})
    return {
        "name": p.name, "team": p.proTeam, "pos": getattr(p, "position", ""),
        "injury": p.injuryStatus if isinstance(p.injuryStatus, str) else "",
        "owned": getattr(p, "percent_owned", None), "id": p.playerId,
        "games": games, "log": game_log(p.playerId),
        "mates": [f"{n} ({s.replace('_', ' ')})" for n, s in injured.get(p.proTeam, {}).items() if n != p.name],
        "stats": {v: line(p.stats[f"{YEAR}_{v}"]["avg"]) for v in VIEWS
                  if v != "projected" and p.stats.get(f"{YEAR}_{v}", {}).get("avg")},
    }


# Fantasy teams: add up each roster (IR spots left out)
KEYS = COUNTING + ["FGM", "FGA", "FTM", "FTA"]


def team_totals(lines):
    """lines: one list of player stat dicts per fantasy team."""
    pool = []
    for i, roster in enumerate(lines):
        if roster:
            a = {k: sum(x.get(k, 0) for x in roster) for k in KEYS}
            for pct, (m, att) in PERCENT.items():
                a[pct] = a[m] / a[att] if a[att] else 0
            pool.append((i, a))
    return {i: {"score": round(score, 1), "count": len(lines[i]),
                **{c: round(a[c], 1) for c in COUNTING},
                **{c: round(a[c], 3) for c in PERCENT}}
            for i, (score, a) in rank(pool).items()}


active = [[p for p in t.roster if getattr(p, "lineupSlot", "") != "IR"] for t in league.teams]
team_views = {}
for view in VIEWS:
    if view != "projected":
        team_views[view] = team_totals([
            [p.stats[f"{YEAR}_{view}"]["avg"] for p in roster
             if p.stats.get(f"{YEAR}_{view}", {}).get("avg")
             and p.injuryStatus not in ("OUT", "SUSPENSION")]
            for roster in active])

team_days = {}
for day in sorted({g["d"] for games in schedule.values() for g in games}):
    lines = []
    for roster in active:
        ests = []
        for p in roster:
            game = next((g for g in schedule.get(p.proTeam, []) if g["d"] == day), None)
            est = game and estimate(p, game["opp"])
            if est:
                ests.append(est)
        lines.append(ests)
    team_days[day] = team_totals(lines)

teams = [{"name": t.team_name,
          "players": [roster_entry(p) for p in t.roster],
          "stats": {view: totals.get(i) for view, totals in team_views.items()},
          "days": {day: totals.get(i) for day, totals in team_days.items()}}
         for i, t in enumerate(league.teams)]

# Standings now, and projected through each day of this week (Mon-Sun)
STARTERS = 10  # only this many players per team count each day
most = "MOST" in str(getattr(league.settings, "scoring_type", ""))
index = {t.team_id: i for i, t in enumerate(league.teams)}
now_ms = datetime.now().timestamp() * 1000
week_end = today + timedelta(days=6 - today.weekday())

try:
    boxes = [b for b in league.box_scores() if b.home_team in league.teams and b.away_team in league.teams]
except Exception as error:
    print(f"Warning: no current matchups: {error}")
    boxes = []


def remaining(i, day):
    ests = []
    for p in active[i]:
        game = next((g for g in schedule.get(p.proTeam, []) if g["d"] == day and g["t"] > now_ms), None)
        est = game and estimate(p, game["opp"])
        if est:
            ests.append(est)
    return sorted(ests, key=lambda e: e["PTS"] + e["REB"] + e["AST"], reverse=True)[:STARTERS]


standings = {"now": [[t.team_name, t.wins, t.losses, t.ties] for t in league.teams], "days": {}}
totals = [dict.fromkeys(KEYS, 0.0) for _ in league.teams]
for box in boxes:
    for team, got in ((box.home_team, box.home_stats), (box.away_team, box.away_stats)):
        for k in KEYS:
            totals[index[team.team_id]][k] = float((got or {}).get(k, {}).get("value") or 0)

def week_days(current, sp):
    """Scoring days of this matchup week (same rules as the league website)."""
    mp = getattr(league.settings, "matchup_periods", None) or {}
    full = sorted(int(x) for x in (mp.get(str(current)) or mp.get(current) or []))
    ids = getattr(league, "matchup_ids", None) or {}
    played = sorted(int(x) for x in (ids.get(current) or []))
    if len(full) > 1 and sp in full and all(d in full for d in played):
        return full
    return list(range(played[0], sp + 1)) if played else [sp]


def use_live_totals():
    """ESPN's matchup totals lag until a day is final, so add up each day's starters."""
    current = int(league.currentMatchupPeriod)
    sp = int(league.scoringPeriodId)
    live = {}
    days = [d for d in week_days(current, sp) if d <= sp]
    for d in days:
        for b in league.box_scores(scoring_period=d, matchup_total=False):
            for team, lineup in ((b.home_team, b.home_lineup), (b.away_team, b.away_lineup)):
                if not hasattr(team, "team_id"):
                    continue
                t = live.setdefault(team.team_id, dict.fromkeys(KEYS, 0.0))
                for pl in lineup:
                    if pl.slot_position in ("BE", "IR"):
                        continue
                    line = pl.points_breakdown or {}
                    for k in KEYS:
                        v = line.get(k, line.get("3PTM", 0) if k == "3PM" else 0)
                        t[k] += float(v.get("value", 0) if isinstance(v, dict) else v or 0)
    if all(team_id in live for team_id in index):
        for team_id, i in index.items():
            totals[i] = live[team_id]
        print(f"Week totals built from {len(days)} days of box scores")
    else:
        print("Warning: daily box scores incomplete, using ESPN's matchup totals")


if boxes:
    try:
        use_live_totals()
    except Exception as error:
        print(f"Warning: live totals failed, using ESPN's matchup totals: {error}")


def score(h, a):
    """Categories won, lost and tied by team h against team a."""
    won = lost = tied = 0
    for c in COUNTING + list(PERCENT):
        if c in PERCENT:
            m, att = PERCENT[c]
            x, y = (totals[j][m] / (totals[j][att] or 1) for j in (h, a))
        else:
            x, y = round(totals[h][c]), round(totals[a][c])
        won, lost, tied = won + (x > y), lost + (x < y), tied + (x == y)
    return won, lost, tied


def week_rows():
    rows = []
    for box in boxes:
        h, a = index[box.home_team.team_id], index[box.away_team.team_id]
        rows.append([box.home_team.team_name, box.away_team.team_name, *score(h, a)])
    return rows


def week_totals():
    """One row per team: name, then the 8 category totals."""
    return [[t.team_name] + [round(totals[i][c]) for c in COUNTING]
            + [round(totals[i][m] / totals[i][a], 4) if totals[i][a] else 0 for m, a in PERCENT.values()]
            for i, t in enumerate(league.teams)] if boxes else []


standings["week"] = {"now": week_rows(), "days": {}, "totals": week_totals(), "totalDays": {}}

for day in sorted(d for d in team_days if d <= f"{week_end:%Y-%m-%d}") if boxes else []:
    for i, total in enumerate(totals):
        for est in remaining(i, day):
            for k in KEYS:
                total[k] += est[k]
    table = [row[:] for row in standings["now"]]
    for box in boxes:
        h, a = index[box.home_team.team_id], index[box.away_team.team_id]
        won, lost, tied = score(h, a)
        if most:
            won, lost, tied = int(won > lost), int(lost > won), int(won == lost)
        for j, result in ((h, (won, lost, tied)), (a, (lost, won, tied))):
            for n in range(3):
                table[j][n + 1] += result[n]
    standings["days"][day] = table
    standings["week"]["days"][day] = week_rows()
    standings["week"]["totalDays"][day] = week_totals()

PAGE = """<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pickups</title>
<link rel="icon" type="image/png" href="icon.png">
<link rel="apple-touch-icon" href="icon.png">
<style>
body{font-family:system-ui;margin:0 auto;max-width:640px;padding:14px;background:#0f1115;color:#eee}
h2{margin:4px 0}small,.dim{color:#9aa3b2}
nav{position:sticky;top:0;background:#0f1115;padding:8px 0}
button,input,select{font-size:15px;border-radius:20px;border:1px solid #333a47;background:#1a1e26;color:#eee;padding:8px 12px;margin:3px}
button.on{background:#ff7a29;border-color:#ff7a29;color:#111}
input{width:calc(100% - 34px)}
details{background:#1a1e26;border-radius:12px;margin:8px 0;padding:12px}
summary{list-style:none;display:flex;justify-content:space-between;gap:8px}
.score{font-weight:700;color:#ff7a29}.tag{color:#ff6b6b;font-size:12px}
img{width:140px;display:block;margin:8px auto}
.log{overflow-x:auto;max-height:260px}table{border-collapse:collapse;white-space:nowrap;font-size:13px}td,th{padding:5px 7px;border-bottom:1px solid #333a47;text-align:left}
details details{background:#242a35}details details .grid div{background:#1a1e26}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin:10px 0;text-align:center}
.grid div{background:#242a35;border-radius:8px;padding:6px}
</style>
<h2>Free agent pickups</h2>
<small>Game dates are US Eastern; tip-off times are your local time. Updated __NOW__ ET. Tap a player.</small>
<nav><div><button id="tab-fa">Free agents</button><button id="tab-teams">Teams</button><button id="tab-mock">Mock pickup</button><button id="tab-table">Table</button></div><div id="views"></div><select id="day"></select><span id="fa"><button id="only" class="on">Plays that day</button><button id="hide">Hide OUT</button><button id="wv">Waivers</button>
<input id="q" placeholder="Search player or team"></span></nav>
<div id="mock"><select id="mt"></select><select id="md"></select><select id="ma"></select></div>
<div id="list"></div>
<script>
const standings = __TABLE__, teams = __TEAMS__, players = __DATA__, views = __VIEWS__, cats = __CATS__;
let view = "last_7", only = true, hide = false, wv = false;
const dayName = d => new Date(d + "T12:00:00").toLocaleDateString([], {weekday: "short", month: "short", day: "numeric"});
const tip = t => new Date(t).toLocaleString([], {weekday: "short", hour: "numeric", minute: "2-digit"});
const cols = ["MIN", "PTS", "REB", "AST", "STL", "BLK", "3PT", "FG", "FT"];
const logTable = p => p.log.length ? `<div class="log"><table><tr><th>Date</th><th>Opp</th>${cols.map(c => `<th>${c}</th>`).join("")}<th>Regulars who sat</th></tr>${p.log.map(g => `<tr><td>${new Date(g.when).toLocaleDateString("en-US", {timeZone: "America/New_York", month: "numeric", day: "numeric"})}</td><td>${esc(g.opp)}</td>${cols.map(c => `<td>${esc(g[c])}</td>`).join("")}<td>${esc(g.out.join(", ") || "-")}</td></tr>`).join("")}</table></div>` : `<p class="dim">No games in the last 30 days.</p>`;
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c => "&#" + c.charCodeAt(0) + ";");
const fmt = (c, v) => c.endsWith("%") ? v.toFixed(3) : v.toFixed(1);
let tab = "fa";
function card(p, rank) {
    const day = $("day").value;
    const on = p => p.games.find(g => g.d === day);
    const s = view === "projected" ? on(p)?.est : p.stats[view];
    const tag = p.injury && p.injury !== "ACTIVE" ? ` <span class="tag">${esc(p.injury.replaceAll("_", " "))}</span>` : "";
    const grid = s ? `<div class="grid">${cats.map(c => `<div><small>${c}</small><br>${fmt(c, s[c])}</div>`).join("")}</div>` : `<p class="dim">No ${views[view]} stats.</p>`;
    return `<details><summary><span>${rank}<b>${esc(p.name)}</b>${tag}<br><small>${esc(p.team)} · ${esc(p.pos)} · ${esc(on(p) ? on(p).opp + ", " + tip(on(p).t) : "no game that day")}${p.waiver ? `<br>On waivers, ${p.clears ? "clears " + esc(tip(p.clears)) : "clear time unknown"}` : ""}</small></span><span class="score">${s ? s.score ?? "" : "-"}</span></summary>
      <img loading="lazy" alt="" src="https://a.espncdn.com/i/headshots/nba/players/full/${p.id}.png" onerror="this.remove()">
      ${grid}<p><b>Teammates injured now</b><br>${p.mates.map(esc).join("<br>") || "None listed"}</p>
      ${on(p) ? `<p><b>Past 3 seasons in this arena</b><br>${on(p).arena ? `${on(p).arena.n} games: ` + cats.slice(0, 6).map(c => `${on(p).arena[c]} ${c}`).join(", ") : "No games found"}</p>` : ""}
      <p><b>Game log</b> (swipe sideways)</p>${logTable(p)}
      <p><b>Upcoming</b><br>${p.games.map(g => esc(dayName(g.d) + " " + g.opp)).join("<br>") || "None"}</p>
      ${p.owned == null ? "" : `<p class="dim">Rostered in ${p.owned}% of ESPN leagues</p>`}</details>`;
}
function drawTeams() {
  const day = $("day").value;
  const get = t => view === "projected" ? t.days[day] : t.stats[view];
  $("list").innerHTML = [...teams].sort((a, b) => (get(b)?.score ?? -99) - (get(a)?.score ?? -99)).map((t, i) => {
    const s = get(t);
    const grid = s ? `<div class="grid">${cats.map(c => `<div><small>${c}</small><br>${fmt(c, s[c])}</div>`).join("")}</div>` : `<p class="dim">No stats for this view.</p>`;
    const note = s ? `${s.count} ${view === "projected" ? "playing that day" : "healthy players counted"}` : "";
    return `<details><summary><span>${i + 1}. <b>${esc(t.name)}</b><br><small>${note}</small></span><span class="score">${s ? s.score : "-"}</span></summary>
      ${grid}<p><b>Roster</b> (tap a player)</p>${t.players.map(p => card(p, "")).join("")}</details>`;
  }).join("") || "<p>No teams found.</p>";
}
const ks = ["PTS","REB","AST","STL","BLK","3PM","FGM","FGA","FTM","FTA"];
function sum(list, day) {
  const t = Object.fromEntries(ks.map(k => [k, 0]));
  list.forEach(p => {
    const s = view === "projected" ? p.games.find(g => g.d === day)?.est : p.stats[view];
    if (s && !["OUT", "SUSPENSION"].includes(p.injury)) ks.forEach(k => t[k] += s[k] || 0);
  });
  t["FG%"] = t.FGA ? t.FGM / t.FGA : 0;
  t["FT%"] = t.FTA ? t.FTM / t.FTA : 0;
  return t;
}
const option = (v, text) => `<option value="${v}">${esc(text)}</option>`;
function fillDrop() {
  $("md").innerHTML = option("", "Drop: nobody") + teams[+$("mt").value || 0].players.map((p, i) => option(i, "Drop: " + p.name)).join("");
}
function drawMock() {
  const roster = teams[+$("mt").value || 0].players, drop = $("md").value, add = $("ma").value;
  const next = roster.filter((p, i) => drop === "" || i !== +drop).concat(add === "" ? [] : [players[+add]]);
  const list = view === "projected" ? days : [null];
  $("list").innerHTML = list.map(d => {
    const a = sum(roster, d), b = sum(next, d);
    return `<details open><summary><b>${d ? dayName(d) : views[view]}</b></summary><table><tr><th>Cat</th><th>Now</th><th>With move</th><th>Change</th></tr>${cats.map(c => {
      const x = b[c] - a[c], n = c.endsWith("%") ? 3 : 1;
      return `<tr><td>${c}</td><td>${a[c].toFixed(n)}</td><td>${b[c].toFixed(n)}</td><td style="color:${x > 0 ? "#5fd38a" : x < 0 ? "#ff6b6b" : "#9aa3b2"}">${x > 0 ? "+" : ""}${x.toFixed(n)}</td></tr>`;
    }).join("")}</table></details>`;
  }).join("");
}
function ranked(title, rows) {
  if (!rows?.length) return "";
  const n = rows.length;
  const full = rows.map(r => {
    const ranks = cats.map((c, k) => 1 + rows.filter(o => o[k + 1] > r[k + 1]).length);
    return { r, ranks, pts: ranks.reduce((a, b) => a + b, 0) };
  }).sort((a, b) => a.pts - b.pts);
  const color = k => `hsl(${120 * (n - k) / (n - 1 || 1)},55%,27%)`;
  return `<details open><summary><b>${title}</b></summary><div style="overflow-x:auto"><table><tr><th>#</th><th>Team</th>${cats.map(c => `<th>${c}</th>`).join("")}<th>Pts</th></tr>${full.map(x => `<tr><td>${1 + full.filter(o => o.pts < x.pts).length}</td><td>${esc(x.r[0])}</td>${cats.map((c, k) => `<td style="background:${color(x.ranks[k])}">${c.endsWith("%") ? (100 * x.r[k + 1]).toFixed(2) + "%" : x.r[k + 1]}<sup>${x.ranks[k]}</sup></td>`).join("")}<td><b>${x.pts}</b></td></tr>`).join("")}</table></div><small>Each team is ranked in every category. Lowest total wins.</small></details>`;
}
function drawTable() {
  const day = $("day").value, later = standings.days[day];
  const pct = r => (r[1] + r[3] / 2) / (r[1] + r[2] + r[3] || 1);
  const show = (title, rows) => `<details open><summary><b>${title}</b></summary><table><tr><th>#</th><th>Team</th><th>W-L-T</th></tr>${[...rows].sort((a, b) => pct(b) - pct(a)).map((r, i) => `<tr><td>${i + 1}</td><td>${esc(r[0])}</td><td>${r[1]}-${r[2]}-${r[3]}</td></tr>`).join("")}</table></details>`;
  const wk = (title, rows) => `<details open><summary><b>${title}</b></summary>${rows.map(m => `<p>${esc(m[0])} <span class="score">${m[2]}-${m[3]}-${m[4]}</span> vs ${esc(m[1])}</p>`).join("") || "<p class='dim'>No matchups found.</p>"}</details>`;
  const week = standings.week.days[day];
  $("list").innerHTML = "<h3>This week</h3>" + ranked("Ranked now", standings.week.totals) + (standings.week.totalDays[day] ? ranked("Projected through " + dayName(day), standings.week.totalDays[day]) : "") + wk("Matchups now", standings.week.now) + (week ? wk("Matchups projected through " + dayName(day), week) : "") + "<h3>Season standings</h3>" + show("Now", standings.now) + (later ? show("Projected through " + dayName(day), later) : "<p class='dim'>Pick a day in this week to see a projection.</p>");
}
function draw() {
  $("tab-mock").className = tab === "mock" ? "on" : "";
  $("tab-table").className = tab === "table" ? "on" : "";
  $("mock").hidden = tab !== "mock";
  $("tab-fa").className = tab === "fa" ? "on" : "";
  $("tab-teams").className = tab === "teams" ? "on" : "";
  $("fa").hidden = tab !== "fa";
  document.querySelectorAll("#views button").forEach(b => b.className = b.dataset.v === view ? "on" : "");
  if (tab === "teams") return drawTeams();
  if (tab === "mock") return drawMock();
  if (tab === "table") return drawTable();
  const q = $("q").value.toLowerCase();
  const day = $("day").value;
  const on = p => p.games.find(g => g.d === day);
  const statsOf = p => view === "projected" ? on(p)?.est : p.stats[view];
  const rows = players.filter(p => (wv ? p.waiver : !only || on(p)) && (!hide || !["OUT", "SUSPENSION"].includes(p.injury)) && (p.name + " " + p.team).toLowerCase().includes(q))
    .sort((a, b) => (statsOf(b)?.score ?? -99) - (statsOf(a)?.score ?? -99));
  $("list").innerHTML = rows.map((p, i) => card(p, `${i + 1}. `)).join("") || "<p>No players found.</p>";
  document.querySelectorAll("#views button").forEach(b => b.className = b.dataset.v === view ? "on" : "");
  $("only").className = only ? "on" : "";
  $("hide").className = hide ? "on" : "";
  $("wv").className = wv ? "on" : "";
}
$("views").innerHTML = Object.entries(views).map(([k, v]) => `<button data-v="${k}">${v}</button>`).join("");
$("views").onclick = e => { if (e.target.dataset.v) { view = e.target.dataset.v; draw(); } };
$("only").onclick = () => { only = !only; draw(); };
$("q").oninput = draw;
$("tab-fa").onclick = () => { tab = "fa"; draw(); };
$("tab-teams").onclick = () => { tab = "teams"; draw(); };
$("wv").onclick = () => { wv = !wv; draw(); };
$("hide").onclick = () => { hide = !hide; draw(); };
const todayET = new Date().toLocaleDateString("en-CA", {timeZone: "America/New_York"});
const days = [...new Set(players.flatMap(p => p.games.map(g => g.d)))].sort().filter(d => d >= todayET);
$("day").innerHTML = days.map(d => `<option value="${d}">${dayName(d)}</option>`).join("");
$("day").onchange = draw;
$("tab-mock").onclick = () => { tab = "mock"; draw(); };
$("tab-table").onclick = () => { tab = "table"; draw(); };
$("mt").innerHTML = teams.map((t, i) => option(i, t.name)).join("");
$("ma").innerHTML = option("", "Add: nobody") + players.map((p, i) => [p.name, i]).sort().map(([n, i]) => option(i, "Add: " + n)).join("");
fillDrop();
$("mt").onchange = () => { fillDrop(); draw(); };
$("md").onchange = $("ma").onchange = draw;
draw();
</script>
"""

page = (PAGE.replace("__NOW__", f"{datetime.now():%b %-d, %-I:%M %p}")
        .replace("__VIEWS__", json.dumps(VIEWS))
        .replace("__CATS__", json.dumps(COUNTING + list(PERCENT)))
        .replace("__TEAMS__", json.dumps(teams).replace("<", "\\u003c"))
        .replace("__TABLE__", json.dumps(standings).replace("<", "\\u003c"))
        .replace("__DATA__", json.dumps(data).replace("<", "\\u003c")))
with open("pickups.html", "w", encoding="utf-8") as f:
    f.write(page)
print(f"Wrote pickups.html with {len(data)} players")
