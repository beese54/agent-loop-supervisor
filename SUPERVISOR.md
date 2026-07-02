# Agent-loop supervisor — operator's guide

`supervisor.py` runs a queue of tasks, one per `claude -p` invocation, persisting
state to `tasks.json` so a multi-day unattended run survives sleeps, crashes, and
Pro-plan usage limits. It is the harness; **the tasks are the loops.**

## Quick start

```bash
python supervisor.py            # run tasks.json to completion
python supervisor.py --once     # run a single task, then exit (good for a smoke test)
python supervisor.py --queue tasks.template.json   # use a different queue
python supervisor.py --selftest # offline self-checks; no network, no usage burned
```

Out of the box `tasks.json` holds one safe worked example (`demo-haiku`) that writes
a haiku to `demo_loop_output.txt`, verifies it's 3 lines, and stops. Watch it run
once, then replace it with your own work from `tasks.template.json`.

## Queue schema (`tasks.json`)

```json
{ "tasks": [ { "id": "...", "prompt": "...", "status": "pending" } ] }
```

| Field | Who sets it | Meaning |
|-------|-------------|---------|
| `id` | you (required) | Stable identifier; used in logs. |
| `prompt` | you (required) | The full instruction passed to `claude -p`. This is the loop. |
| `notes` | you (optional) | Human notes; ignored by the supervisor (JSON has no comments). |
| `schedule` | you (optional) | Makes the task **recurring**: `{"every":"week","weekday":"sun","time":"19:00"}` or `{"every":"day","time":"06:30"}`. Times are **local**. |
| `notify` | you (optional) | A message; on success the supervisor writes `brooks-playbook/_REFLECTION_DUE.md` and logs a banner. |
| `status` | both | `pending` → `in_progress` → `done`/`error`; recurring tasks rest at `scheduled`. Defaults to `pending`. |
| `attempts` | supervisor | Transient-failure retries used so far (limit hits don't count). |
| `next_run_at` / `last_run_at` | supervisor | ISO local timestamps for recurring tasks. |
| `started_at` / `finished_at` | supervisor | ISO timestamps. |
| `output` | supervisor | The assistant's result text on success (or stderr on error). |
| `error` | supervisor | Reason string when `status` is `error`. |

Tasks run top-to-bottom; the cursor is "the first `pending` task." Add work by
appending objects; re-run a finished task by setting its `status` back to `pending`.

## Writing a good task (the authoring template)

> **[Do the bounded task.]** After each change, **[run the same check]** and keep
> only improvements. **Stop when [goal, limit, or no progress].** **Ask before
> [approval-gated action].**

Two questions decide whether a task is loop-ready:

1. **What single objective signal says this attempt beat the last?** A number, a
   passing check, a diff, a screenshot — something a machine can read.
2. **When is it genuinely done, and when should it give up?** No measurable
   progress, budget exhausted, or blocked needing you.

If you can answer those two crisply, it's a viable loop. See `tasks.template.json`
for three worked patterns (bounded edit, verify-by-signal, approval-gated).

### Named terminal states

Have each prompt resolve to one of these and say which:

- **success** — the goal signal is met.
- **clean no-op** — nothing needed doing (already passing).
- **blocked** — needs something the agent can't get; stop and report.
- **approval-required** — the next step is irreversible/outward-facing; stop and ask.
- **exhausted** — budget/time/attempt limit hit.
- **stagnated** — no measurable progress between attempts.

## Recurring tasks (the daemon)

Give a task a `schedule` and it stops being one-shot: after each successful run the
supervisor sets it back to `scheduled` and computes the next `next_run_at`, instead
of marking it `done`. When **nothing is due**, the supervisor **sleeps until the
earliest scheduled task is due** rather than exiting — so `python supervisor.py`
becomes a long-lived daemon. A pure one-shot queue still drains and exits exactly as
before.

```json
{
  "id": "weekly-reflection-prep",
  "schedule": { "every": "week", "weekday": "sun", "time": "19:00" },
  "notify": "Your weekly reflection is ready — run /reflect.",
  "prompt": "Prepare this week's blank, dated reflection entry in the tracker; verify; stop."
}
```

This is what powers the **weekly reflection** (the book-agnostic system in
`reflection/`): every Sunday 19:00 *local* time the supervisor runs that task, which —
because it runs **on your machine** — reads your private `reflection/private/config.json`,
**generates** this week's entry from your configured source(s), writes it to
`reflection/private/tracker.md` (a cloud routine can't reach local files), and drops the
`notify` marker. You then fill it in with `/reflect`. Times are local, so there's no
timezone math. See `reflection/README.md`.

> Because it's a daemon, recurring tasks only fire while `supervisor.py` is
> actually running — see *Running unattended* below.

## How the rate-limit self-heal works

On a usage limit the supervisor **does not advance the cursor** — it sleeps, then
retries the *same* task, so no work is lost or duplicated. It figures out how long
to sleep, best-effort, from whatever Claude Code printed, trying three formats:

1. **Unix epoch** — `usage limit reached|1733850000` (seconds or milliseconds).
2. **Clock time** — `resets at 5pm` / `reset at 3:30pm`.
3. **Relative** — `resets in 2 hours 30 minutes`.

If none parse, it falls back to polling every `POLL` (20 min) until a call
succeeds. Sleeps are clamped to `[60 s, 7 days]` (the upper bound covers the Pro
weekly cap). Because the format isn't formally documented, detection is layered
and self-healing rather than dependent on any one pattern.

A non-zero exit that **isn't** a usage limit (or a call that hangs past
`TASK_TIMEOUT`, 30 min) is treated as a *transient* error and retried up to
`--max-attempts` (default 3) with exponential backoff before the task is marked
`error` and the cursor advances.

## Durability properties

- **Atomic state writes** — `tasks.json` is written via a temp file + `os.replace`,
  so a crash mid-write can't corrupt the queue.
- **Crash recovery** — on startup, any task stuck `in_progress` (killed mid-run) is
  reset to `pending` and retried.
- **Persistent log** — every event is appended to `supervisor.log` as well as
  printed, so multi-day history survives the terminal closing.
- **Graceful Ctrl-C** — state is saved at every step; interrupting prints a summary
  and exits cleanly.

## Running unattended (Windows / Pro plan)

- **Pre-grant permissions:** the script uses `--permission-mode acceptEdits` so it
  never blocks waiting for approval. Keep irreversible/outward-facing steps fenced
  off *inside each prompt* ("do NOT commit/push/publish…") — acceptEdits won't
  rescue you from a prompt that tells the agent to do something destructive.
- **Keep the machine awake:** `powercfg /change standby-timeout-ac 0`.
- **Keep it running (for recurring tasks):** a `schedule`d task only fires while
  `supervisor.py` is alive. Either leave `python supervisor.py` running in a terminal,
  or have **Task Scheduler** launch it at logon (Trigger: *At log on* → Action: start
  `python` with argument `supervisor.py`, "Start in" = the project folder). It will
  sleep until the next run on its own.
- **Expect long sleeps:** between weekly runs it sleeps for days, and Pro's weekly cap
  can add hours on top. Check `supervisor.log` to see what it's waiting on.

## Tuning (constants at the top of `supervisor.py`)

| Constant | Default | What it controls |
|----------|---------|------------------|
| `POLL` | 20 min | Fallback wait when no reset time can be parsed. |
| `MIN_SLEEP` / `MAX_SLEEP` | 60 s / 7 days | Clamp on any single limit sleep. |
| `BUFFER` | 120 s | Slack added after a parsed reset time. |
| `MAX_ATTEMPTS` | 3 | Retries for a transient (non-limit) failure. |
| `BACKOFF_BASE` | 30 s | Exponential backoff base between transient retries. |
| `TASK_TIMEOUT` | 30 min | Kill a single `claude -p` call after this long. |
