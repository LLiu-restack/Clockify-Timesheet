---
name: clockify-timesheet
description: Turn RoundPie pomodoro logs and Outlook meetings for a date range into approved Clockify time entries. Use when the user asks to do the timesheet, fill Clockify, or log a period (twice a month, 15-day halves).
---

# Clockify timesheet

Repo root: `D:\SD Projects\Clockify-Timesheet`. Python: `C:\miniconda3\envs\data\python.exe -X utf8`.
Scripts live in `scripts/` next to this file. Nothing reaches Clockify until the user says "go".

## Inputs the user gives
- The period as a date range (they specify; usually 1st–15th or 16th–end of month).

## Files in the repo
| File | Role |
|---|---|
| `.env` | `CLOCKIFY_API_KEY=` . Never cat, grep or print it. Scripts read it in memory. |
| `clockify-catalog.json` | projects, tasks, tags, billable defaults; refreshed by `clockify.py probe` |
| `mapping.json` | HINTS for RoundPie task → project/task/tag + `descriptions` map. Agent re-judges each run, appends what it learns |
| `keywords.json` | HINTS for meeting subject → project/task/tag/description, `ignore: true` for meetings never logged, `subject_descriptions` |
| `inbox/` | fetched raw data per period (gitignored) |
| `drafts/<period>.csv` + `-daily-check.csv` | the approval spreadsheet |
| `runs/<period>.json` | IDs of entries created, for resume and undo (gitignored) |

## Procedure
1. **Refresh catalog**: `scripts/clockify.py probe` (prints projects/tasks/tags, writes catalog).
2. **RoundPie**: use the Playwright MCP plugin. Navigate to
   `https://my.rpie.me/account/log/?from=<epoch ms>&to=<epoch ms>` (Pacific midnight bounds).
   If the login page shows, ask the user to log in in that browser window (email+password, tick Remember me), then navigate again.
   In `browser_network_requests`, find `GET https://my.rpie.me/api/v3/log?...` and save its response body with
   `browser_network_request(index, part="response-body", filename="inbox\\rpie-<period>.json")`. Do not fetch request headers (session token).
   Then strip `user.token`, `user.email`, `user._id` from the saved JSON before anything else.
   Starter plan only shows the last 30 days: pull promptly after a period ends.
3. **Outlook**: `scripts/fetch_outlook.py START END inbox/outlook-<period>.json` (COM; keeps Busy + accepted/organizer, non-all-day).
4. **Existing entries**: `scripts/clockify.py existing START END inbox/existing-<period>.json`.
5. **Draft**: `scripts/build_draft.py START END inbox/rpie-<period>.json inbox/outlook-<period>.json mapping.json keywords.json drafts/<period> inbox/existing-<period>.json`.
6. **Agent judgement pass** (mapping is fluid, not static): open the draft; for every row with UNMAPPED / NOTAG / low confidence, decide project, task, tag and a clean description yourself from the catalog and the user's recent Clockify entries (`existing` for the previous 2 months shows conventions). Write decisions back into `mapping.json` / `keywords.json` and rebuild. Ask the user only for what you genuinely cannot infer.
7. **Flag review with the user**: present flagged rows as one compact table (#, date, source, row, duration, issue, recommendation) with every row numbered so the user can answer by number; the recommendation spells out description, project (and task if any) and tag, one item group at a time, and apply what the user decides. Do not use the numbered-question format here.
8. **Approval**: user edits the CSV (delete rows, change values, duplicate rows to split), then says "go".
9. **Post**: `scripts/clockify.py post drafts/<period>.csv --dry-run`, then without `--dry-run`. Refuses on blank project/tag, unknown names, bad duration. Resume-safe: rerun skips rows already in `runs/<period>.json`.
10. **Verify**: `clockify.py existing` for the range; report count and hours.
11. **Undo** if needed: `scripts/clockify.py undo runs/<period>.json` (interactive confirmation).

## Rules (agreed 2026-10-30)
- Only duration matters. Per day, one entry per RoundPie task title (key on title, not item id; tasks get renamed) and one per meeting subject. Sum, then round UP to 30 min once. Under 15 min → 15 min, flag TINY.
- Start time = first start that day; entries are manual entries with description.
- Meetings and pomodoro work on the same project/day stay separate entries (flag SAME_PROJECT_DAY is informational).
- Overlap between a meeting and a pomodoro: flag `OVERLAP <min> with <row> (<project>)`, user decides; default keep both.
- Billable always follows the project default; the CSV column is informational.
- Tags are mandatory (workspace forces tags). Meetings → `Meetings`; OMP conversion work → `Configuration`; report work → `Custom Report`; tickets → `Support`.
- Splits: user duplicates rows or says "split"; keep pieces as typed, warn if they don't sum to the original.
- Days that already have Clockify entries get flag EXISTING; never overwrite or delete existing entries.
- Descriptions: short, sentence case, no client prefix (project carries the client). Reuse past wording (e.g. OMP Thursday call = "Weekly call").
