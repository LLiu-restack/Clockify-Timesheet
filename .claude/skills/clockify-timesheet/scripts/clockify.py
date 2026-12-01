"""Clockify REST client for the timesheet skill. Key is read from .env (CLOCKIFY_API_KEY) and never printed.

Commands:
  probe                       workspaces, clients, projects, tasks  -> prints names, writes clockify-catalog.json
  existing START END out.json time entries already in Clockify for the range (for EXISTING flags)
  post drafts/<period>.csv [--dry-run]   create entries from an approved draft; logs IDs to runs/<period>.json
  undo runs/<period>.json [--yes]  delete the entries listed in a run log (asks for confirmation unless --yes)
"""
import csv, json, os, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))
TZ = ZoneInfo("America/Los_Angeles")
BASE = "https://api.clockify.me/api/v1"


def load_key():
    p = os.path.join(ROOT, ".env")
    for line in open(p, encoding="utf-8"):
        if line.startswith("CLOCKIFY_API_KEY="):
            k = line.split("=", 1)[1].strip().strip('"').strip("'")
            if k:
                return k
    sys.exit("CLOCKIFY_API_KEY is empty in .env")


class Clockify:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers["X-Api-Key"] = load_key()
        self.s.headers["Content-Type"] = "application/json"
        me = self.get("/user")
        self.user_id = me["id"]
        self.ws = me["activeWorkspace"]
        self.user_tz = me.get("settings", {}).get("timeZone")

    def get(self, path, **params):
        out, page = [], 1
        while True:
            r = self.s.get(BASE + path, params={**params, "page": page, "page-size": 200} if "page" not in params else params)
            r.raise_for_status()
            data = r.json()
            if not isinstance(data, list):
                return data
            out += data
            if len(data) < 200:
                return out
            page += 1

    def post(self, path, body):
        r = self.s.post(BASE + path, data=json.dumps(body))
        if r.status_code >= 400:
            raise RuntimeError(f"{r.status_code} {r.text[:300]}")
        return r.json()

    def delete(self, path):
        r = self.s.delete(BASE + path)
        if r.status_code >= 400:
            raise RuntimeError(f"{r.status_code} {r.text[:300]}")


def probe():
    c = Clockify()
    wss = c.get("/workspaces")
    print("workspaces:", [(w["name"], "ACTIVE" if w["id"] == c.ws else "") for w in wss])
    print("user timezone:", c.user_tz)
    clients = {x["id"]: x["name"] for x in c.get(f"/workspaces/{c.ws}/clients", archived="false")}
    projects = c.get(f"/workspaces/{c.ws}/projects", archived="false")
    catalog = []
    for p in sorted(projects, key=lambda p: (clients.get(p.get("clientId"), ""), p["name"])):
        tasks = c.get(f"/workspaces/{c.ws}/projects/{p['id']}/tasks")
        catalog.append(dict(id=p["id"], name=p["name"], client=clients.get(p.get("clientId"), ""),
                            billable=p.get("billable"), tasks=[dict(id=t["id"], name=t["name"], status=t.get("status")) for t in tasks]))
        print(f"[{catalog[-1]['client']}] {p['name']}  billable={p.get('billable')}  tasks={[t['name'] for t in tasks]}")
    tags = [dict(id=t["id"], name=t["name"]) for t in c.get(f"/workspaces/{c.ws}/tags", archived="false")]
    print("tags:", [t["name"] for t in tags])
    json.dump(dict(workspace=c.ws, user=c.user_id, timezone=c.user_tz, projects=catalog, tags=tags),
              open(os.path.join(ROOT, "clockify-catalog.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"{len(catalog)} projects -> clockify-catalog.json")


def existing(start, end, out):
    c = Clockify()
    t0 = datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=TZ)
    t1 = datetime.strptime(end, "%Y-%m-%d").replace(tzinfo=TZ) + timedelta(days=1)
    rows = c.get(f"/workspaces/{c.ws}/user/{c.user_id}/time-entries",
                 start=t0.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 end=t1.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ"))
    res = []
    for e in rows:
        s = datetime.fromisoformat(e["timeInterval"]["start"].replace("Z", "+00:00")).astimezone(TZ)
        res.append(dict(id=e["id"], date=s.date().isoformat(), start=s.strftime("%H:%M"),
                        duration=e["timeInterval"].get("duration"), description=e.get("description"),
                        projectId=e.get("projectId"), taskId=e.get("taskId")))
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    days = sorted({r["date"] for r in res})
    print(f"{len(res)} existing entries on {len(days)} days: {days}")


def post(draft, dry_run=False):
    c = Clockify()
    cat = json.load(open(os.path.join(ROOT, "clockify-catalog.json"), encoding="utf-8"))
    proj = {p["name"]: p for p in cat["projects"]}
    tags = {t["name"]: t["id"] for t in cat.get("tags", [])}
    rows = list(csv.DictReader(open(draft, encoding="utf-8-sig")))
    period = os.path.splitext(os.path.basename(draft))[0]
    log_p = os.path.join(ROOT, "runs", period + ".json")
    os.makedirs(os.path.dirname(log_p), exist_ok=True)
    done = json.load(open(log_p, encoding="utf-8")) if os.path.exists(log_p) else []
    done_keys = {d["row_key"] for d in done}
    problems = []
    for i, r in enumerate(rows):
        if not r["project"].strip():
            problems.append(f"row {i+2}: blank project ({r['date']} {r['description']})")
        elif r["project"] not in proj:
            problems.append(f"row {i+2}: unknown project '{r['project']}'")
        elif r["task"].strip() and r["task"] not in {t["name"] for t in proj[r["project"]]["tasks"]}:
            problems.append(f"row {i+2}: unknown task '{r['task']}' in '{r['project']}'")
        if not r.get("tag", "").strip():
            problems.append(f"row {i+2}: blank tag (tags are mandatory)")
        elif r["tag"].strip() not in tags:
            problems.append(f"row {i+2}: unknown tag '{r['tag']}'")
        try:
            float(r["duration_min"])
        except ValueError:
            problems.append(f"row {i+2}: bad duration '{r['duration_min']}'")
    if problems:
        print("REFUSED, fix the draft first:\n  " + "\n  ".join(problems))
        sys.exit(1)
    created = 0
    for i, r in enumerate(rows):
        p = proj[r["project"]]
        task = next((t for t in p["tasks"] if t["name"] == r["task"].strip()), None)
        row_key = f"{r['date']}|{r['project']}|{r['task']}|{r['description']}|{r['duration_min']}|{r['start']}"
        if row_key in done_keys:
            continue
        start = datetime.strptime(f"{r['date']} {r['start'] or '09:00'}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        end = start + timedelta(minutes=float(r["duration_min"]))
        billable = p["billable"]  # always the project default; the draft column is informational only
        body = dict(start=start.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    end=end.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    description=r["description"], projectId=p["id"], billable=billable,
                    tagIds=[tags[r["tag"].strip()]])
        if task:
            body["taskId"] = task["id"]
        label = f"{r['date']} {r['start']} {float(r['duration_min'])/60:.2f}h [{r['project']}/{r['task']}] #{r['tag']} {r['description']} billable={billable}"
        if dry_run:
            print("DRY ", label)
            continue
        try:
            res = c.post(f"/workspaces/{c.ws}/time-entries", body)
        except Exception as ex:
            print(f"FAILED at row {i+2}: {label}\n  {ex}\n{created} created this run; rerun to resume.")
            json.dump(done, open(log_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            sys.exit(1)
        done.append(dict(id=res["id"], row_key=row_key, label=label, created=datetime.now().isoformat(timespec="seconds")))
        created += 1
        print("OK  ", label)
        time.sleep(0.1)
    if not dry_run:
        json.dump(done, open(log_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"{created} entries created, {len(done)} total in {log_p}")


def undo(log_p, yes=False):
    c = Clockify()
    done = json.load(open(log_p, encoding="utf-8"))
    print(f"About to DELETE {len(done)} entries from {log_p}:")
    for d in done:
        print("  ", d["label"])
    if not yes and input("type DELETE to confirm: ").strip() != "DELETE":
        sys.exit("aborted")
    remaining = []
    for d in done:
        try:
            c.delete(f"/workspaces/{c.ws}/time-entries/{d['id']}")
            print("deleted", d["label"])
        except Exception as ex:
            print("FAILED", d["label"], ex)
            remaining.append(d)
    json.dump(remaining, open(log_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "probe":
        probe()
    elif cmd == "existing":
        existing(*args)
    elif cmd == "post":
        post(args[0], dry_run="--dry-run" in args)
    elif cmd == "undo":
        undo(args[0], yes="--yes" in args)
    else:
        sys.exit(__doc__)
