"""Replay the alert rules over past days on real data (no Discord). Shows how noisy each rule is.
  docker run --rm --env-file .env whisker-local python replay.py [days]"""

import sys
from collections import Counter
from datetime import datetime, timedelta

import analysis
import collector as c

days = int(sys.argv[1]) if len(sys.argv) > 1 else 90
conn = c.db()
cur = conn.cursor()
visits = c.pet_visits(cur, days=days + 130)
habits = c.pet_habits(cur, days=days + 40)
today = datetime.now(c.TZ).date()
fired, examples = Counter(), {}
for i in range(days, 0, -1):
    day = today - timedelta(days=i)
    per_cat, counts = {}, {}
    for name in sorted(visits):
        a1, s = analysis.check_daily(name, visits[name], day, c.TZ, c.CFG)
        a2, _ = analysis.check_habits(name, habits.get(name, []), day, c.TZ, c.CFG, night=c.NIGHT)
        per_cat[name], counts[name] = a1 + a2, s["visits"]
    for name, al in per_cat.items():
        kept = analysis.drop_if_no_data({name: al}, counts)
        for a in kept:
            kind = a.key.split(":")[0]
            if a.key in examples.values():
                continue  # weekly weight alerts repeat within a week
            fired[f"{name} {kind}"] += 1
            examples.setdefault(f"{name} {kind}", a.key)
            examples[a.key] = a.key
            print(day, a.text)
print("\nAlerts per rule over", days, "days:")
for k, n in sorted(fired.items()):
    print(f"  {k}: {n}")
cur.execute("""SELECT p.name, COUNT(*), SUM(duration_s > 0), SUM(duration_s = -1),
                      ROUND(AVG(IF(duration_s > 0, duration_s, NULL)))
               FROM visits v JOIN pets p USING (pet_id) GROUP BY p.name""")
print("\nname, visits, with length, unknown length, avg seconds:")
for row in cur.fetchall():
    print(" ", row)
