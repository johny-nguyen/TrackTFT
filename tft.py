import sqlite3
import time
from collections import deque
from datetime import datetime, timezone

import requests
import os 


API_KEY = os.environ["RIOT_API_KEY"]

PLAYERS = [               # (GameName, TagLine)
    ("joe", "ngn"),
    ("blor", "beast"),
    ("L3nny", "NA1"),
    ("zin","sad18"),
    ("sga","num2")
]

PLATFORM = "na1"
REGIONAL = "americas"
CURRENT_SET = 19                                          # change me
SET_START = datetime(2026, 12, 2, tzinfo=timezone.utc)     # change me: set launch date
RANKED_QUEUE_ID = 1100

HEADERS = {"X-Riot-Token": API_KEY}


# ---------- rate limiter (dev key: 20/sec, 100/2min) ----------
class RateLimiter:
    def __init__(self, limits=((20, 1.0), (95, 120.0))):  # 95 leaves a small safety margin
        self.limits = limits
        self.history = {window: deque() for _, window in limits}

    def wait(self):
        while True:
            now = time.monotonic()
            sleep_for = 0
            for max_calls, window in self.limits:
                q = self.history[window]
                while q and now - q[0] >= window:
                    q.popleft()
                if len(q) >= max_calls:
                    sleep_for = max(sleep_for, window - (now - q[0]))
            if sleep_for <= 0:
                break
            time.sleep(sleep_for)
        now = time.monotonic()
        for _, window in self.limits:
            self.history[window].append(now)

limiter = RateLimiter()


def get(url, params=None):
    while True:
        limiter.wait()
        r = requests.get(url, headers=HEADERS, params=params)
        if r.status_code == 429:
            time.sleep(int(r.headers.get("Retry-After", 5)))
            continue
        if not r.ok:
            print(r.status_code, r.url, r.text)
        r.raise_for_status()
        return r.json()


# ---------- database ----------
# creates a database to store user data
db = sqlite3.connect("tft_cache.db")
db.executescript("""
CREATE TABLE IF NOT EXISTS players (
    puuid TEXT PRIMARY KEY, name TEXT, tag TEXT, last_fetched INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS matches (
    match_id TEXT PRIMARY KEY, set_number INTEGER, queue_id INTEGER, game_datetime INTEGER
);
CREATE TABLE IF NOT EXISTS placements (
    match_id TEXT, puuid TEXT, placement INTEGER, PRIMARY KEY (match_id, puuid)
);
""")


# ---------- API helpers ----------
def get_puuid(name, tag):
    row = db.execute("SELECT puuid FROM players WHERE name=? AND tag=?", (name, tag)).fetchone()
    if row:
        return row[0]
    url = f"https://{REGIONAL}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/{name}/{tag}"
    puuid = get(url)["puuid"]
    db.execute("INSERT OR IGNORE INTO players (puuid, name, tag) VALUES (?,?,?)", (puuid, name, tag))
    db.commit()
    return puuid


def get_rank(puuid):
    url = f"https://{PLATFORM}.api.riotgames.com/tft/league/v1/by-puuid/{puuid}"
    for e in get(url):
        if e["queueType"] == "RANKED_TFT":
            return {"rank": f'{e["tier"].title()} {e["rank"]}', "lp": e["leaguePoints"],
                    "games": e["wins"] + e["losses"]}
    return None

def new_match_ids(puuid):
    """Only IDs since the last fetch (or since set start on the first run)."""
    last = db.execute("SELECT last_fetched FROM players WHERE puuid=?", (puuid,)).fetchone()[0]
    start_time = max(last, int(SET_START.timestamp()))
    url = f"https://{REGIONAL}.api.riotgames.com/tft/match/v1/matches/by-puuid/{puuid}/ids"
    ids, start = [], 0
    while True:
        batch = get(url, {"start": start, "count": 100, "startTime": start_time})
        ids.extend(batch)
        if len(batch) < 100:
            break
        start += 100
    return ids


def store_match(match_id):
    url = f"https://{REGIONAL}.api.riotgames.com/tft/match/v1/matches/{match_id}"
    info = get(url)["info"]
    db.execute("INSERT OR IGNORE INTO matches VALUES (?,?,?,?)",
               (match_id, info.get("tft_set_number"), info.get("queue_id"), info.get("game_datetime")))
    # store ALL 8 players so friends who queue together cost one request
    db.executemany("INSERT OR IGNORE INTO placements VALUES (?,?,?)",
                   [(match_id, p["puuid"], p["placement"]) for p in info["participants"]])


# ---------- main update ----------
def update(players):
    puuids = {(n, t): get_puuid(n, t) for n, t in players}

    # collect IDs for everyone, dedupe, drop ones already stored
    wanted = set()
    for puuid in puuids.values():
        wanted.update(new_match_ids(puuid))
    known = {r[0] for r in db.execute("SELECT match_id FROM matches")}
    todo = sorted(wanted - known)
    print(f"{len(todo)} new matches to fetch")

    for i, match_id in enumerate(todo, 1):
        store_match(match_id)
        if i % 25 == 0:
            db.commit()
            print(f"  {i}/{len(todo)}")
    db.commit()

    # 1-hour margin in case recent games aren't indexed yet; duplicates are ignored anyway
    now = int(time.time()) - 3600
    db.executemany("UPDATE players SET last_fetched=? WHERE puuid=?", [(now, p) for p in puuids.values()])
    db.commit()
    return puuids


def report(puuids):
    for (name, tag), puuid in puuids.items():
        rank = get_rank(puuid)
        avg, n = db.execute("""
            SELECT AVG(p.placement), COUNT(*) FROM placements p
            JOIN matches m ON m.match_id = p.match_id
            WHERE p.puuid=? AND m.queue_id=? AND m.set_number=?
        """, (puuid, RANKED_QUEUE_ID, CURRENT_SET)).fetchone()

        print(f"\n{name}#{tag}")
        print(f'  Rank: {rank["rank"]} ({rank["lp"]} LP)' if rank else "  Unranked")
        if rank:
            print(f'  Ranked games played: {rank["games"]}')
        print(f"  Average placement: {avg:.2f} (over {n} games)" if n else "  No ranked games found this set")