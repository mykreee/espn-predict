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
        abbrs = [t["team"]["abbreviation"] for t in teams]
        for t in teams:
            team = t["team"]["abbreviation"]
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

data = []
for i, p in enumerate(players):
    games = schedule.get(p.proTeam, [])
    stats = {}
    for view in VIEWS:
        if i in ranked[view]:
            score, a = ranked[view][i]
            stats[view] = {"score": round(score, 1),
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
        "games": games,
        "log": game_log(p.playerId),
        "mates": [f"{n} ({s.replace('_', ' ')})" for n, s in injured.get(p.proTeam, {}).items() if n != p.name],
        "stats": stats,
    })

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
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin:10px 0;text-align:center}
.grid div{background:#242a35;border-radius:8px;padding:6px}
</style>
<h2>Free agent pickups</h2>
<small>Game dates are US Eastern; tip-off times are your local time. Updated __NOW__ ET. Tap a player.</small>
<nav><div id="views"></div><select id="day"></select><button id="only" class="on">Plays that day</button><button id="hide">Hide OUT</button><button id="wv">Waivers</button>
<input id="q" placeholder="Search player or team"></nav>
<div id="list"></div>
<script>
const players = __DATA__, views = __VIEWS__, cats = __CATS__;
let view = "last_7", only = true, hide = false, wv = false;
const dayName = d => new Date(d + "T12:00:00").toLocaleDateString([], {weekday: "short", month: "short", day: "numeric"});
const tip = t => new Date(t).toLocaleString([], {weekday: "short", hour: "numeric", minute: "2-digit"});
const cols = ["MIN", "PTS", "REB", "AST", "STL", "BLK", "3PT", "FG", "FT"];
const logTable = p => p.log.length ? `<div class="log"><table><tr><th>Date</th><th>Opp</th>${cols.map(c => `<th>${c}</th>`).join("")}<th>Regulars who sat</th></tr>${p.log.map(g => `<tr><td>${new Date(g.when).toLocaleDateString("en-US", {timeZone: "America/New_York", month: "numeric", day: "numeric"})}</td><td>${esc(g.opp)}</td>${cols.map(c => `<td>${esc(g[c])}</td>`).join("")}<td>${esc(g.out.join(", ") || "-")}</td></tr>`).join("")}</table></div>` : `<p class="dim">No games in the last 30 days.</p>`;
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c => "&#" + c.charCodeAt(0) + ";");
const fmt = (c, v) => c.endsWith("%") ? v.toFixed(3) : v.toFixed(1);
function draw() {
  const q = $("q").value.toLowerCase();
  const day = $("day").value;
  const on = p => p.games.find(g => g.d === day);
  const rows = players.filter(p => (wv ? p.waiver : !only || on(p)) && (!hide || !["OUT", "SUSPENSION"].includes(p.injury)) && (p.name + " " + p.team).toLowerCase().includes(q))
    .sort((a, b) => (b.stats[view]?.score ?? -99) - (a.stats[view]?.score ?? -99));
  $("list").innerHTML = rows.map((p, i) => {
    const s = p.stats[view];
    const tag = p.injury && p.injury !== "ACTIVE" ? ` <span class="tag">${esc(p.injury.replaceAll("_", " "))}</span>` : "";
    const grid = s ? `<div class="grid">${cats.map(c => `<div><small>${c}</small><br>${fmt(c, s[c])}</div>`).join("")}</div>` : `<p class="dim">No ${views[view]} stats.</p>`;
    return `<details><summary><span>${i + 1}. <b>${esc(p.name)}</b>${tag}<br><small>${esc(p.team)} · ${esc(p.pos)} · ${esc(on(p) ? on(p).opp + ", " + tip(on(p).t) : "no game that day")}${p.waiver ? `<br>On waivers, ${p.clears ? "clears " + esc(tip(p.clears)) : "clear time unknown"}` : ""}</small></span><span class="score">${s ? s.score : "-"}</span></summary>
      <img loading="lazy" alt="" src="https://a.espncdn.com/i/headshots/nba/players/full/${p.id}.png" onerror="this.remove()">
      ${grid}<p><b>Teammates injured now</b><br>${p.mates.map(esc).join("<br>") || "None listed"}</p>
      <p><b>Game log</b> (swipe sideways)</p>${logTable(p)}
      <p><b>Upcoming</b><br>${p.games.map(g => esc(dayName(g.d) + " " + g.opp)).join("<br>") || "None"}</p>
      ${p.owned == null ? "" : `<p class="dim">Rostered in ${p.owned}% of ESPN leagues</p>`}</details>`;
  }).join("") || "<p>No players found.</p>";
  document.querySelectorAll("#views button").forEach(b => b.className = b.dataset.v === view ? "on" : "");
  $("only").className = only ? "on" : "";
  $("hide").className = hide ? "on" : "";
  $("wv").className = wv ? "on" : "";
}
$("views").innerHTML = Object.entries(views).map(([k, v]) => `<button data-v="${k}">${v}</button>`).join("");
$("views").onclick = e => { if (e.target.dataset.v) { view = e.target.dataset.v; draw(); } };
$("only").onclick = () => { only = !only; draw(); };
$("q").oninput = draw;
$("wv").onclick = () => { wv = !wv; draw(); };
$("hide").onclick = () => { hide = !hide; draw(); };
const todayET = new Date().toLocaleDateString("en-CA", {timeZone: "America/New_York"});
const days = [...new Set(players.flatMap(p => p.games.map(g => g.d)))].sort().filter(d => d >= todayET);
$("day").innerHTML = days.map(d => `<option value="${d}">${dayName(d)}</option>`).join("");
$("day").onchange = draw;
draw();
</script>
"""

page = (PAGE.replace("__NOW__", f"{datetime.now():%b %-d, %-I:%M %p}")
        .replace("__VIEWS__", json.dumps(VIEWS))
        .replace("__CATS__", json.dumps(COUNTING + list(PERCENT)))
        .replace("__DATA__", json.dumps(data).replace("<", "\\u003c")))
with open("pickups.html", "w", encoding="utf-8") as f:
    f.write(page)
print(f"Wrote pickups.html with {len(data)} players")
