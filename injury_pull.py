"""Pull the latest official NBA injury report (PDF) + today's scoreboard and save them as CSVs.

Writes (in the current folder):
  injuries.csv      game_date, game_time, matchup, team, player, status, reason
  injuries_raw.txt  plain text of the PDF (backup if a column ever parses wrong)
  today_games.csv   game_id, away, home, status, start_utc
  injuries_meta.txt which report was used + when this ran
Uses HTTPS_PROXY only if it is set (the workflow tries direct first, then the proxy).
"""
import csv, datetime as dt, io, re, sys, zoneinfo
import requests, pdfplumber

ET = zoneinfo.ZoneInfo("America/New_York")
BASE = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_{d}_{t}.pdf"
UA = {"User-Agent": "Mozilla/5.0"}
STATUSES = ("Out", "Questionable", "Doubtful", "Probable", "Available")

def candidates(now):
    """Newest-first report names for the last 18 hours (NBA posts every 15 min on game days)."""
    t = now.replace(second=0, microsecond=0, minute=(now.minute // 15) * 15)
    for _ in range(18 * 4):
        d = t.strftime("%Y-%m-%d"); h = t.strftime("%I"); ap = t.strftime("%p")
        yield BASE.format(d=d, t=f"{h}_{t.strftime('%M')}{ap}")      # 2025-26+ format e.g. 05_30PM
        if t.minute == 0: yield BASE.format(d=d, t=f"{h}{ap}")        # older hourly format e.g. 05PM
        t -= dt.timedelta(minutes=15)

def latest_pdf():
    s = requests.Session(); s.headers.update(UA)
    for url in candidates(dt.datetime.now(ET)):
        try:
            r = s.get(url, timeout=20)
            if r.status_code == 200 and r.content[:4] == b"%PDF": return url, r.content
        except requests.RequestException:
            continue
    return None, None

def parse(pdf_bytes):
    rows, raw = [], []
    cols = None; last = {"game_date": "", "game_time": "", "matchup": "", "team": ""}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            raw.append(page.extract_text() or "")
            words = page.extract_words(keep_blank_chars=False, use_text_flow=False, x_tolerance=1.5)
            # find header row x positions on every page
            hdr = {w["text"]: w["x0"] for w in words if w["text"] in ("Game", "Matchup", "Team", "Player", "Current", "Reason")}
            gx = sorted(w["x0"] for w in words if w["text"] == "Game")
            if len(gx) >= 2 and all(k in hdr for k in ("Matchup", "Team", "Player", "Current", "Reason")):
                cols = [("game_date", gx[0]), ("game_time", gx[1]), ("matchup", hdr["Matchup"]), ("team", hdr["Team"]),
                        ("player", hdr["Player"]), ("status", hdr["Current"]), ("reason", hdr["Reason"])]
            if not cols: continue
            hdr_top = min((w["top"] for w in words if w["text"] == "Reason"), default=0)
            lines = {}
            for w in words:
                if w["top"] <= hdr_top + 2: continue
                lines.setdefault(round(w["top"] / 3), []).append(w)
            for _, ws in sorted(lines.items()):
                cell = {k: [] for k, _ in cols}
                for w in sorted(ws, key=lambda w: w["x0"]):
                    k = [c for c, x in cols if w["x0"] >= x - 3]
                    cell[k[-1] if k else cols[0][0]].append(w["text"])
                rec = {k: " ".join(v).strip() for k, v in cell.items()}
                if rec["game_date"].startswith("Page") or "Injury Report" in " ".join(rec.values()): continue
                for k in last:
                    if rec[k]: last[k] = rec[k]
                    else: rec[k] = last[k]
                if rec["player"] and rec["status"] in STATUSES:
                    p = rec["player"]
                    if "," in p: ln, fn = p.split(",", 1); p = f"{fn.strip()} {ln.strip()}"
                    rec["player"] = p; rows.append(rec)
                elif rec["reason"] and rows and not rec["player"]:
                    rows[-1]["reason"] += " " + rec["reason"]          # wrapped reason line
    return rows, "\n".join(raw)

def scoreboard():
    try:
        j = requests.get("https://cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json", headers=UA, timeout=20).json()
        return [dict(game_id=g["gameId"], away=g["awayTeam"]["teamTricode"], home=g["homeTeam"]["teamTricode"],
                     status=g["gameStatusText"], start_utc=g["gameTimeUTC"]) for g in j["scoreboard"]["games"]]
    except Exception as e:
        print("scoreboard failed:", type(e).__name__, str(e)[:120]); return []

if __name__ == "__main__":
    url, pdf = latest_pdf()
    games = scoreboard()
    if games:
        with open("today_games.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(games[0])); w.writeheader(); w.writerows(games)
    if not pdf:
        print("No injury report found in the last 18 hours"); sys.exit(2 if not games else 0)
    rows, raw = parse(pdf)
    open("injuries_raw.txt", "w").write(raw)
    with open("injuries.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["game_date", "game_time", "matchup", "team", "player", "status", "reason"])
        w.writeheader(); w.writerows(rows)
    open("injuries_meta.txt", "w").write(f"report: {url}\nran: {dt.datetime.now(ET):%Y-%m-%d %H:%M ET}\nplayers: {len(rows)}\ngames today: {len(games)}\n")
    print(f"{url} -> {len(rows)} players; {len(games)} games today")
