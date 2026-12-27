"""Build pickups.html: every free agent ranked for 8-cat, with game details."""
import json
import os
import statistics as st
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
today = date.today()
tomorrow = today + timedelta(days=1)

# NBA team -> upcoming games over the next 7 days
schedule = {}
for team_id, periods in league.pro_schedule.items():
    games = []
    for period in periods.values():
        for g in period:
            when = datetime.fromtimestamp(g["date"] / 1000)
            if today < when.date() <= today + timedelta(days=7):
                home = g.get("homeProTeamId") == team_id
                other = g.get("awayProTeamId" if home else "homeProTeamId")
                games.append((when, ("vs " if home else "@ ") + PRO_TEAM_MAP.get(other, "?")))
    schedule[PRO_TEAM_MAP.get(team_id)] = sorted(games)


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
data = []
for i, p in enumerate(players):
    games = schedule.get(p.proTeam, [])
    next_game = next((g for g in games if g[0].date() == tomorrow), None)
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
        "tomorrow": f"{next_game[1]}, {next_game[0]:%-I:%M %p} ET" if next_game else "",
        "week": [f"{when:%a %-m/%-d}: {opp}" for when, opp in games],
        "stats": stats,
    })

PAGE = """<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pickups</title>
<style>
body{font-family:system-ui;margin:0 auto;max-width:640px;padding:14px;background:#0f1115;color:#eee}
h2{margin:4px 0}small,.dim{color:#9aa3b2}
nav{position:sticky;top:0;background:#0f1115;padding:8px 0}
button,input{font-size:15px;border-radius:20px;border:1px solid #333a47;background:#1a1e26;color:#eee;padding:8px 12px;margin:3px}
button.on{background:#ff7a29;border-color:#ff7a29;color:#111}
input{width:calc(100% - 34px)}
details{background:#1a1e26;border-radius:12px;margin:8px 0;padding:12px}
summary{list-style:none;display:flex;justify-content:space-between;gap:8px}
.score{font-weight:700;color:#ff7a29}.tag{color:#ff6b6b;font-size:12px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin:10px 0;text-align:center}
.grid div{background:#242a35;border-radius:8px;padding:6px}
</style>
<h2>Free agent pickups</h2>
<small>Games for __DAY__. Updated __NOW__ ET. Tap a player.</small>
<nav><div id="views"></div><button id="only" class="on">Plays tomorrow</button>
<input id="q" placeholder="Search player or team"></nav>
<div id="list"></div>
<script>
const players = __DATA__, views = __VIEWS__, cats = __CATS__;
let view = "last_7", only = true;
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c => "&#" + c.charCodeAt(0) + ";");
const fmt = (c, v) => c.endsWith("%") ? v.toFixed(3) : v.toFixed(1);
function draw() {
  const q = $("q").value.toLowerCase();
  const rows = players.filter(p => (!only || p.tomorrow) && (p.name + " " + p.team).toLowerCase().includes(q))
    .sort((a, b) => (b.stats[view]?.score ?? -99) - (a.stats[view]?.score ?? -99));
  $("list").innerHTML = rows.map((p, i) => {
    const s = p.stats[view];
    const tag = p.injury && p.injury !== "ACTIVE" ? ` <span class="tag">${esc(p.injury.replaceAll("_", " "))}</span>` : "";
    const grid = s ? `<div class="grid">${cats.map(c => `<div><small>${c}</small><br>${fmt(c, s[c])}</div>`).join("")}</div>` : `<p class="dim">No ${views[view]} stats.</p>`;
    return `<details><summary><span>${i + 1}. <b>${esc(p.name)}</b>${tag}<br><small>${esc(p.team)} · ${esc(p.pos)} · ${esc(p.tomorrow || "no game tomorrow")}</small></span><span class="score">${s ? s.score : "-"}</span></summary>
      ${grid}<p><b>Next 7 days</b> (${p.week.length} games)<br>${p.week.map(esc).join("<br>") || "None"}</p>
      ${p.owned == null ? "" : `<p class="dim">Rostered in ${p.owned}% of ESPN leagues</p>`}</details>`;
  }).join("") || "<p>No players found.</p>";
  document.querySelectorAll("#views button").forEach(b => b.className = b.dataset.v === view ? "on" : "");
  $("only").className = only ? "on" : "";
}
$("views").innerHTML = Object.entries(views).map(([k, v]) => `<button data-v="${k}">${v}</button>`).join("");
$("views").onclick = e => { if (e.target.dataset.v) { view = e.target.dataset.v; draw(); } };
$("only").onclick = () => { only = !only; draw(); };
$("q").oninput = draw;
draw();
</script>
"""

page = (PAGE.replace("__DAY__", f"{tomorrow:%A %b %-d}")
        .replace("__NOW__", f"{datetime.now():%b %-d, %-I:%M %p}")
        .replace("__VIEWS__", json.dumps(VIEWS))
        .replace("__CATS__", json.dumps(COUNTING + list(PERCENT)))
        .replace("__DATA__", json.dumps(data).replace("<", "\\u003c")))
with open("pickups.html", "w", encoding="utf-8") as f:
    f.write(page)
print(f"Wrote pickups.html with {len(data)} players")
