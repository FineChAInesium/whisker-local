"""A short PDF about one cat, to show or send to a vet. Every number comes from the database."""

import asyncio
import io
import json
import re
import statistics
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Callable
from xml.sax.saxutils import escape

import analysis
import vomit

KG = 0.45359237
ROWS = [("Visits a day", "per_day"), ("Weight", "weight"), ("Typical visit", "length"),
        ("Longest visit", "longest"), ("Overnight visits a week", "night"), ("Longest time between visits", "gap")]


def weight(w) -> str:
    return f"{w:.2f} lb ({w * KG:.2f} kg)"


def plain(text: str) -> str:
    """Discord text without its markup and icons."""
    text = re.sub(r"[*_`]", "", text).replace("→", "to")
    return " ".join("".join(ch for ch in text if ch < "\u2190" or "\u2e80" <= ch < "\ufe00").split())


def facts(cur, name: str, now: datetime, tz, night, cfg, unmatched: int = 0) -> dict:
    """Everything the report shows. Whole days only: today isn't over, so it's just in the day list."""
    today = now.astimezone(tz).date()
    since = (now - timedelta(days=400)).astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)
    cur.execute("SELECT v.ts, v.weight_lb, v.duration_s FROM visits v JOIN pets p ON p.pet_id=v.pet_id "
                "WHERE p.name=%s AND v.ts >= %s ORDER BY v.ts", (name, since))
    recs = [(ts.replace(tzinfo=timezone.utc), float(w) if w else None, d if d and d > 0 else None)
            for ts, w, d in cur.fetchall()]
    cur.execute("SELECT ts FROM visits WHERE ts >= %s", (since,))
    active = {analysis.local_day(ts, tz) for (ts,) in cur.fetchall()}  # the other days have no data at all
    day_of = [analysis.local_day(r[0], tz) for r in recs]

    def between(start: date, end: date):  # start <= day < end
        return [r for r, d in zip(recs, day_of) if start <= d < end]

    def period(back_from: int, back_to: int) -> dict:
        start, end = today - timedelta(days=back_from), today - timedelta(days=back_to)
        r = between(start, end)
        days = [d for d in (start + timedelta(days=i) for i in range(back_from - back_to)) if d in active]
        if not r or len(days) < (back_from - back_to) / 2:
            return {}
        ws, ds = [w for _, w, _ in r if w], [d for _, _, d in r if d]
        gaps = []
        for a, b in zip(r, r[1:]):
            d, last = analysis.local_day(a[0], tz), analysis.local_day(b[0], tz)
            if all(d + timedelta(days=i) in active for i in range((last - d).days + 1)):
                gaps.append((b[0] - a[0]).total_seconds() / 3600)
        nights = sum(night[0] <= ts.astimezone(tz).hour < night[1] for ts, _, _ in r)
        return {"per_day": f"{len(r) / len(days):.1f}", "weight": weight(statistics.median(ws)) if ws else None,
                "length": analysis.fmt_s(statistics.median(ds)) if ds else None,
                "longest": analysis.fmt_s(max(ds)) if ds else None,
                "night": f"{nights / len(days) * 7:.1f}", "gap": f"{max(gaps):.0f} h" if gaps else None}

    def week_weight(back: int):
        end = today - timedelta(days=back)
        ws = [w for _, w, _ in between(end - timedelta(days=7), end) if w]
        return statistics.median(ws) if len(ws) >= 3 else None

    current = week_weight(0)
    changes = []
    for label, back in (("1 month ago", 30), ("3 months ago", 91), ("6 months ago", 182), ("1 year ago", 365)):
        then = week_weight(back)
        if current and then:
            changes.append((label, weight(then), f"{current - then:+.2f} lb ({(current - then) / then * 100:+.1f}%)"))

    notes = [n[0].upper() + n[1:] for n in analysis.week_notes(recs, today, tz, night, active)]
    pairs = [(ts, w) for ts, w, _ in recs]
    low = analysis.check_low_days(name, pairs, today - timedelta(days=1), tz, cfg, active)
    if low:
        notes.insert(0, low.text.split(" Check for")[0])
    hours = (now - recs[-1][0]).total_seconds() / 3600 if recs else None
    if hours and hours >= cfg.no_visit_hours:
        notes.insert(0, f"No visit recorded for {hours:.0f} hours")

    sick = vomit.facts(cur, name, today, tz)
    notes += sick.get("notes", [])

    days = []
    for back in range(14):
        d = today - timedelta(days=back)
        r = between(d, d + timedelta(days=1))
        ws = [w for _, w, _ in r if w]
        times = ", ".join(f"{ts.astimezone(tz):%H:%M} ({analysis.fmt_s(s) if s else 'length unknown'})" for ts, _, s in r)
        days.append((f"{d:%a %b %d}" + (" (so far)" if not back else ""),
                     str(len(r)) if d in active or not back else "no data", times, f"{statistics.median(ws):.2f} lb" if ws else ""))

    cur.execute("SELECT sent_at, text FROM alerts_sent WHERE alert_key LIKE %s AND sent_at >= %s ORDER BY sent_at DESC",
                (f"%:{name}:%", (now - timedelta(days=30)).astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)))
    alerts = [(f"{ts.replace(tzinfo=timezone.utc).astimezone(tz):%b %d}", plain(text)) for ts, text in cur.fetchall()]
    return {"name": name, "now": now.astimezone(tz), "first": day_of[0] if recs else None,
            "last": (f"{recs[-1][0].astimezone(tz):%a %b %d at %H:%M}, {hours:.0f} hour{"" if round(hours) == 1 else "s"} before this report" if recs else None),
            "notes": [plain(n) for n in notes], "week": period(7, 0), "month": period(37, 7), "quarter": period(97, 7),
            "weight": weight(current) if current else None, "changes": changes, "days": days, "alerts": alerts[:12],
            "weights": [(today - timedelta(days=7 * i), week_weight(7 * i)) for i in range(52, -1, -1)],
            "daily": [(d, day_of.count(d) if d in active else None)
                      for d in (today - timedelta(days=i) for i in range(30, 0, -1))],
            "unmatched": unmatched, "night": night, "vomit": sick}


def for_summary(f: dict) -> str:
    """What a summary writer may see: numbers only. No name, no dates, none of the owner's notes."""
    rows = ["measure | last 7 days | 30 days before that | 90 days before that"]
    rows += [" | ".join([label] + [f[p].get(key) or "not enough data" for p in ("week", "month", "quarter")]) for label, key in ROWS]
    rows += ["", "weight, change since: " + ("; ".join(f"{a}: {c}" for a, _, c in f["changes"]) or "not enough data")]
    rows += ["visits a day, last 30 days, oldest first (? = no data): " + " ".join("?" if n is None else str(n) for _, n in f["daily"])]
    rows += ["weight by week in lb, oldest first (? = no data): " + " ".join("?" if w is None else f"{w:.2f}" for _, w in f["weights"])]
    return "\n".join(rows).replace(f["name"], "the cat")


@dataclass
class Report:
    """What the bot's /vet command needs. A summary is optional: another program may pick up
    ID.json from `folder` and answer with ID.txt. Only for the Discord user IDs in `summary_for`."""
    cats: Callable
    facts: Callable
    folder: Path
    summary_for: set = field(default_factory=set)
    wait_s: float = 150
    tz: tzinfo = timezone.utc
    photos: Path = Path("/data/vomit")

    def wants(self, user_id) -> bool:
        """Only when the other program is there: it touches `ready` at least every 3 minutes."""
        try:
            return str(user_id) in self.summary_for and time.time() - (self.folder / "ready").stat().st_mtime < 180
        except OSError:
            return False

    async def summary(self, f: dict) -> str:
        key = uuid.uuid4().hex
        ask, answer = self.folder / f"{key}.json", self.folder / f"{key}.txt"
        self.folder.mkdir(parents=True, exist_ok=True)
        try:
            part = self.folder / f"{key}.part"
            part.write_text(json.dumps({"id": key, "created": int(time.time()), "numbers": for_summary(f)}), encoding="utf-8")
            part.rename(ask)
            end = time.monotonic() + self.wait_s
            while time.monotonic() < end:
                if answer.exists():
                    return plain(answer.read_text(encoding="utf-8"))[:900]
                await asyncio.sleep(1)
            return ""
        finally:
            ask.unlink(missing_ok=True)
            answer.unlink(missing_ok=True)


def filename(f: dict) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", f["name"].lower()).strip("-") or "cat"
    return f"{slug}-litter-box-report-{f['now']:%Y-%m-%d}.pdf"


def pdf(f: dict, owner_notes: str = "", summary: str = "", answers=(), photos: Path | None = None) -> bytes:
    from reportlab.graphics.shapes import Circle, Drawing, Line, PolyLine, Rect, String
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ink, soft, grid, blue = (colors.HexColor(c) for c in ("#1f2328", "#59636e", "#d8dee4", "#2a6fbb"))
    body = ParagraphStyle("body", fontName="Helvetica", fontSize=9.5, leading=13, textColor=ink)
    small = ParagraphStyle("small", parent=body, fontSize=8, leading=10.5, textColor=soft)
    cell = ParagraphStyle("cell", parent=body, fontSize=8.5, leading=11)
    head = ParagraphStyle("head", parent=body, fontName="Helvetica-Bold", fontSize=11.5, leading=15, spaceBefore=10, spaceAfter=4)
    title = ParagraphStyle("title", parent=head, fontSize=18, leading=22, spaceBefore=0, spaceAfter=2)

    def para(text, style=body, prefix=""):
        """prefix is trusted markup; text is escaped. Text the standard fonts can't write gets another font."""
        text = escape(text).replace("\n", "<br/>")
        try:
            text.encode("cp1252")
        except UnicodeEncodeError:
            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
            text = f'<font name="STSong-Light">{text}</font>'
        return Paragraph(prefix + text, style)

    def table(rows, widths, header=True):
        t = Table([[c if isinstance(c, Paragraph) else para(str(c), cell) for c in r] for r in rows], colWidths=widths, repeatRows=int(header))
        t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, grid), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5), ("LEFTPADDING", (0, 0), (-1, -1), 2)]
                              + ([("LINEBELOW", (0, 0), (-1, 0), 0.9, soft)] if header else [])))
        return t

    bold = lambda *xs: [para(x, ParagraphStyle("b", parent=cell, fontName="Helvetica-Bold")) for x in xs]  # noqa: E731
    W, H, L, B, T = 520, 120, 34, 18, 10

    def frame(lo, hi, ticks, fmt):
        d = Drawing(W, H)
        y = lambda v: B + (v - lo) / (hi - lo) * (H - B - T)  # noqa: E731
        for v in ticks:
            d.add(Line(L, y(v), W, y(v), strokeColor=grid, strokeWidth=0.5))
            d.add(String(L - 5, y(v) - 2.5, fmt.format(v), fontSize=7, fillColor=soft, textAnchor="end", fontName="Helvetica"))
        return d, y

    def text(d, x, y, s, anchor="middle", color=soft):
        d.add(String(x, y, s, fontSize=7, fillColor=color, textAnchor=anchor, fontName="Helvetica"))

    def weight_chart():
        pts = [(d, w) for d, w in f["weights"] if w]
        if len(pts) < 3:
            return None
        lo, hi = min(w for _, w in pts), max(w for _, w in pts)
        step = next(s for s in (0.25, 0.5, 1, 2, 5, 10) if (hi - lo) / s <= 4)
        lo, hi = int(lo / step) * step, (int(hi / step) + 1) * step
        d, y = frame(lo, hi, [lo + step * i for i in range(round((hi - lo) / step) + 1)], "{:.2f}" if step < 0.5 else "{:.1f}")
        first, span = pts[0][0], max((pts[-1][0] - pts[0][0]).days, 1)
        x = lambda day: L + 8 + (day - first).days / span * (W - L - 50)  # noqa: E731
        run = []
        for i, (day, w) in enumerate(pts):  # a break in the line where weeks are missing
            if run and (day - pts[i - 1][0]).days > 14:
                d.add(PolyLine(run, strokeColor=blue, strokeWidth=1.6))
                run = []
            run += [x(day), y(w)]
        if len(run) > 2:
            d.add(PolyLine(run, strokeColor=blue, strokeWidth=1.6))
        d.add(Circle(x(pts[-1][0]), y(pts[-1][1]), 3, fillColor=blue, strokeColor=colors.white, strokeWidth=1))
        text(d, x(pts[-1][0]) + 6, y(pts[-1][1]) - 2.5, f"{pts[-1][1]:.2f} lb", "start", ink)
        month = date(first.year, first.month, 1)
        shown = 0
        while month <= pts[-1][0]:
            if month >= first and (span < 200 or shown % 2 == 0):
                text(d, x(month), 5, f"{month:%b %Y}" if month.month == 1 or not shown else f"{month:%b}")
            shown += month >= first
            month = date(month.year + month.month // 12, month.month % 12 + 1, 1)
        return d

    def visit_chart():
        top = max([n for _, n in f["daily"] if n] or [1])
        step = 1 if top <= 5 else 2 if top <= 10 else 5
        hi = (top + step - 1) // step * step
        d, y = frame(0, hi, range(0, hi + 1, step), "{}")
        w = (W - L) / len(f["daily"])
        for i, (day, n) in enumerate(f["daily"]):
            x = L + i * w
            if n:
                d.add(Rect(x + 2, B, w - 4, y(n) - B, fillColor=blue, strokeColor=None))
            else:
                text(d, x + w / 2, B + 3, "?" if n is None else "0")
            if i % 5 == 0 or i == len(f["daily"]) - 1:
                text(d, x + w / 2, 5, f"{day:%b %d}")
        return d

    def pictures(found, across=3):
        rows = []
        for i in range(0, len(found), across):
            row = found[i:i + across]
            pics = []
            for path, _ in row:
                pic = Image(str(path))
                pic._restrictSize(165, 165)
                pics.append(pic)
            gap = [""] * (min(across, len(found)) - len(row))
            rows += [pics + gap, [para(when, small) for _, when in row] + gap]
        return Table(rows, colWidths=[173] * min(across, len(found)), hAlign="LEFT")

    out = [para(f"{f['name']}: litter box report", title),
           para(f"Made {f['now']:%B %d, %Y at %H:%M}. Recorded automatically by a Litter-Robot 4"
                + (f", {f['first']:%b %d, %Y} onwards." if f["first"] else "."), small)]
    if given := [[label, plain(value)] for label, value in answers if value.strip()]:
        out += [para("What the owner says", head), table(given, [110, 410], header=False),
                para("The owner's impression, not measured.", small)]
    if owner_notes.strip():
        out += [para("Owner's notes", head), para(owner_notes.strip())]
    if summary:
        out += [para("Summary", head), para(summary), para("Written by AI from the numbers in this report. It can be wrong; the numbers below come straight from the records.", small)]
    out.append(para("What stands out", head))
    out += [para(n, body, "&bull; ") for n in f["notes"]] or [para("Nothing in the past week is clearly outside this cat's usual range.")]
    out.append(Spacer(1, 3))
    out.append(para(f"Last recorded visit: {f['last'] or 'none'}."))
    out.append(para("Compared with usual", head))
    out.append(table([bold("", "Last 7 days", "30 days before that", "90 days before that")]
                     + [[label] + [f[p].get(key) or "not enough data" for p in ("week", "month", "quarter")] for label, key in ROWS],
                     [150, 123, 123, 124]))
    if f["weight"]:
        rows = [bold("Weight, middle value of a week", "", "Change since"), ["Now", f["weight"], ""]] + [list(c) for c in f["changes"]]
        out.append(KeepTogether([para("Weight", head), table(rows, [200, 160, 160])]))
    if chart := weight_chart():
        out.append(KeepTogether([Spacer(1, 8), para("Weight by week, lb (the scale doesn't start at 0)", small), Spacer(1, 3), chart]))
    out.append(KeepTogether([para("Visits a day, last 30 days", head), visit_chart(), para("? = nothing recorded for any cat that day, so data is probably missing.", small)]))
    if v := f["vomit"]:
        out.append(KeepTogether([
            para("Vomiting and hairballs", head),
            table([bold("Times logged", "Last 7 days", "Last 30 days", "30 days before that")] + v["counts"], [190, 110, 110, 110]),
            para(f"Written down by the owner when seen or found, since {v['since']}, so some may be missing"
                 + (" and the 30 days aren't complete yet" if v["short"] else "") + ". Today is included."
                 + (f" {v['unknown']} more in the last 90 days, where it isn't known which cat it was, {'is' if v['unknown'] == 1 else 'are'} "
                    "listed below but not counted." if v["unknown"] else ""), small)]))
        if v["list"]:
            out += [Spacer(1, 6), table([bold("When", "What", "Blood", "Note")] + [list(r) for r in v["list"]], [95, 140, 55, 230])]
            if v["more"]:
                out.append(para(f"And {v['more']} older in the last 90 days.", small))
        found = [(photos / f"{i}.jpg", when) for i, when in v["photo_ids"] if (photos / f"{i}.jpg").exists()][:3] if photos else []
        if found:
            out.append(KeepTogether([Spacer(1, 6), pictures(found)]))
    out += [para("Last 14 days", head), table([bold("Day", "Visits", "Time (length)", "Weight")] + [list(d) for d in f["days"]], [95, 48, 317, 60])]
    if f["alerts"]:
        out += [para("Alerts in the last 30 days", head), table([list(a) for a in f["alerts"]], [50, 470], header=False)]
    limits = ["The robot can't tell urine from stool, or how much there was. "
              "Vomiting, appetite, thirst, food and medication come from the owner, not the robot.",
              "A visit's length runs from when the cat is detected until it steps out. It isn't the time spent urinating or defecating.",
              "Weights are taken by the robot as the cat uses it, and visits are matched to a cat mainly by weight, so a single one can be wrong.",
              f"Overnight means {f['night'][0]:02d}:00 to {f['night'][1]:02d}:00. Today isn't included, except in the list of days."]
    if f["unmatched"]:
        limits.insert(2, f"{f['unmatched']} weight reading{'s' if f['unmatched'] > 1 else ''} in the last 30 days couldn't be matched to a cat, "
                         f"so some visits may be missing.")
    out.append(KeepTogether([para("About this data", head)] + [para(x, small, "&bull; ") for x in limits]))

    def footer(canvas, doc):
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(soft)
        canvas.drawString(46, 26, "Home monitoring data, not a diagnosis. Made with whisker-local.")
        canvas.drawRightString(letter[0] - 46, 26, f"Page {doc.page}")

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=letter, leftMargin=46, rightMargin=46, topMargin=40, bottomMargin=44,
                      title="Litter box report", author="whisker-local").build(out, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
