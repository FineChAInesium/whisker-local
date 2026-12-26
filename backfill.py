"""Reload the robot's older history and match it to cats again. Not normally needed: the first
start does this by itself. Stop the collector first, then run it inside the image:
  docker compose stop whisker && docker compose run --rm whisker python backfill.py
"""

import asyncio
import logging

from pylitterbot.robot.litterrobot4 import LitterRobot4

import collector as c


async def main():
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(message)s")
    account = await c.connect()
    await account.load_robots(robot_types=[LitterRobot4])
    conn = c.db()
    cur = conn.cursor()
    for robot in account.robots:
        await c.fetch_old_events(robot, cur)
    cur.execute("DELETE FROM visits WHERE source='inferred'")  # re-match from scratch
    c.infer_old_visits(cur)
    c.compute_durations(cur)
    c.fill_local_ts(cur)
    conn.close()
    await c.close(account)


if __name__ == "__main__":
    asyncio.run(main())
