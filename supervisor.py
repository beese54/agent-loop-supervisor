"""
Agent-loop supervisor for Claude Code (Pro plan).

Runs one task per `claude -p` invocation, persisting state to tasks.json so the
loop survives sleeps, crashes, and reboots. When a run comes back rate-limited,
it sleeps until the usage window reopens and retries the *same* task — the cursor
never advances on a limit hit, so no work is lost or duplicated.

Reset detection is best-effort across three message formats — Unix epoch
("usage limit reached|1733850000"), clock time ("resets at 5pm"), and relative
("resets in 2 hours") — with a polling fallback: if no reset time can be parsed,
it retries every POLL seconds until a call succeeds. Either way the loop heals.

A transient execution error (a non-zero exit that is NOT a usage limit, or a hung
call that hits TASK_TIMEOUT) is retried up to MAX_ATTEMPTS with exponential
backoff before the task is marked "error" and the cursor advances.

Tasks may be one-shot (run once, then "done") or RECURRING: give a task a
"schedule" (e.g. {"every": "week", "weekday": "sun", "time": "19:00"}) and after
each success it reschedules itself instead of finishing. With recurring tasks the
supervisor becomes a long-lived daemon — when nothing is due it sleeps until the
next run. Schedule times are LOCAL. A task with a "notify" string drops a marker
file and logs a banner when it completes (used by the weekly reflection loop).

Usage:
    python supervisor.py                  # run the queue / run as a daemon
    python supervisor.py --once           # run a single due task, then exit
    python supervisor.py --queue q.json   # use a different queue file
    python supervisor.py --selftest       # offline self-checks; no network/usage

Prerequisites for unattended multi-day running:
    - Pre-grant permissions (this script uses --permission-mode acceptEdits).
    - Keep the machine awake (Windows: powercfg /change standby-timeout-ac 0).
    - Note: Pro has a weekly cap on top of the 5-hour window; expect long sleeps.
"""

import argparse
import datetime
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
from collections import Counter

# ---- configuration -------------------------------------------------------
QUEUE = pathlib.Path(__file__).with_name("tasks.json")
LOG = pathlib.Path(__file__).with_name("supervisor.log")

POLL = 20 * 60              # fallback wait (s) when no reset time can be parsed
MIN_SLEEP = 60             # never sleep less than this on a limit hit
MAX_SLEEP = 7 * 24 * 3600  # cap one sleep at 7 days (Pro weekly-cap safety)
BUFFER = 120              # seconds added after a parsed reset, to be safe
MAX_ATTEMPTS = 3          # retries for a transient (non-limit) failure
BACKOFF_BASE = 30         # backoff = BACKOFF_BASE * 2**(attempt-1) seconds
TASK_TIMEOUT = 30 * 60    # kill a single `claude -p` call after this many seconds

# Substrings that mark a usage/rate limit. Scanned ONLY on a failed run, so a
# successful task whose *content* mentions "rate limit" can't trip the detector.
MARKERS = ("usage limit", "rate limit", "resets at", "limit reached",
           "rate_limit_error")

# Resolve the real executable. On Windows the npm install is a .cmd/.ps1 shim,
# not claude.exe, so the bare name "claude" fails under subprocess (shell=False).
CLAUDE = shutil.which("claude")

# Marker dropped (and a banner logged) when a task with a "notify" field finishes;
# the weekly reflection loop uses it to signal "your tracker is ready to fill in".
# Lives under reflection/private/, so it's gitignored along with the rest.
MARKER = pathlib.Path(__file__).with_name("reflection") / "private" / "_REFLECTION_DUE.md"

WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


# ---- small helpers -------------------------------------------------------
def _now_iso():
    return datetime.datetime.now().isoformat(timespec="seconds")


def fmt_dur(seconds):
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def log(msg):
    """Print and append to supervisor.log. Logging must never crash the loop."""
    line = f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    try:
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


# ---- state persistence ---------------------------------------------------
def load(path=QUEUE):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def save(data, path=QUEUE):
    """Atomic write: a crash mid-write can't corrupt the queue."""
    path = pathlib.Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)  # atomic on Windows + POSIX


def ensure_fields(task, now=None):
    """Initialize missing metadata so older/hand-written queues still load."""
    task.setdefault("status", "pending")
    task.setdefault("attempts", 0)
    task.setdefault("output", None)
    if task.get("schedule") and not task.get("next_run_at"):
        task["next_run_at"] = compute_next_run(task["schedule"], now).isoformat(
            timespec="seconds")
    return task


def _parse_hhmm(s):
    parts = str(s).split(":")
    return int(parts[0]), (int(parts[1]) if len(parts) > 1 else 0)


def compute_next_run(schedule, now=None):
    """Next LOCAL datetime strictly after `now` matching a schedule. Supports
    {"every":"week","weekday":"sun","time":"19:00"} and {"every":"day","time":...}.
    Pure — `now` is injectable for testing."""
    now = now or datetime.datetime.now()
    hh, mm = _parse_hhmm(schedule.get("time", "09:00"))
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if (schedule.get("every") or "week").lower() == "day":
        if target <= now:
            target += datetime.timedelta(days=1)
        return target
    wd = WEEKDAYS.get((schedule.get("weekday") or "sun").lower()[:3], 6)
    target += datetime.timedelta(days=(wd - now.weekday()) % 7)
    if target <= now:
        target += datetime.timedelta(days=7)
    return target


def is_due(task, now):
    """True if a task should run now. One-shot 'pending' tasks are always due;
    scheduled tasks become due once their next_run_at has passed."""
    if task.get("status") in ("done", "error", "in_progress"):
        return False
    nra = task.get("next_run_at")
    if nra:
        try:
            return datetime.datetime.fromisoformat(nra) <= now
        except ValueError:
            return True  # unparseable -> run rather than stall forever
    return task.get("status") == "pending"


def next_due(data, now):
    return next((t for t in data["tasks"] if is_due(t, now)), None)


def recover(data):
    """Reset tasks left 'in_progress' by a previous crash back to 'pending'."""
    n = 0
    for t in data["tasks"]:
        if t.get("status") == "in_progress":
            t["status"] = "pending"
            n += 1
    return n


def summary(data):
    counts = Counter(t.get("status", "pending") for t in data["tasks"])
    log(f"queue: {dict(counts)}")


def do_notify(message):
    """Signal a completed 'notify' task: drop a durable marker file and log a
    banner. Best-effort — never crashes the loop."""
    try:
        MARKER.write_text(
            f"# Reflection ready\n\n{message}\n\n_Prepared {_now_iso()}_\n",
            encoding="utf-8")
    except OSError:
        pass
    log(f"=== REFLECTION READY === {message}")


# ---- claude invocation + output parsing ----------------------------------
def run(prompt):
    """Invoke `claude -p`. Returns (stdout, stderr, returncode, timed_out)."""
    try:
        p = subprocess.run(
            [CLAUDE, "-p", prompt, "--output-format", "json",
             "--permission-mode", "acceptEdits"],  # pre-grant so it never blocks
            capture_output=True, text=True, timeout=TASK_TIMEOUT,
        )
        return p.stdout, p.stderr, p.returncode, False
    except subprocess.TimeoutExpired as e:
        out, err = e.stdout or "", e.stderr or ""
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        if isinstance(err, bytes):
            err = err.decode(errors="replace")
        return out, err, None, True


def extract_result(stdout):
    """Pull the assistant's text out of the --output-format json envelope.
    Falls back to raw stdout if it isn't the expected JSON shape."""
    try:
        obj = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return stdout
    if isinstance(obj, dict):
        return obj.get("result", stdout)
    return stdout


def is_error_envelope(stdout):
    """True/False if the JSON envelope explicitly flags an error; None if the
    output isn't the expected JSON shape (caller treats None as 'unknown')."""
    try:
        obj = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(obj, dict) and "is_error" in obj:
        return bool(obj["is_error"])
    return None


def rate_limited(text):
    return any(m in text.lower() for m in MARKERS)


def seconds_until_reset(text, now=None):
    """Best-effort seconds-to-wait until the usage window reopens, parsed from
    Claude Code output. Tries epoch, clock, then relative forms and returns the
    first that yields a future time, clamped to [MIN_SLEEP, MAX_SLEEP]. Returns
    None if nothing parses (caller falls back to POLL). `now` is injectable for
    testing."""
    now = now or datetime.datetime.now()
    for parser in (_epoch_reset, _clock_reset, _relative_reset):
        secs = parser(text, now)
        if secs is not None:
            return max(MIN_SLEEP, min(int(secs) + BUFFER, MAX_SLEEP))
    return None


def _epoch_reset(text, now):
    """Match 'usage limit reached|1733850000' epoch timestamps (s or ms)."""
    m = re.search(r"limit reached\|(\d{9,13})", text, re.I)
    if not m:
        m = re.search(r"reset[^\d]{0,12}(\d{10,13})\b", text, re.I)
    if not m:
        return None
    raw = int(m.group(1))
    epoch = raw / 1000 if raw > 10_000_000_000 else raw  # ms -> s if needed
    delta = epoch - now.timestamp()
    return delta if delta > 0 else None


def _clock_reset(text, now):
    """Match 'resets at 5pm' / 'reset at 3:30pm' clock times."""
    m = re.search(r"reset[s]?(?:\s+at)?\s+(\d{1,2}(?::\d{2})?\s*[ap]m)", text, re.I)
    if not m:
        return None
    s = m.group(1).strip().lower().replace(" ", "")
    fmt = "%I:%M%p" if ":" in s else "%I%p"
    try:
        t = datetime.datetime.strptime(s, fmt)
    except ValueError:
        return None
    target = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
    if target <= now:
        target += datetime.timedelta(days=1)
    return (target - now).total_seconds()


def _relative_reset(text, now):
    """Match 'resets in 2 hours 5 minutes' / 'in 30m' / 'in 45 seconds'."""
    # Longest-first + a trailing \b so 'h' can't shadow 'hours' in alternation.
    unit = (r"hours|hour|hrs|hr|h|minutes|minute|mins|min|m|"
            r"seconds|second|secs|sec|s")
    m = re.search(rf"\bin\s+((?:\d+\s*(?:{unit})\b\s*)+)", text, re.I)
    if not m:
        return None
    total = 0
    for num, u in re.findall(rf"(\d+)\s*({unit})\b", m.group(1), re.I):
        u = u.lower()
        if u.startswith("h"):
            total += int(num) * 3600
        elif u.startswith("s"):
            total += int(num)
        else:  # m / min / minute(s)
            total += int(num) * 60
    return total if total > 0 else None


# ---- the loop ------------------------------------------------------------
def process(task, data, path, max_attempts):
    """Run one task. Returns True if the cursor should advance (task reached a
    terminal done/error state), or False to retry the same task (rate limit or a
    transient failure within the retry budget). Persists state at every step."""
    task["status"] = "in_progress"
    task["attempts"] = task.get("attempts", 0) + 1
    task["started_at"] = _now_iso()
    save(data, path)
    log(f"running {task['id']} (attempt {task['attempts']})")

    stdout, stderr, rc, timed_out = run(task["prompt"])
    err_flag = is_error_envelope(stdout)

    # 1) Clean success: rc 0 and the envelope didn't flag an error.
    if not timed_out and rc == 0 and err_flag is not True:
        task["status"] = "done"
        task["output"] = extract_result(stdout)
        task["error"] = None
        task["finished_at"] = _now_iso()
        save(data, path)
        log(f"  -> done {task['id']}")
        return True

    # 2) Failure. Only NOW scan for usage-limit markers, so a successful task's
    #    content that merely mentions "rate limit" can't trip the detector.
    fail_text = stderr + "\n" + stdout
    if rate_limited(fail_text):
        wait = seconds_until_reset(fail_text) or POLL
        task["status"] = "pending"     # do NOT advance; retry the same task
        task["attempts"] -= 1          # a limit hit must not burn a retry
        save(data, path)
        log(f"usage limit on {task['id']} — sleeping {fmt_dur(wait)}, "
            f"then retrying (cursor not advanced)")
        time.sleep(wait)
        return False

    # 3) Transient execution error / timeout.
    reason = ("timeout" if timed_out
              else f"exit {rc}" if rc not in (0, None)
              else "error envelope")
    if task["attempts"] >= max_attempts:
        task["status"] = "error"
        task["error"] = reason
        task["output"] = extract_result(stdout) if stdout.strip() else stderr
        task["finished_at"] = _now_iso()
        save(data, path)
        log(f"  -> error {task['id']} ({reason}); gave up after "
            f"{task['attempts']} attempt(s)")
        return True

    backoff = min(BACKOFF_BASE * 2 ** (task["attempts"] - 1), MAX_SLEEP)
    task["status"] = "pending"
    save(data, path)
    log(f"  transient failure on {task['id']} ({reason}); backoff "
        f"{fmt_dur(backoff)} then retry ({task['attempts']}/{max_attempts})")
    time.sleep(backoff)
    return False


def main(argv=None):
    args = parse_args(argv)
    if args.selftest:
        return selftest()
    if not CLAUDE:
        sys.exit("Error: 'claude' CLI not found on PATH. Install Claude Code first.")

    path = pathlib.Path(args.queue)
    data = load(path)
    for t in data["tasks"]:
        ensure_fields(t)
    recovered = recover(data)
    if recovered:
        log(f"recovered {recovered} task(s) stuck in_progress -> pending")
    save(data, path)

    try:
        while True:
            now = datetime.datetime.now()
            data = load(path)
            for t in data["tasks"]:
                ensure_fields(t, now)
            task = next_due(data, now)

            if task is None:
                # Nothing due. If recurring tasks are waiting, sleep until the
                # earliest is due; otherwise the one-shot queue is finished.
                waiting = [datetime.datetime.fromisoformat(t["next_run_at"])
                           for t in data["tasks"]
                           if t.get("status") not in ("done", "error")
                           and t.get("next_run_at")]
                if not waiting:
                    summary(data)
                    log("all tasks done.")
                    break
                soonest = min(waiting)
                wait = max(1, min((soonest - datetime.datetime.now()).total_seconds(),
                                  MAX_SLEEP))
                log(f"nothing due — sleeping {fmt_dur(wait)} until "
                    f"{soonest:%Y-%m-%d %H:%M}")
                time.sleep(wait)
                continue

            advanced = process(task, data, path, args.max_attempts)

            # A recurring task that just succeeded reschedules itself instead of
            # finishing; a "notify" task drops its marker.
            if advanced and task.get("status") == "done":
                if task.get("notify"):
                    do_notify(task["notify"])
                if task.get("schedule"):
                    nxt = compute_next_run(task["schedule"], datetime.datetime.now())
                    task["status"] = "scheduled"
                    task["last_run_at"] = task.get("finished_at")
                    task["next_run_at"] = nxt.isoformat(timespec="seconds")
                    task["attempts"] = 0
                    save(data, path)
                    log(f"  rescheduled {task['id']} -> {task['next_run_at']}")

            if advanced and args.once:
                log("--once: stopping after one completed task.")
                break
    except KeyboardInterrupt:
        log("interrupted — state is saved at each step; exiting cleanly.")
        try:
            summary(load(path))
        except Exception:
            pass
        return 0
    return 0


def parse_args(argv):
    ap = argparse.ArgumentParser(
        description="Agent-loop supervisor for Claude Code.")
    ap.add_argument("--queue", default=str(QUEUE),
                    help="path to the task queue JSON (default: tasks.json)")
    ap.add_argument("--once", action="store_true",
                    help="run a single task to completion, then exit")
    ap.add_argument("--max-attempts", type=int, default=MAX_ATTEMPTS,
                    help="retries for a transient (non-limit) failure")
    ap.add_argument("--selftest", action="store_true",
                    help="run offline self-checks (no network, no usage), then exit")
    return ap.parse_args(argv)


# ---- offline self-test (no network, no usage) ----------------------------
def selftest():
    import tempfile
    now = datetime.datetime(2026, 6, 30, 12, 0, 0)
    failures = []

    def check(name, cond):
        print(f"  {'ok  ' if cond else 'FAIL'} {name}")
        if not cond:
            failures.append(name)

    # reset parsing — epoch (seconds), ~2h ahead
    fut = int(now.timestamp()) + 7200
    s = seconds_until_reset(f"Claude AI usage limit reached|{fut}", now=now)
    check("epoch-seconds ~2h", s is not None and abs(s - (7200 + BUFFER)) < 5)

    # reset parsing — epoch (milliseconds), ~1h ahead
    ms = (int(now.timestamp()) + 3600) * 1000
    s = seconds_until_reset(f"limit reached|{ms}", now=now)
    check("epoch-millis ~1h", s is not None and abs(s - (3600 + BUFFER)) < 5)

    # reset parsing — clock, later same day (noon -> 5pm = 5h)
    s = seconds_until_reset("Claude usage limit reached. resets at 5pm", now=now)
    check("clock 5pm = 5h", s is not None and abs(s - (5 * 3600 + BUFFER)) < 90)

    # reset parsing — clock, earlier -> next day (noon -> 9am = 21h)
    s = seconds_until_reset("resets at 9:00am", now=now)
    check("clock 9am next-day = 21h", s is not None and abs(s - (21 * 3600 + BUFFER)) < 90)

    # reset parsing — relative
    s = seconds_until_reset("your limit resets in 2 hours 30 minutes", now=now)
    check("relative 2h30m", s is not None and abs(s - (2 * 3600 + 30 * 60 + BUFFER)) < 5)

    # clamp a far-future epoch to MAX_SLEEP
    s = seconds_until_reset(f"limit reached|{int(now.timestamp()) + 10**8}", now=now)
    check("clamp to MAX_SLEEP", s == MAX_SLEEP)

    # unparseable time -> None (caller falls back to POLL)
    check("no-time -> None", seconds_until_reset("limit reached, try later", now=now) is None)

    # limit detection
    check("rate_limited true", rate_limited("Claude AI usage limit reached|123"))
    check("rate_limited false", not rate_limited('{"is_error": false, "result": "ok"}'))

    # JSON envelope parsing
    ok_json = json.dumps({"type": "result", "is_error": False, "result": "hello"})
    err_json = json.dumps({"type": "result", "is_error": True, "result": "boom"})
    check("extract result", extract_result(ok_json) == "hello")
    check("is_error False", is_error_envelope(ok_json) is False)
    check("is_error True", is_error_envelope(err_json) is True)
    check("non-json passthrough", extract_result("plain text") == "plain text")
    check("is_error unknown", is_error_envelope("plain text") is None)

    # --- scheduling ---
    wed = datetime.datetime(2026, 7, 1, 12, 0)   # a Wednesday
    sched = {"every": "week", "weekday": "sun", "time": "19:00"}
    check("next Sunday from Wed",
          compute_next_run(sched, wed) == datetime.datetime(2026, 7, 5, 19, 0))
    check("Sun 20:00 -> following Sun",
          compute_next_run(sched, datetime.datetime(2026, 7, 5, 20, 0))
          == datetime.datetime(2026, 7, 12, 19, 0))
    check("Sun 09:00 -> same day 19:00",
          compute_next_run(sched, datetime.datetime(2026, 7, 5, 9, 0))
          == datetime.datetime(2026, 7, 5, 19, 0))
    check("daily next 06:30",
          compute_next_run({"every": "day", "time": "06:30"}, wed)
          == datetime.datetime(2026, 7, 2, 6, 30))

    future = (wed + datetime.timedelta(days=2)).isoformat(timespec="seconds")
    past = (wed - datetime.timedelta(hours=1)).isoformat(timespec="seconds")
    d = {"tasks": [{"id": "s1", "status": "scheduled", "next_run_at": future},
                   {"id": "s2", "status": "scheduled", "next_run_at": past}]}
    check("not-yet-due skipped",
          next_due({"tasks": [d["tasks"][0]]}, wed) is None)
    check("due is picked", next_due(d, wed)["id"] == "s2")
    check("ensure_fields stamps next_run_at",
          ensure_fields({"schedule": sched}, wed)["next_run_at"]
          == datetime.datetime(2026, 7, 5, 19, 0).isoformat(timespec="seconds"))

    # atomic save round-trips and leaves no .tmp residue
    with tempfile.TemporaryDirectory() as d:
        p = pathlib.Path(d) / "q.json"
        save({"tasks": [{"id": "t1", "status": "pending"}]}, p)
        check("atomic save round-trip", load(p)["tasks"][0]["id"] == "t1")
        check("no .tmp residue", not (pathlib.Path(d) / "q.json.tmp").exists())

    print("SELFTEST OK" if not failures else f"SELFTEST FAILED: {failures}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
