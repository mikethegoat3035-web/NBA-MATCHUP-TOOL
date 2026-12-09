"""
NBA prop data pull - run on YOUR computer (NBA.com blocks cloud servers, not home internet).

Setup once:   pip install nba_api pandas
Run:          double-click nba_pull.py, or: python nba_pull.py   (defaults to 2025-26)
              python nba_pull.py 2026-27      (once the new season has games)

Output: one zip file (nba_cur_2026-27.zip) in the same folder. Upload that zip to Claude.
This pulls THIS season (2026-27) so far. Keep your nba_data_2025-26 zip too: the board blends the two.
Takes about 6-9 minutes (it pauses between requests so NBA.com doesn't block you).
"""
import sys, os, time, zipfile, subprocess, traceback, re, json
from pathlib import Path

# Work from the folder this script is saved in (so the zip lands next to it)
os.chdir(Path(__file__).resolve().parent)


def pause_and_exit(code=0):
    # Keeps the window open when the script is double-clicked (not when run automatically with --auto)
    if "--auto" in sys.argv:
        sys.exit(code)
    try:
        input("\nPress Enter to close this window...")
    except EOFError:
        pass
    sys.exit(code)


# Install the two libraries automatically the first time
try:
    import pandas as pd
    import nba_api  # noqa: F401
except ImportError:
    print("First run: installing nba_api and pandas (one time only)...")
    subprocess.run([sys.executable, "-m", "pip", "install", "nba_api", "pandas"], check=False)
    try:
        import pandas as pd
        import nba_api  # noqa: F401
    except ImportError:
        print("\nCould not install nba_api/pandas automatically.")
        print("Open Command Prompt and run:  python -m pip install nba_api pandas")
        pause_and_exit(1)

from nba_api.stats.endpoints import (
    synergyplaytypes, leaguedashplayerstats, leaguedashteamstats,
    leaguedashptstats, playerindex,
    leaguedashplayershotlocations, leaguedashteamshotlocations,
    playergamelogs, leaguehustlestatsplayer, scheduleleaguev2,
    teamplayeronoffsummary, leaguedashlineups, leaguedashoppptshot, leaguedashplayerptshot,
)
from nba_api.stats.static import teams as static_teams

_args = [a for a in sys.argv[1:] if not a.startswith("--")]
SEASON = _args[0] if _args else "2026-27"
OUT = Path(f"nba_cur_{SEASON}")   # this season's games so far (blended into last season by the board)
OUT.mkdir(exist_ok=True)
PAUSE = 1.5      # seconds between requests
TIMEOUT = 60

# The 5 core play types (API name -> file name)
PLAY_TYPES = {
    "Isolation": "isolation",
    "PRBallHandler": "pnr_ball_handler",
    "PRRollman": "pnr_roll_man",
    "Postup": "post_up",
    "Spotup": "spot_up",
}
# Tracking tables (API name -> file name)
TRACKING = {
    "CatchShoot": "catch_shoot",
    "PullUpShot": "pull_up",
    "Passing": "passing",
    "Rebounding": "rebounding",
    "Drives": "drives",
    "Possessions": "touches",
}

ok, failed = [], []


def save(name, fetch):
    """Run one request, save it as CSV, retry once if NBA.com is slow."""
    for attempt in (1, 2):
        try:
            df = fetch().get_data_frames()[0]
            if isinstance(df.columns, pd.MultiIndex):   # shot-zone tables: "Restricted Area FGA" etc.
                df.columns = [" ".join(str(x) for x in col if str(x).strip()).strip()
                              for col in df.columns]
            df.to_csv(OUT / f"{name}.csv", index=False)
            ok.append(f"{name} ({len(df)} rows)")
            print(f"  ok   {name}: {len(df)} rows")
            time.sleep(PAUSE)
            return
        except Exception as e:
            if attempt == 1:
                print(f"  retry {name} ({type(e).__name__})")
                time.sleep(5)
            else:
                failed.append(f"{name}: {e}")
                print(f"  FAIL {name}: {e}")


PBP_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
               "Referer": "https://www.pbpstats.com/", "Accept": "application/json, text/plain, */*"}


def pull_wowy(top_n=3, min_minutes=100):
    """PBP Stats WOWY: every player's own stats with each of his team's top-usage teammates ON vs OFF the floor.
    Saves the raw JSON (one file per team/star/state) so nothing is lost if the format changes."""
    import json, requests
    adv_path = OUT / "player_advanced.csv"
    if not adv_path.exists():
        failed.append("pbp_wowy: player_advanced.csv missing, skipped")
        return
    adv = pd.read_csv(adv_path)
    tot_min = adv["MIN"] * adv["GP"] if adv["MIN"].max() < 60 else adv["MIN"]   # advanced table reports per-game minutes
    adv = adv[tot_min >= min_minutes]
    wdir = OUT / "pbp_wowy"
    wdir.mkdir(exist_ok=True)
    n_ok = 0; n_fail = 0
    for team, g in adv.groupby("TEAM_ABBREVIATION"):
        print(f"    {team} ...  ({n_ok} saved so far)", flush=True)
        tid = int(g["TEAM_ID"].iloc[0])
        stars = g.sort_values("USG_PCT", ascending=False).head(top_n)
        # plus each team's two best rebounders (bigs who take boards from teammates), if not already included
        if "REB_PCT" in g.columns:
            bigs = g[~g.PLAYER_ID.isin(stars.PLAYER_ID)].sort_values("REB_PCT", ascending=False).head(2)
            stars = pd.concat([stars, bigs])
        for _, st in stars.iterrows():
            pid = int(st["PLAYER_ID"])
            for state, k in (("on", 1), ("off", 0)):
                params = {"Season": SEASON, "SeasonType": "Regular Season", "TeamId": tid,
                          "Type": "Player", f"0Exactly{k}OnFloor": pid}
                for attempt in (1, 2):
                    try:
                        r = requests.get("https://api.pbpstats.com/get-wowy-stats/nba",
                                         params=params, headers=PBP_HEADERS, timeout=20)
                        r.raise_for_status()
                        data = r.json()
                        with open(wdir / f"{team}_{pid}_{state}.json", "w") as f:
                            json.dump({"team": team, "team_id": tid, "star_id": pid,
                                       "star": st["PLAYER_NAME"], "state": state, "data": data}, f)
                        n_ok += 1
                        time.sleep(1.0)
                        break
                    except Exception as e:
                        if attempt == 2:
                            failed.append(f"pbp_wowy {team} {st['PLAYER_NAME']} {state}: {e}")
                            n_fail += 1
                        time.sleep(3)
                if n_fail >= 6 and n_ok == 0:
                    print("  PBP Stats is not responding - skipping the WOWY step (everything else is saved).")
                    ok.append("pbp_wowy (skipped: no response)")
                    return
    ok.append(f"pbp_wowy ({n_ok} files)")
    print(f"  ok   pbp_wowy: {n_ok} files")
    # Each team's likely starting five (top 5 in minutes per game this season): every player's usage, shots and
    # efficiency while ALL FIVE are on the floor together (the PBP Stats lineup view).
    try:
        gl = pd.read_csv(OUT / "player_game_logs.csv")
        mpg = gl.groupby(["TEAM_ID", "TEAM_ABBREVIATION", "PLAYER_ID"]).MIN.mean().reset_index()
        n5 = 0
        for (tid, team), g in mpg.groupby(["TEAM_ID", "TEAM_ABBREVIATION"]):
            five = g.nlargest(5, "MIN").PLAYER_ID.astype(int).tolist()
            if len(five) < 5: continue
            params = {"Season": SEASON, "SeasonType": "Regular Season", "TeamId": int(tid), "Type": "Player",
                      "0Exactly5OnFloor": ",".join(map(str, five))}
            for attempt in (1, 2):
                try:
                    r = requests.get("https://api.pbpstats.com/get-wowy-stats/nba", params=params, headers=PBP_HEADERS, timeout=20)
                    r.raise_for_status()
                    with open(wdir / f"{team}_starters5_on.json", "w") as f:
                        json.dump({"team": team, "team_id": int(tid), "starters": five, "state": "starters_on", "data": r.json()}, f)
                    n5 += 1; time.sleep(1.0); break
                except Exception as e:
                    if attempt == 2: failed.append(f"starting five {team}: {e}")
                    time.sleep(3)
        ok.append(f"starting-five usage ({n5} teams)")
        print(f"  ok   starting-five usage: {n5} teams")
    except Exception as e:
        failed.append(f"starting-five usage: {e}")



# ---------------- this season's on/off from play-by-play ----------------
# For every game: who was on the floor (GameRotation) + every shot and free throw (PlayByPlayV3).
# Result: each player's shots, threes, FTs and points per 36 WITH and WITHOUT each teammate on the floor.
# Games are cached in nba_cur_<season>/onoff_cache, so daily runs only download new games.
def _clock_tenths(period, clock):
    m = re.match(r"PT(\d+)M([\d.]+)S", str(clock))
    if not m:
        return None
    left = int(m.group(1)) * 60 + float(m.group(2))
    plen = 720 if period <= 4 else 300
    start = (period - 1) * 720 if period <= 4 else 2880 + (period - 5) * 300
    return (start + plen - left) * 10


def _zone(desc, dist, x, y):
    """NBA.com-style zone from the shot location (x/y in tenths of feet from the rim)."""
    try:
        dist = float(dist); x = float(x); y = float(y)
    except Exception:
        return None
    if "3PT" in desc:
        return "Corner 3" if y <= 92 else "Above the Break 3"
    if dist <= 4:
        return "Restricted Area"
    if abs(x) <= 80 and y <= 143:
        return "In The Paint (Non-RA)"
    return "Mid-Range"


ZONES_ALL = ("Restricted Area", "In The Paint (Non-RA)", "Mid-Range", "Corner 3", "Above the Break 3")
AST_RE = re.compile(r"\(([^()]+?) \d+ AST\)")


def pull_onoff():
    from nba_api.stats.endpoints import gamerotation, playbyplayv3
    logs = OUT / "player_game_logs.csv"
    if not logs.exists():
        print("  skip on/off: game logs missing")
        return
    gl = pd.read_csv(logs, dtype={"GAME_ID": str})
    names = dict(zip(gl.PLAYER_ID, gl.PLAYER_NAME))
    games = sorted(gl.GAME_ID.astype(str).str.zfill(10).unique())
    cache = OUT / "onoff_cache"
    cache.mkdir(exist_ok=True)
    loaded = []
    for i, gid in enumerate(games, 1):
        f = cache / f"{gid}.json"
        if f.exists():
            try:
                loaded.append(json.load(open(f)))
                continue
            except Exception:
                pass
        try:
            rot = pd.concat(gamerotation.GameRotation(game_id=gid, timeout=TIMEOUT).get_data_frames())
            rot = rot[["TEAM_ID", "PERSON_ID", "IN_TIME_REAL", "OUT_TIME_REAL"]]
            time.sleep(PAUSE)
            pbp = playbyplayv3.PlayByPlayV3(game_id=gid, timeout=TIMEOUT).get_data_frames()[0]
            keep = [c for c in ("period", "clock", "personId", "teamId", "playerNameI", "actionType", "shotResult", "isFieldGoal",
                                "shotDistance", "xLegacy", "yLegacy", "description") if c in pbp.columns]
            d = {"rot": rot.to_dict("records"), "pbp": pbp[keep].to_dict("records")}
            json.dump(d, open(f, "w"))
            loaded.append(d)
            time.sleep(PAUSE)
        except Exception as e:
            print(f"  on/off: skipped game {gid} ({type(e).__name__})")
        if i % 15 == 0:
            print(f"  on/off: {i}/{len(games)} games")
    agg = {}
    ast = {}      # assister -> zone -> count (where his passes became made shots)
    dfn = {}      # (team, defender) -> dict of opponent shots by zone with him ON / OFF the floor, plus minutes
    for d in loaded:
        rot = pd.DataFrame(d.get("rot", [])); pbp = pd.DataFrame(d.get("pbp", []))
        if rot.empty or pbp.empty:
            continue
        stints = {}
        for r in rot.itertuples():
            stints.setdefault(int(r.PERSON_ID), []).append((float(r.IN_TIME_REAL), float(r.OUT_TIME_REAL)))
        team_of = {int(r.PERSON_ID): int(r.TEAM_ID) for r in rot.itertuples()}
        def is_on(pid, t):
            return any(a < t <= b for a, b in stints.get(pid, []))
        def mins(p, q):
            on_t = off_t = 0.0
            for a, b in stints.get(p, []):
                ov = sum(max(0.0, min(b, d_) - max(a, c)) for c, d_ in stints.get(q, []))
                on_t += ov; off_t += (b - a) - ov
            return on_t / 600.0, off_t / 600.0
        ev = []
        for e in pbp.itertuples():
            try:
                pid = int(getattr(e, "personId", 0) or 0)
            except Exception:
                continue
            if pid not in team_of:
                continue
            at = str(getattr(e, "actionType", ""))
            t = _clock_tenths(int(e.period), e.clock)
            if t is None:
                continue
            desc = str(getattr(e, "description", "")).upper()
            if at in ("Made Shot", "Missed Shot"):
                sv = 3 if "3PT" in desc else 2
                ev.append((pid, t, 1, 1 if sv == 3 else 0, 0, sv if at == "Made Shot" else 0))
            elif at == "Free Throw":
                made = str(getattr(e, "shotResult", "")) == "Made" or ("MISS" not in desc)
                ev.append((pid, t, 0, 0, 1, 1 if made else 0))
        by_team = {}
        for pid, tm in team_of.items():
            by_team.setdefault(tm, []).append(pid)
        # --- assist zones + defensive on/off from every made / missed field goal ---
        last_names = {}
        for e in pbp.itertuples():
            try:
                pid = int(getattr(e, "personId", 0) or 0)
            except Exception:
                continue
            nm = str(getattr(e, "playerNameI", "") or "")
            if pid in team_of and nm:
                last_names.setdefault((team_of[pid], nm.split(". ", 1)[-1].strip().lower()), pid)
        for e in pbp.itertuples():
            at = str(getattr(e, "actionType", ""))
            if at not in ("Made Shot", "Missed Shot"):
                continue
            try:
                pid = int(getattr(e, "personId", 0) or 0)
            except Exception:
                continue
            if pid not in team_of:
                continue
            desc = str(getattr(e, "description", ""))
            z = _zone(desc.upper(), getattr(e, "shotDistance", None), getattr(e, "xLegacy", None), getattr(e, "yLegacy", None))
            t = _clock_tenths(int(e.period), e.clock)
            if z is None or t is None:
                continue
            off_team = team_of[pid]
            made = at == "Made Shot"
            if made:
                m_ = AST_RE.search(desc)
                if m_:
                    who = last_names.get((off_team, m_.group(1).strip().lower()))
                    if who:
                        ast.setdefault(who, {k: 0 for k in ZONES_ALL})[z] += 1
            for dt, dlist in by_team.items():
                if dt == off_team:
                    continue
                for dpid in dlist:
                    D = dfn.setdefault((dt, dpid), {})
                    side = "ON" if is_on(dpid, t) else "OFF"
                    D[f"{z} FGA_{side}"] = D.get(f"{z} FGA_{side}", 0) + 1
                    if made:
                        D[f"{z} FGM_{side}"] = D.get(f"{z} FGM_{side}", 0) + 1
        game_len = max([b for v in stints.values() for _, b in v] + [28800]) / 600.0
        for dt, dlist in by_team.items():
            for dpid in dlist:
                D = dfn.setdefault((dt, dpid), {})
                on_m = sum(b - a for a, b in stints.get(dpid, [])) / 600.0
                D["MIN_ON"] = D.get("MIN_ON", 0) + on_m
                D["MIN_OFF"] = D.get("MIN_OFF", 0) + max(0.0, game_len - on_m)
        for tm, plist in by_team.items():
            for p in plist:
                pe = [x for x in ev if x[0] == p]
                for q in plist:
                    if q == p:
                        continue
                    A = agg.setdefault((tm, p, q), dict(GAMES=0, MIN_ON=0.0, MIN_OFF=0.0, FGA_ON=0, FGA_OFF=0, FG3A_ON=0, FG3A_OFF=0,
                                                         FTA_ON=0, FTA_OFF=0, PTS_ON=0, PTS_OFF=0))
                    mon, moff = mins(p, q)
                    A["GAMES"] += 1; A["MIN_ON"] += mon; A["MIN_OFF"] += moff
                    for (_, tt, fga, f3, fta, pts) in pe:
                        s = "ON" if is_on(q, tt) else "OFF"
                        A["FGA_" + s] += fga; A["FG3A_" + s] += f3; A["FTA_" + s] += fta; A["PTS_" + s] += pts
    out = []
    for (tm, p, q), A in agg.items():
        if A["MIN_ON"] + A["MIN_OFF"] < 30:
            continue
        row = dict(TEAM_ID=tm, PLAYER_ID=p, PLAYER_NAME=names.get(p, p), TEAMMATE_ID=q, TEAMMATE_NAME=names.get(q, q), **A)
        for k in ("FGA", "FG3A", "FTA", "PTS"):
            row[f"{k}_36_ON"] = round(A[f"{k}_ON"] / A["MIN_ON"] * 36, 2) if A["MIN_ON"] > 0 else None
            row[f"{k}_36_OFF"] = round(A[f"{k}_OFF"] / A["MIN_OFF"] * 36, 2) if A["MIN_OFF"] > 0 else None
        out.append(row)
    pd.DataFrame(out).to_csv(OUT / "onoff_pbp.csv", index=False)
    arows = [dict(PLAYER_ID=p, PLAYER_NAME=names.get(p, p), AST_TOTAL=sum(v.values()), **{f"{k} AST": n for k, n in v.items()})
             for p, v in ast.items()]
    pd.DataFrame(arows).to_csv(OUT / "assist_zones_pbp.csv", index=False)
    drows = []
    for (tm, dpid), D in dfn.items():
        if D.get("MIN_ON", 0) < 30:
            continue
        r = dict(TEAM_ID=tm, PLAYER_ID=dpid, PLAYER_NAME=names.get(dpid, dpid), MIN_ON=round(D["MIN_ON"], 1), MIN_OFF=round(D.get("MIN_OFF", 0), 1))
        for z in ZONES_ALL:
            for side in ("ON", "OFF"):
                a, mm = D.get(f"{z} FGA_{side}", 0), D.get(f"{z} FGM_{side}", 0)
                mins_ = D.get(f"MIN_{side}", 0)
                r[f"{z} OPP_FGA_{side}"] = a; r[f"{z} OPP_FGM_{side}"] = mm
                r[f"{z} OPP_FGA_36_{side}"] = round(a / mins_ * 36, 2) if mins_ else None
                r[f"{z} OPP_FG_PCT_{side}"] = round(mm / a, 3) if a else None
        drows.append(r)
    pd.DataFrame(drows).to_csv(OUT / "def_onoff_pbp.csv", index=False)
    ok.append(f"assist_zones_pbp ({len(arows)} players)"); ok.append(f"def_onoff_pbp ({len(drows)} defenders)")
    print(f"  ok   assist zones: {len(arows)} players | defense with/without each player: {len(drows)}")
    ok.append(f"onoff_pbp ({len(out)} rows)")
    print(f"  ok   onoff_pbp: {len(out)} player-teammate pairs from {len(loaded)} games")

def main():
    print(f"Pulling {SEASON} Regular Season...")

    print("Play types (players offense, teams defense):")
    for api_name, file_name in PLAY_TYPES.items():
        save(f"player_off_{file_name}", lambda a=api_name: synergyplaytypes.SynergyPlayTypes(
            season=SEASON, season_type_all_star="Regular Season", per_mode_simple="Totals",
            play_type_nullable=a, player_or_team_abbreviation="P",
            type_grouping_nullable="offensive", timeout=TIMEOUT))
        save(f"team_def_{file_name}", lambda a=api_name: synergyplaytypes.SynergyPlayTypes(
            season=SEASON, season_type_all_star="Regular Season", per_mode_simple="Totals",
            play_type_nullable=a, player_or_team_abbreviation="T",
            type_grouping_nullable="defensive", timeout=TIMEOUT))

    print("Player general:")
    for measure in ("Base", "Advanced"):
        save(f"player_{measure.lower()}", lambda m=measure: leaguedashplayerstats.LeagueDashPlayerStats(
            season=SEASON, season_type_all_star="Regular Season",
            measure_type_detailed_defense=m, per_mode_detailed="Totals", timeout=TIMEOUT))

    print("Player tracking:")
    for api_name, file_name in TRACKING.items():
        save(f"player_track_{file_name}", lambda a=api_name: leaguedashptstats.LeagueDashPtStats(
            season=SEASON, season_type_all_star="Regular Season", per_mode_simple="Totals",
            player_or_team="Player", pt_measure_type=a, timeout=TIMEOUT))

    print("Shot zones (restricted area, paint, mid-range, corner 3, above-break 3):")
    save("player_shot_zones", lambda: leaguedashplayershotlocations.LeagueDashPlayerShotLocations(
        season=SEASON, season_type_all_star="Regular Season", distance_range="By Zone",
        measure_type_simple="Base", per_mode_detailed="Totals", timeout=TIMEOUT))
    save("team_def_shot_zones", lambda: leaguedashteamshotlocations.LeagueDashTeamShotLocations(
        season=SEASON, season_type_all_star="Regular Season", distance_range="By Zone",
        measure_type_simple="Opponent", per_mode_detailed="Totals", timeout=TIMEOUT))

    print("Game logs (minutes trend, game-to-game spread, blowout minutes):")
    save("player_game_logs", lambda: playergamelogs.PlayerGameLogs(
        season_nullable=SEASON, season_type_nullable="Regular Season", timeout=TIMEOUT))

    print("1st-quarter game logs (1Q props):")
    save("player_game_logs_q1", lambda: playergamelogs.PlayerGameLogs(
        season_nullable=SEASON, season_type_nullable="Regular Season", period_nullable=1, timeout=TIMEOUT))

    print("1st-half game logs (1H props):")
    save("player_game_logs_h1", lambda: playergamelogs.PlayerGameLogs(
        season_nullable=SEASON, season_type_nullable="Regular Season", game_segment_nullable="First Half",
        timeout=TIMEOUT))

    print("Defense by shot type (catch-and-shoot, pull-ups, under 10 ft: frequency, 2s/3s, FG% allowed):")
    frames = []
    for rng in ("Catch and Shoot", "Pull Ups", "Less Than 10 ft"):
        for attempt in (1, 2):
            try:
                df = leaguedashoppptshot.LeagueDashOppPtShot(
                    season=SEASON, season_type_all_star="Regular Season", per_mode_simple="Totals",
                    general_range_nullable=rng, timeout=TIMEOUT).get_data_frames()[0]
                df["GENERAL_RANGE"] = rng
                frames.append(df)
                time.sleep(PAUSE)
                break
            except Exception as e:
                if attempt == 2:
                    failed.append(f"team_def_shot_types {rng}: {e}")
                time.sleep(5)
    if frames:
        pd.concat(frames, ignore_index=True).to_csv(OUT / "team_def_shot_types.csv", index=False)
        ok.append(f"team_def_shot_types ({sum(len(f) for f in frames)} rows)")
        print(f"  ok   team_def_shot_types: {sum(len(f) for f in frames)} rows")

    print("Lineups (2-man combos, advanced: usage, pace, ratings with each pair on court):")
    save("lineups_2man", lambda: leaguedashlineups.LeagueDashLineups(
        season=SEASON, season_type_all_star="Regular Season", group_quantity=2,
        measure_type_detailed_defense="Advanced", per_mode_detailed="Totals", timeout=TIMEOUT))

    print("Team on/off by player (30 teams, about 1 minute):")
    frames = []
    for t in static_teams.get_teams():
        for attempt in (1, 2):
            try:
                r = teamplayeronoffsummary.TeamPlayerOnOffSummary(
                    team_id=t["id"], season=SEASON, measure_type_detailed_defense="Advanced",
                    per_mode_detailed="Totals", timeout=TIMEOUT).get_data_frames()
                for df, side in ((r[1], "OFF"), (r[2], "ON")):
                    df = df.copy(); df["COURT_STATUS"] = side; df["TEAM_ABBREVIATION"] = t["abbreviation"]
                    frames.append(df)
                time.sleep(PAUSE)
                break
            except Exception as e:
                if attempt == 2:
                    failed.append(f"onoff {t['abbreviation']}: {e}")
                time.sleep(5)
    if frames:
        pd.concat(frames, ignore_index=True).to_csv(OUT / "team_player_onoff.csv", index=False)
        ok.append(f"team_player_onoff ({sum(len(f) for f in frames)} rows)")
        print(f"  ok   team_player_onoff: {sum(len(f) for f in frames)} rows")

    print("Defense by shot type (what each team allows: catch-and-shoot, pull-ups, close shots):")
    for rng, name in (("Catch and Shoot", "team_opp_shots_catch_shoot"), ("Pullups", "team_opp_shots_pullup"),
                      ("Less Than 10 ft", "team_opp_shots_under10ft")):
        save(name, lambda rng=rng: leaguedashoppptshot.LeagueDashOppPtShot(
            season=SEASON, season_type_all_star="Regular Season", per_mode_simple="Totals",
            general_range_nullable=rng, timeout=TIMEOUT))

    print("Players by shot type (each player's catch-and-shoot, pull-up and under-10-feet shots):")
    for rng, name in (("Catch and Shoot", "player_shots_catch_shoot"), ("Pullups", "player_shots_pullup"),
                      ("Less Than 10 ft", "player_shots_under10ft")):
        save(name, lambda rng=rng: leaguedashplayerptshot.LeagueDashPlayerPtShot(
            season=SEASON, season_type_all_star="Regular Season", per_mode_simple="Totals",
            general_range_nullable=rng, timeout=TIMEOUT))

    print("Hustle (deflections, contested shots - steals/blocks props):")
    save("player_hustle", lambda: leaguehustlestatsplayer.LeagueHustleStatsPlayer(
        season=SEASON, season_type_all_star="Regular Season", per_mode_time="Totals", timeout=TIMEOUT))

    print("PBP Stats WOWY (each player's stats with his team's top-usage teammates on/off, about 3-5 minutes):")
    pull_wowy()

    print("Team context:")
    for measure in ("Advanced", "Opponent", "Four Factors"):
        save(f"team_{measure.lower().replace(' ', '_')}", lambda m=measure: leaguedashteamstats.LeagueDashTeamStats(
            season=SEASON, season_type_all_star="Regular Season",
            measure_type_detailed_defense=m, per_mode_detailed="Totals", timeout=TIMEOUT))

    print("Positions + rosters:")
    save("player_positions", lambda: playerindex.PlayerIndex(season=SEASON, timeout=TIMEOUT))
    # Current rosters (the season after SEASON) so last season's stats follow players to their new teams
    y = int(SEASON[:4]) + 1
    next_season = f"{y}-{str(y + 1)[2:]}"
    save("player_positions_current", lambda: playerindex.PlayerIndex(season=next_season, timeout=TIMEOUT))
    print("Schedule (back-to-backs):")
    save("schedule", lambda: scheduleleaguev2.ScheduleLeagueV2(season=next_season, timeout=TIMEOUT))

    print("Who guards whom (defender matchups, by defending team):")
    from nba_api.stats.endpoints import leagueseasonmatchups
    frames = []
    for t in static_teams.get_teams():
        for attempt in (1, 2):
            try:
                df = leagueseasonmatchups.LeagueSeasonMatchups(season=SEASON, def_team_id_nullable=t["id"], per_mode_simple="Totals",
                                                               timeout=TIMEOUT).get_data_frames()[0]
                df["DEF_TEAM"] = t["abbreviation"]; frames.append(df); time.sleep(PAUSE); break
            except Exception as e:
                if attempt == 2: failed.append(f"matchups {t['abbreviation']}: {e}")
                time.sleep(5)
    if frames:
        pd.concat(frames).to_csv(OUT / "defender_matchups.csv", index=False); ok.append("defender_matchups")
        print(f"  ok   defender_matchups: {sum(len(f) for f in frames)} rows")
    print("Shot quality (how tightly shots are contested: players and defenses):")
    for rng, tag in (("0-2 Feet - Very Tight", "very_tight"), ("2-4 Feet - Tight", "tight"),
                     ("4-6 Feet - Open", "open"), ("6+ Feet - Wide Open", "wide_open")):
        save(f"player_shots_def_{tag}", lambda rng=rng: leaguedashplayerptshot.LeagueDashPlayerPtShot(
            season=SEASON, season_type_all_star="Regular Season", per_mode_simple="Totals", close_def_dist_range_nullable=rng, timeout=TIMEOUT))
        save(f"team_opp_shots_def_{tag}", lambda rng=rng: leaguedashoppptshot.LeagueDashOppPtShot(
            season=SEASON, season_type_all_star="Regular Season", per_mode_simple="Totals", close_def_dist_range_nullable=rng, timeout=TIMEOUT))

    print("This season's on/off from play-by-play (first run takes a while; later runs only add new games):")
    try:
        pull_onoff()
    except Exception as e:
        failed.append(f"onoff_pbp: {e}")
        print(f"  FAIL onoff_pbp: {e}")

    # Zip everything into one file to upload
    zip_path = Path(f"nba_cur_{SEASON}.zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(OUT.rglob("*")):
            if f.is_file() and f.suffix in (".csv", ".json"):      # includes onoff_cache (raw play-by-play) so lineup usage can be rebuilt
                z.write(f, str(f.relative_to(OUT)))
        engine = Path("nba_slate.py")          # bundle the projection engine if it's in this folder
        if engine.exists():
            z.write(engine, engine.name)

    print(f"\nDone: {len(ok)} tables saved, {len(failed)} failed.")
    if failed:
        print("Failed (send these lines to Claude):")
        for f in failed:
            print("  " + f)
    print(f"Upload this file to Claude: {zip_path.resolve()}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("\nSomething went wrong. Copy everything below and send it to Claude:\n")
        traceback.print_exc()
        pause_and_exit(1)
    pause_and_exit(0)
