"""Generate grafana/dashboards/whisker.json. The default works for any cats:
  python grafana/gen_dashboard.py
Optional: your own title, and a fixed colour per cat (so colours don't shift if a cat has no
data in the selected range):
  python grafana/gen_dashboard.py --title "Milo & Luna" --cats Milo,Luna
"""

import argparse
import json
from pathlib import Path

DS = {"type": "mysql", "uid": "whisker-mariadb"}
ap = argparse.ArgumentParser()
ap.add_argument("--title", default="Litter-Robot")
ap.add_argument("--cats", default="", help="comma-separated names, for fixed colours (max 2)")
args = ap.parse_args()
# Checked for colour-blind separation on the dark surface #181b1f.
SLOTS = ["#338ced", "#e76624"]
names = [n.strip() for n in args.cats.split(",") if n.strip()]
if len(names) > len(SLOTS):
    ap.error(f"--cats takes at most {len(SLOTS)} names; leave it out to use Grafana's own palette")
CATS = dict(zip(names, SLOTS))  # empty = Grafana's palette, assigned in name order
ROBOT = {"Litter level": "#00a888", "Waste drawer": "#d28e05"}
GOOD, WARN, CRIT = "#0aac23", "#fbb315", "#dc3c3d"

_id = 0


def nid():
    global _id
    _id += 1
    return _id


def color_overrides(mapping):
    return [{"matcher": {"id": "byName", "options": name},
             "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]}
            for name, c in mapping.items()]


def target(sql, fmt="time_series"):
    return [{"refId": "A", "datasource": DS, "editorMode": "code", "format": fmt,
             "rawQuery": True, "rawSql": sql.strip()}]


def timeseries(title, sql, pos, unit, colors, desc="", soft_min=None, draw="line"):
    defaults = {"unit": unit, "custom": {
        "drawStyle": draw, "lineWidth": 2, "fillOpacity": 0, "pointSize": 8,
        "showPoints": "never", "spanNulls": True, "axisSoftMin": soft_min,
        "gradientMode": "none", "lineInterpolation": "smooth",
        "axisGridShow": True}}
    if soft_min is None:
        defaults["custom"].pop("axisSoftMin")
    return {"id": nid(), "type": "timeseries", "title": title, "description": desc,
            "gridPos": pos, "datasource": DS, "targets": target(sql),
            "fieldConfig": {"defaults": defaults, "overrides": color_overrides(colors)},
            "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                        "tooltip": {"mode": "multi", "sort": "none"}}}


def stat(title, sql, pos, unit, thresholds=None, decimals=None, desc=""):
    steps = thresholds or [{"color": "text", "value": None}]
    d = {"unit": unit, "thresholds": {"mode": "absolute", "steps": steps},
         "color": {"mode": "thresholds"}}
    if decimals is not None:
        d["decimals"] = decimals
    return {"id": nid(), "type": "stat", "title": title, "description": desc, "gridPos": pos,
            "datasource": DS, "targets": target(sql, "table"),
            "fieldConfig": {"defaults": d, "overrides": []},
            "options": {"reduceOptions": {"values": True, "calcs": ["lastNotNull"], "fields": ""},
                        "colorMode": "value", "graphMode": "none", "textMode": "value_and_name",
                        "justifyMode": "auto", "orientation": "horizontal"}}


# 7-day rolling windows over calendar days (numeric RANGE frame: MariaDB has no INTERVAL frames)
ROLL = "PARTITION BY name ORDER BY TO_DAYS(local_date) RANGE BETWEEN 6 PRECEDING AND CURRENT ROW"


def rolling(expr, extra_where=""):
    """7-day rolling value per cat. Reads 7 days before the range so the first points
    of the chart aren't averaged over a partial week."""
    return f"""
SELECT time, metric, value FROM (
  SELECT TIMESTAMP(local_date) AS time, local_date, name AS metric, {expr} OVER ({ROLL}) {'/ 7' if expr.startswith('SUM') else ''} AS value
  FROM daily_pet_stats
  WHERE local_date >= DATE($__timeFrom()) - INTERVAL 7 DAY {extra_where}
) t WHERE $__timeFilter(local_date) ORDER BY time"""

panels = [
    stat("Weight, last 7 days", """
SELECT p.name, ROUND(AVG(v.weight_lb), 2) AS value
FROM visits v JOIN pets p USING (pet_id)
WHERE v.ts >= UTC_TIMESTAMP() - INTERVAL 7 DAY GROUP BY p.name ORDER BY p.name""",
         {"x": 0, "y": 0, "w": 6, "h": 5}, "masslb", decimals=2),
    stat("Hours since last visit", """
SELECT p.name, ROUND(TIMESTAMPDIFF(MINUTE, MAX(v.ts), UTC_TIMESTAMP()) / 60, 1) AS value
FROM visits v JOIN pets p USING (pet_id) GROUP BY p.name ORDER BY p.name""",
         {"x": 6, "y": 0, "w": 6, "h": 5}, "h",
         [{"color": GOOD, "value": None}, {"color": WARN, "value": 12}, {"color": CRIT, "value": 24}],
         decimals=1, desc="Amber after 12 h, red after 24 h (the urgent Discord alert also fires at 24 h)."),
    stat("Visits today", """
SELECT p.name, COUNT(v.ts) AS value
FROM pets p LEFT JOIN visits v ON v.pet_id = p.pet_id
  AND v.local_date = DATE(UTC_TIMESTAMP() + INTERVAL (
        SELECT TIMESTAMPDIFF(MINUTE, ts, local_ts) FROM visits
        WHERE local_ts IS NOT NULL ORDER BY ts DESC LIMIT 1) MINUTE)
GROUP BY p.name ORDER BY p.name""",
         {"x": 12, "y": 0, "w": 4, "h": 5}, "none",
         desc="Today in the collector's time zone (offset taken from the latest visit)."),
    stat("Litter level", """
SELECT 'Litter level' AS name, litter_level_pct AS value FROM robot_status ORDER BY ts DESC LIMIT 1""",
         {"x": 16, "y": 0, "w": 4, "h": 5}, "percent",
         [{"color": CRIT, "value": None}, {"color": WARN, "value": 30}, {"color": GOOD, "value": 50}],
         decimals=0),
    stat("Waste drawer", """
SELECT 'Waste drawer' AS name, waste_drawer_pct AS value FROM robot_status ORDER BY ts DESC LIMIT 1""",
         {"x": 20, "y": 0, "w": 4, "h": 5}, "percent",
         [{"color": GOOD, "value": None}, {"color": WARN, "value": 70}, {"color": CRIT, "value": 90}],
         decimals=0),

    timeseries("Weight (7-day average)", rolling("AVG(avg_weight_lb)"),
               {"x": 0, "y": 5, "w": 24, "h": 9}, "masslb", CATS,
               "Average of each day's weigh-ins over the last 7 days. Slow drifts show up here long "
               "before any single week looks off."),
    timeseries("Visits per day (7-day average)", rolling("SUM(visits)"),
               {"x": 0, "y": 14, "w": 12, "h": 8}, "none", CATS,
               "Weighed visits per day, averaged over 7 calendar days (days with no visits count as 0).",
               soft_min=0),
    timeseries("Visit length (7-day average)",
               rolling("AVG(avg_duration_s)", "AND avg_duration_s IS NOT NULL"),
               {"x": 12, "y": 14, "w": 12, "h": 8}, "s", CATS,
               "From 'Cat Detected' to the weight reading as the cat leaves. Visits where the cat came "
               "back before the clean cycle have no length and are left out.", soft_min=0),
    {"id": nid(), "type": "barchart", "title": "Time of day (selected range)",
     "description": "Visits by local hour. A shift toward the night can be an early sign of trouble.",
     "gridPos": {"x": 0, "y": 22, "w": 12, "h": 8}, "datasource": DS,
     "targets": target("""
SELECT LPAD(h.seq, 2, '0') AS hour, p.name, COUNT(v.ts) AS n
FROM seq_0_to_23 h CROSS JOIN pets p
LEFT JOIN visits v ON v.pet_id = p.pet_id AND HOUR(v.local_ts) = h.seq AND $__timeFilter(v.ts)
GROUP BY h.seq, p.name ORDER BY h.seq, p.name""", "table"),
     "transformations": [{"id": "groupingToMatrix", "options": {
         "columnField": "name", "rowField": "hour", "valueField": "n", "emptyValue": "zero"}},
         {"id": "sortBy", "options": {"sort": [{"field": "hour\\name"}]}}],
     "fieldConfig": {"defaults": {"unit": "none", "custom": {"lineWidth": 0, "fillOpacity": 90,
                                                             "gradientMode": "none"}},
                     "overrides": color_overrides(CATS)},
     "options": {"orientation": "vertical", "groupWidth": 0.8, "barWidth": 0.9, "barRadius": 0.1,
                 "showValue": "never", "stacking": "none", "xTickLabelSpacing": 0,
                 "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                 "tooltip": {"mode": "multi", "sort": "none"}}},
    timeseries("Robot: litter level and waste drawer", """
SELECT ts AS time, 'Litter level' AS metric, litter_level_pct AS value
FROM robot_status WHERE $__timeFilter(ts)
UNION ALL
SELECT ts, 'Waste drawer', waste_drawer_pct FROM robot_status WHERE $__timeFilter(ts)
ORDER BY time""",
               {"x": 12, "y": 22, "w": 12, "h": 8}, "percent", ROBOT,
               "Snapshots every 15 minutes since the collector started.", soft_min=0),
    {"id": nid(), "type": "table", "title": "Alerts sent",
     "gridPos": {"x": 0, "y": 30, "w": 24, "h": 8}, "datasource": DS,
     "targets": target("""
SELECT sent_at AS time, severity, text FROM alerts_sent
WHERE $__timeFilter(sent_at) ORDER BY sent_at DESC""", "table"),
     "fieldConfig": {"defaults": {"custom": {"cellOptions": {"type": "auto"}, "inspect": True}},
                     "overrides": [{"matcher": {"id": "byName", "options": "time"},
                                    "properties": [{"id": "custom.width", "value": 170}]},
                                   {"matcher": {"id": "byName", "options": "severity"},
                                    "properties": [{"id": "custom.width", "value": 90}]}]},
     "options": {"showHeader": True, "cellHeight": "sm"}},
]

dashboard = {
    "uid": "whisker-cats", "title": args.title, "tags": ["cats", "litter-robot"],
    "timezone": "utc",  # dates are stored as local dates; utc keeps them on the right day
    "time": {"from": "now-90d", "to": "now"}, "refresh": "15m", "schemaVersion": 39,
    "editable": True, "graphTooltip": 1, "panels": panels,
    "description": "Data collected by whisker-local in MariaDB.",
}

out = Path(__file__).parent / "dashboards" / "whisker.json"
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(dashboard, indent=2) + "\n", encoding="utf-8", newline="\n")
print("wrote", out, len(panels), "panels")

# The same dashboard for importing by hand (Dashboards > New > Import) into a Grafana you already
# run: it asks which data source to use.
inputs = [{"name": "DS_WHISKER", "label": "Whisker MariaDB", "type": "datasource", "pluginId": "mysql",
           "pluginName": "MySQL", "description": "A MySQL data source for the whisker database"}]
text = json.dumps({"__inputs": inputs, **dashboard}, indent=2).replace('"whisker-mariadb"', '"${DS_WHISKER}"')
(Path(__file__).parent / "whisker-import.json").write_text(text + "\n", encoding="utf-8", newline="\n")
