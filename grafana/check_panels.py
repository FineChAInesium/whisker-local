"""Run every panel query of the dashboard through Grafana's API and report rows/errors.
  python check_panels.py http://localhost:3000 dashboards/whisker.json
Set GRAFANA_USER and GRAFANA_PASSWORD unless anonymous viewing is on."""

import base64
import json
import os
import sys
import urllib.request

base, path = sys.argv[1], sys.argv[2]
dash = json.load(open(path))
ok = True
headers = {"Content-Type": "application/json"}
if os.environ.get("GRAFANA_USER"):
    cred = f"{os.environ['GRAFANA_USER']}:{os.environ.get('GRAFANA_PASSWORD', '')}"
    headers["Authorization"] = "Basic " + base64.b64encode(cred.encode()).decode()
for p in dash["panels"]:
    t = p["targets"][0]
    body = {"from": "now-90d", "to": "now", "queries": [{**t, "datasource": p["datasource"]}]}
    req = urllib.request.Request(base + "/api/ds/query", json.dumps(body).encode(), headers)
    try:
        res = json.load(urllib.request.urlopen(req, timeout=30))["results"]["A"]
    except Exception as e:  # noqa: BLE001
        print(f"FAIL  {p['title']}: {e}")
        ok = False
        continue
    if "error" in res:
        print(f"FAIL  {p['title']}: {res['error']}")
        ok = False
        continue
    frames = res.get("frames", [])
    rows = sum(len(f["data"]["values"][0]) if f["data"].get("values") else 0 for f in frames)
    cols = [fl["name"] for f in frames for fl in f["schema"].get("fields", [])]
    notice = [n.get("text") for f in frames for n in f["schema"].get("meta", {}).get("notices", []) or []]
    status = "ok   " if rows else "EMPTY"
    print(f"{status} {p['title']}: {rows} rows, columns {cols} {notice or ''}")
print("All queries ran (EMPTY = no data yet)" if ok else "SOME FAILED")
sys.exit(not ok)
