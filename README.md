# agent-loop-supervisor

> A durable supervisor that keeps Claude Code agent loops running unattended through rate limits, crashes, and reboots.

![Python](https://img.shields.io/badge/python-3.8+-blue.svg)
![Built for Claude Code](https://img.shields.io/badge/built%20for-Claude%20Code-d97757.svg)
![Self-checks](https://img.shields.io/badge/self--checks-23%20passing-brightgreen.svg)
![Dependencies](https://img.shields.io/badge/dependencies-standard%20library-lightgrey.svg)

**An AI agent that doesn't quit when it hits a wall.**

Most people run an AI assistant, watch it work, and step in the moment it stalls. This is the opposite: an autonomous supervisor that runs Claude Code tasks for *days* on its own, unattended, and picks itself back up after any interruption.

`supervisor.py` runs a queue of tasks — **one task per `claude -p` call** — persisting state to `tasks.json` so a multi-day run survives sleeps, crashes, reboots, and Pro-plan usage limits. It is the harness; **the tasks are the loops.**

---

## The loop

Every task follows the same shape:

**observe → act → verify → stop**

The agent takes on a bounded task, validates its own output against a real signal, and finishes only when the criteria are genuinely met — resolving to a *named terminal state*: `success`, `clean no-op`, `blocked`, `approval-required`, `exhausted`, or `stagnated`.

Designing the loop is the easy part. The engineering is keeping it alive when infrastructure inevitably breaks.

## Built for durability

| Failure | What the supervisor does |
|---|---|
| **Usage / rate limit** | Parses when the window reopens (epoch, clock time, or relative), sleeps, and retries the *same* task — the cursor never advances, so no work is lost or duplicated. Falls back to polling if no reset time is printed. |
| **Machine crash / reboot mid-task** | State is written atomically (temp file + `os.replace`) at every step; on restart, any task left `in_progress` is recovered to `pending` and resumed. |
| **Transient error / hang** | A non-limit failure (or a call past the 30-minute timeout) is retried with exponential backoff, the failure context is logged, then the task is marked `error` and the cursor advances. |

Every sleep is clamped to `[60 s, 7 days]` (the upper bound covers Pro's weekly cap). Every event is appended to `supervisor.log`, and `Ctrl-C` exits cleanly with state saved.

### Proven offline — zero usage burned

```bash
python supervisor.py --selftest
```

Runs **23 self-checks** covering reset-time parsing (epoch / clock / relative), JSON-envelope parsing, schedule math, and crash-safe atomic saves — with no network calls and no Pro usage consumed.

## Quick start

```bash
# Prerequisite: the Claude Code CLI installed and on your PATH.

python supervisor.py --selftest   # offline self-checks; no usage burned
python supervisor.py --once       # run a single task, then exit (smoke test)
python supervisor.py              # drain the queue / run as a daemon
python supervisor.py --queue tasks.template.json   # use a different queue
```

`tasks.template.json` ships a safe, self-contained demo (`demo-haiku`) that writes a haiku, verifies it has exactly three non-empty lines, and stops — the full loop anatomy in one harmless run.

## Defining a task

A task is one JSON object; only `id` and `prompt` are required:

```json
{ "tasks": [ { "id": "nightly-docs", "prompt": "…", "status": "pending" } ] }
```

The authoring template:

> **Do the bounded task.** After each change, **run the same check** and keep only improvements. **Stop when** [goal, limit, or no progress]. **Ask before** [approval-gated action].

Two questions decide whether a task is loop-ready: *what single objective signal says this attempt beat the last?* and *when is it genuinely done, and when should it give up?* If you can answer both crisply, it's a viable loop.

Full schema, tuning knobs, and worked patterns live in **[SUPERVISOR.md](SUPERVISOR.md)** and `tasks.template.json`.

## Recurring tasks (the daemon)

Give a task a `schedule` and it stops being one-shot — after each success it reschedules itself and rests at `scheduled`:

```json
{
  "id": "weekly-reflection-prep",
  "schedule": { "every": "week", "weekday": "sun", "time": "19:00" },
  "notify": "Your weekly reflection is ready — run /reflect.",
  "prompt": "Prepare this week's blank, dated reflection entry; verify; stop."
}
```

When nothing is due, the supervisor sleeps until the next run instead of exiting. Times are local, so there's no timezone math.

## Worked example: a weekly reflection engine

The first real application lives in [`reflection/`](reflection/). You feed it a source you care about — a book like *Meditations*, a dense research paper, or your own notes — listed in a private config. Every week the supervisor:

1. **reads your chosen source(s)** — from the model's own knowledge for well-known books, or a file you drop in for papers and personal notes;
2. **rotates to a fresh idea** each week so the content never gets stale (tracked with a `FOCUS:` line);
3. **writes a dated, personalized set of reflection prompts** into your tracker; and
4. **signals that it's ready** — it drops a marker file and logs a banner.

You then fill it in with `/reflect`. No dashboards, no AI to babysit — it turns a piece of static content into a self-sustaining weekly habit.

Because it runs **on your machine**, it can read your local files (a cloud cron can't), and everything under `reflection/private/` — your source choices, tracker, and answers — is **gitignored and never leaves your disk**. See [`reflection/README.md`](reflection/README.md) for setup.

## Running unattended

- The supervisor uses `--permission-mode acceptEdits` so it never blocks on approval — keep irreversible or outward-facing steps fenced off *inside each prompt*.
- Keep the machine awake (`powercfg /change standby-timeout-ac 0` on Windows).
- A `schedule`d task fires only while the supervisor is running — leave `python supervisor.py` running, or start it at logon. Expect long sleeps between weekly runs; check `supervisor.log` to see what it's waiting on.

## Project layout

```
supervisor.py          the supervisor (self-contained, standard library only)
SUPERVISOR.md          operator's guide — full schema, tuning, durability notes
tasks.json             your live queue
tasks.template.json    worked task patterns (bounded edit, verify-by-signal, recurring)
reflection/            the weekly-reflection worked example (private data gitignored)
```

Requires **Python 3.8+** (standard library only) and the **Claude Code CLI**.
