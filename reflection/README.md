# Reflection — a book-agnostic weekly reflection loop

Pick any book, paper, or compilation. Every week the agent-loop supervisor reads your
private config, pulls your source(s), and **generates** that week's reflection — a few
constant questions plus a rotating focus drawn from the material — into your tracker. You
fill it in with `/reflect`.

Nothing here is tied to a specific author; the source(s) are entirely yours, and your
choices + answers stay **private** (see *Privacy* below).

---

## Setup (3 steps)

1. **Create your config.** Copy the template and edit it:
   ```
   cp reflection/config.example.json reflection/private/config.json
   ```
   List the book(s)/paper(s) you want to reflect on. A starter `private/config.json` may
   already exist — just edit it.

2. **(Optional) Add source files.** For papers or anything the model won't know well, drop
   the PDF/markdown/notes into `reflection/private/sources/` and reference it from a source's
   `"file"` field. Well-known books need only a title + author. See `sources.README.md`.

3. **Keep the supervisor running.** The weekly task fires only while `supervisor.py` is
   running (`python supervisor.py`, or auto-start at logon — see `../SUPERVISOR.md`). On its
   schedule it generates the week's entry and drops `private/_REFLECTION_DUE.md`.

Then each week: **run `/reflect`** — it interviews you through that week's generated prompts
and saves your answers to the tracker.

---

## Config (`private/config.json`)

| Field | Meaning |
|-------|---------|
| `sources[]` | Your material. `{"type":"book","title":...,"author":...}` for known works; add `"file":"sources/x.pdf"` to point at a dropped file (any `type`). |
| `focus_areas` | Optional priorities; the weekly rotation weights these. |
| `cadence` | Documents the schedule (`{every,weekday,time}`, local). The live schedule is the matching task in `../tasks.json` — keep them in sync. |
| `tracker` | Path to your tracker file (default `reflection/private/tracker.md`). |

See `config.example.json` for a filled-in example.

## How a week is generated

The generator (the `weekly-reflection-prep` task in `../tasks.json`; canonical copy in
`generate.md`) produces a dated block with:

- a **stable core** — the same 3 questions every week (how the week went · what you applied
  from the source · one thing to carry forward), so weeks stay comparable; plus
- a **rotating focus** — 2–3 prompts grounded in a different idea from your source(s) each
  week, tagged with a `FOCUS:` line so the rotation can advance.

## Privacy

`reflection/private/` is **gitignored** — your source choices, your tracker, your answers,
and dropped files are never committed or pushed. Only this generic scaffolding (README,
example config, generation prompt) is tracked. Verify with:
```
git check-ignore reflection/private/config.json   # -> prints the path = ignored
```
