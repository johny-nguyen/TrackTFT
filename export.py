import json
import time
import tft
import os
os.makedirs("docs", exist_ok=True)

puuids = tft.update(tft.PLAYERS)

out = {"updated": int(time.time()), "players": []}
for (name, tag), puuid in puuids.items():
    rank = tft.get_rank(puuid)
    avg, n = tft.db.execute("""
        SELECT AVG(p.placement), COUNT(*) FROM placements p
        JOIN matches m ON m.match_id = p.match_id
        WHERE p.puuid=? AND m.queue_id=? AND m.set_number=?
    """, (puuid, tft.RANKED_QUEUE_ID, tft.CURRENT_SET)).fetchone()

    out["players"].append({
        "name": f"{name}#{tag}",
        "rank": rank["rank"] if rank else None,
        "lp": rank["lp"] if rank else None,
        "games_played": rank["games"] if rank else 0,
        "avg_placement": round(avg, 2) if avg else None,
        "games_sampled": n,
    })

with open("docs/stats.json", "w") as f:
    json.dump(out, f, indent=2)
