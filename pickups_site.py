"""Build pickups.html: tomorrow's best 8-cat free agents, with a toggle."""
import html
import os
import statistics as st
from datetime import date, timedelta

from espn_api.basketball import League
from espn_api.basketball.constant import PRO_TEAM_MAP

YEAR = 2027  # ESPN's name for the 2026-27 season
VIEWS = ["last_7", "projected"]  # Enter switches between them
PUNT = set(filter(None, os.getenv("PUNT", "").split(",")))
COUNTING = ["PTS", "REB", "AST", "STL", "BLK", "3PM"]
PERCENT = {"FG%": ("FGM", "FGA"), "FT%": ("FTM", "FTA")}

league = League(
    league_id=int(os.environ["LEAGUE_ID"]),
    year=YEAR,
    espn_s2=os.getenv("ESPN_S2"),
    swid=os.getenv("SWID"),
)

LABELS = {"last_7": "last 7 days", "projected": "ESPN projections"}

tomorrow = date.today() + timedelta(days=1)
free_agents = league.free_agents(size=200)

# free_agents() doesn't attach schedules, so look them up by NBA team
teams_playing = set()
for team_id, periods in league.pro_schedule.items():
    for games in periods.values():
        if any(date.fromtimestamp(g["date"] / 1000) == tomorrow for g in games):
            teams_playing.add(PRO_TEAM_MAP[team_id])

def zscores(values):
    mean, sd = st.mean(values), st.pstdev(values) or 1
    return [(v - mean) / sd for v in values]


def ranked(view):
    pool = []
    for p in free_agents:
        avg = p.stats.get(f"{YEAR}_{view}", {}).get("avg")
        if avg:
            pool.append((p, avg))

    if not pool:
        return []

    scores = [0.0] * len(pool)
    for cat in COUNTING:
        if cat not in PUNT:
            for i, z in enumerate(zscores([a.get(cat, 0) for _, a in pool])):
                scores[i] += z

    # Percentages are weighted by attempts, so 2-for-2 doesn't beat real volume
    for cat, (made, att) in PERCENT.items():
        if cat in PUNT:
            continue
        attempts = sum(a.get(att, 0) for _, a in pool)
        base = sum(a.get(made, 0) for _, a in pool) / (attempts or 1)
        impact = [a.get(made, 0) - base * a.get(att, 0) for _, a in pool]
        for i, z in enumerate(zscores(impact)):
            scores[i] += z

    playing = [
        (score, p, a)
        for score, (p, a) in zip(scores, pool)
        if p.injuryStatus not in ("OUT", "SUSPENSION")
        and p.proTeam in teams_playing
    ]
    playing.sort(key=lambda x: x[0], reverse=True)

    return playing[:10]


def table(view):
    rows = ranked(view)
    if not rows:
        return "<p>No players or stats available.</p>"
    cols = COUNTING + list(PERCENT)
    out = "<tr><th>Player</th>" + "".join(f"<th>{c}</th>" for c in cols) + "</tr>"
    for n, (score, p, a) in enumerate(rows, 1):
        flag = " (DTD)" if p.injuryStatus == "DAY_TO_DAY" else ""
        cells = "".join(f"<td>{a.get(c, 0):.1f}</td>" for c in COUNTING)
        cells += "".join(f"<td>{a.get(c, 0):.3f}</td>" for c in PERCENT)
        out += f"<tr><td>{n}. {html.escape(p.name)} ({p.proTeam}){flag}</td>{cells}</tr>"
    return f"<div style='overflow-x:auto'><table>{out}</table></div>"


buttons = "".join(f"<button onclick=\"pick('{v}')\" id='b-{v}'>{LABELS[v]}</button>" for v in VIEWS)
sections = "".join(f"<section id='{v}'>{table(v)}</section>" for v in VIEWS)
page = f"""<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pickups</title>
<style>
body {{ font-family: system-ui; margin: 12px; }}
button {{ padding: 10px 16px; margin-right: 8px; font-size: 16px; }}
button.on {{ background: #222; color: #fff; }}
table {{ border-collapse: collapse; white-space: nowrap; }}
th, td {{ padding: 6px 8px; border-bottom: 1px solid #ccc; text-align: right; }}
td:first-child, th:first-child {{ text-align: left; position: sticky; left: 0; background: #fff; }}
body {{ background: #fff; color: #222; }}
</style>
<h2>Pickups for {tomorrow}</h2>
<p>{buttons}</p>
{sections}
<script>
function pick(view) {{
  document.querySelectorAll("section").forEach(s => s.hidden = s.id !== view);
  document.querySelectorAll("button").forEach(b => b.className = b.id === "b-" + view ? "on" : "");
}}
pick("{VIEWS[0]}");
</script>
"""
with open("pickups.html", "w", encoding="utf-8") as f:
    f.write(page)
print("Wrote pickups.html")
