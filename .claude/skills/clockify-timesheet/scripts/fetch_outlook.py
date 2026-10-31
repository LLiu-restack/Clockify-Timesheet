"""Read accepted+Busy, non-all-day Outlook calendar items for a date range via COM.
Usage: python fetch_outlook.py YYYY-MM-DD YYYY-MM-DD out.json
"""
import json, sys
from datetime import datetime, timedelta
import win32com.client

BUSY = 2            # olBusy
ACCEPTED = {1, 3}   # olResponseOrganized, olResponseAccepted

def main(start, end, out):
    d0 = datetime.strptime(start, "%Y-%m-%d")
    d1 = datetime.strptime(end, "%Y-%m-%d") + timedelta(days=1)
    app = win32com.client.Dispatch("Outlook.Application")
    cal = app.GetNamespace("MAPI").GetDefaultFolder(9)
    items = cal.Items
    items.IncludeRecurrences = True
    items.Sort("[Start]")
    r = items.Restrict(f"[Start] >= '{d0:%m/%d/%Y %H:%M}' AND [Start] < '{d1:%m/%d/%Y %H:%M}'")
    rows, skipped = [], []
    for it in r:
        if it.Start.replace(tzinfo=None) >= d1:
            break
        rec = dict(subject=it.Subject, start=it.Start.strftime("%Y-%m-%d %H:%M"),
                   end=it.End.strftime("%Y-%m-%d %H:%M"), minutes=int(it.Duration),
                   busy=int(it.BusyStatus), response=int(it.ResponseStatus),
                   all_day=bool(it.AllDayEvent), meeting_status=int(it.MeetingStatus))
        keep = rec["busy"] == BUSY and rec["response"] in ACCEPTED and not rec["all_day"] and rec["minutes"] > 0
        (rows if keep else skipped).append(rec)
    json.dump(dict(range=[start, end], kept=rows, skipped=skipped), open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"kept {len(rows)}, skipped {len(skipped)} -> {out}")

if __name__ == "__main__":
    main(*sys.argv[1:4])
