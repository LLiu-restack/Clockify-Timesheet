"""Build the approval draft CSV from RoundPie JSON + Outlook JSON.
Usage: python build_draft.py START END rpie.json outlook.json mapping.json keywords.json drafts/<period> [existing.json]
Writes <period>.csv and <period>-daily-check.csv.
"""
import csv, json, math, re, sys
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Los_Angeles")
DAY_START = "09:00"  # posted entries are chained sequentially from here; real clock times only matter for ordering


def round_up(minutes):
    """Round a daily total up to the next 30 min, once. Under 15 -> 15 and flag."""
    if minutes < 15:
        return 15, "TINY"
    return int(math.ceil(minutes / 30.0) * 30), ""


def match_rule(rules, title, list_name=None):
    for r in rules:
        if "match" in r and re.search(r["match"], title, re.I):
            return r
        if "list" in r and list_name and r["list"] == list_name:
            return r
    return None


def load_rpie(path, start, end):
    d = json.load(open(path, encoding="utf-8"))
    rows = []
    for r in d["timeline"]:
        t0 = datetime.fromtimestamp(int(r["startTimeStamp"]), TZ)
        t1 = datetime.fromtimestamp(int(r["stopTimeStamp"]), TZ)
        if not (start <= t0.date() <= end):
            continue
        c = r["card"]
        rows.append(dict(day=t0.date(), t0=t0, t1=t1, secs=int(r["timeSpent"]), title=c["title"],
                         list=c.get("parentTitle"), type=r.get("type")))
    return rows


def load_outlook(path, start, end):
    d = json.load(open(path, encoding="utf-8"))
    rows = []
    for r in d["kept"]:
        t0 = datetime.strptime(r["start"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        t1 = datetime.strptime(r["end"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        if start <= t0.date() <= end:
            rows.append(dict(day=t0.date(), t0=t0, t1=t1, secs=r["minutes"] * 60, title=r["subject"].strip()))
    return rows


def make_entry(day, title, parts, rule, strip, source, key, pretty=None):
    raw = sum(p["secs"] for p in parts) / 60.0
    dur, flag = round_up(raw)
    flags = [flag] if flag else []
    if not rule.get("project"):
        flags.append("UNMAPPED")
    if not rule.get("tag"):
        flags.append("NOTAG")
    return dict(date=day.isoformat(), project=rule.get("project", ""), task=rule.get("task", ""), tag=rule.get("tag", ""),
                description=pretty or rule.get("description") or (strip.sub("", title).strip() if source == "roundpie" else title),
                duration_min=dur, billable="", source=source, confidence=rule.get("confidence", ""),
                flags=flags, start=min(p["t0"] for p in parts).strftime("%H:%M"), raw_min=round(raw, 1),
                key=key, _t=[(p["t0"], p["t1"]) for p in parts])


def main(start, end, rpie_p, outlook_p, mapping_p, keywords_p, out_prefix, existing_p=None):
    import os
    cat_p = os.path.join(os.path.dirname(mapping_p) or ".", "clockify-catalog.json")
    billable = {}
    if os.path.exists(cat_p):
        billable = {p["name"]: p["billable"] for p in json.load(open(cat_p, encoding="utf-8"))["projects"]}
    start = datetime.strptime(start, "%Y-%m-%d").date()
    end = datetime.strptime(end, "%Y-%m-%d").date()
    mapping = json.load(open(mapping_p, encoding="utf-8"))
    keywords = json.load(open(keywords_p, encoding="utf-8"))
    strip = re.compile(mapping.get("description_strip", "(?!)"))
    pomos = load_rpie(rpie_p, start, end)
    meets = load_outlook(outlook_p, start, end)
    existing_days = set()
    if existing_p:
        existing_days = {e["date"] for e in json.load(open(existing_p, encoding="utf-8"))}

    entries = []
    groups = defaultdict(list)
    for p in pomos:
        groups[(p["day"], p["title"])].append(p)
    for (day, title), ps in sorted(groups.items()):
        rule = match_rule(mapping["rules"], title, ps[0]["list"]) or {}
        entries.append(make_entry(day, title, ps, rule, strip, "roundpie", f"{title} [{ps[0]['list']}]",
                                  mapping.get("descriptions", {}).get(title)))

    mgroups = defaultdict(list)
    for m in meets:
        mgroups[(m["day"], m["title"])].append(m)
    for (day, title), ms in sorted(mgroups.items()):
        rule = match_rule(keywords["rules"], title) or {}
        if rule.get("ignore"):
            continue
        entries.append(make_entry(day, title, ms, rule, strip, "outlook", title,
                                  keywords.get("subject_descriptions", {}).get(title)))

    by_day = defaultdict(list)
    for e in entries:
        by_day[e["date"]].append(e)
    for day, es in by_day.items():
        if day in existing_days:
            for e in es:
                e["flags"].append("EXISTING")
        rp = [e for e in es if e["source"] == "roundpie"]
        ol = [e for e in es if e["source"] == "outlook"]
        for m in ol:
            for p in rp:
                if any(a0 < b1 and b0 < a1 for a0, a1 in m["_t"] for b0, b1 in p["_t"]):
                    ov = sum(max(0, (min(a1, b1) - max(a0, b0)).total_seconds()) for a0, a1 in m["_t"] for b0, b1 in p["_t"]) / 60
                    m["flags"].append(f"OVERLAP {ov:.0f}min with {p['description'][:25]} ({p['project'][:20]})")
                    p["flags"].append(f"OVERLAP {ov:.0f}min with {m['description'][:25]} ({m['project'][:20]})")
                if m["project"] and m["project"] == p["project"]:
                    m["flags"].append("SAME_PROJECT_DAY")
                    p["flags"].append("SAME_PROJECT_DAY")

    for e in entries:
        e["billable"] = "" if e["project"] not in billable else ("yes" if billable[e["project"]] else "no")
    entries.sort(key=lambda e: (e["date"], e["start"]))
    # start times are synthetic: chain entries per day from DAY_START so nothing overlaps
    from datetime import timedelta
    clock = {}
    for e in entries:
        t = clock.get(e["date"], datetime.strptime(e["date"] + " " + DAY_START, "%Y-%m-%d %H:%M"))
        e["first_start"] = e["start"]
        e["start"] = t.strftime("%H:%M")
        clock[e["date"]] = t + timedelta(minutes=e["duration_min"])
    cols = ["date", "project", "task", "tag", "description", "duration_min", "billable", "source",
            "confidence", "flags", "start", "first_start", "raw_min", "key"]
    with open(out_prefix + ".csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for e in entries:
            w.writerow({**e, "flags": ";".join(sorted(set(e["flags"])))})

    with open(out_prefix + "-daily-check.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["date", "rpie_raw_min", "rpie_rounded_min", "meeting_raw_min", "meeting_rounded_min", "total_rounded_h"])
        for day in sorted(by_day):
            es = by_day[day]
            rr = sum(e["raw_min"] for e in es if e["source"] == "roundpie")
            rd = sum(e["duration_min"] for e in es if e["source"] == "roundpie")
            mr = sum(e["raw_min"] for e in es if e["source"] == "outlook")
            md = sum(e["duration_min"] for e in es if e["source"] == "outlook")
            w.writerow([day, round(rr, 1), rd, round(mr, 1), md, (rd + md) / 60])

    n_rp = sum(e["source"] == "roundpie" for e in entries)
    print(f"{len(entries)} entries ({n_rp} roundpie, {len(entries) - n_rp} outlook) -> {out_prefix}.csv")
    print("unmapped:", sum("UNMAPPED" in e["flags"] for e in entries), "| notag:", sum("NOTAG" in e["flags"] for e in entries),
          "| tiny:", sum("TINY" in e["flags"] for e in entries),
          "| overlap:", sum(any(x.startswith("OVERLAP") for x in e["flags"]) for e in entries))


if __name__ == "__main__":
    main(*sys.argv[1:9])
