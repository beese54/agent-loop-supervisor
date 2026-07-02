# Weekly generation prompt (canonical reference)

This is the source-of-truth for what the weekly `weekly-reflection-prep` task does. The live
copy is the `prompt` field of that task in `../tasks.json`; keep them in sync. It runs as a
local `claude -p` call (`--permission-mode acceptEdits`), so it can read/write project files.

---

Generate this week's reflection entry from the user's configured source(s). Paths are
relative to the agent_loop project root.

1. Read `reflection/private/config.json`. **If it does not exist**, write a short note to
   `reflection/private/_REFLECTION_DUE.md` telling the user to create it by copying
   `reflection/config.example.json`, then stop — do not invent sources.

2. Resolve each entry in `sources`:
   - If it has a `"file"`, read that file from `reflection/private/sources/`.
   - Otherwise use your own knowledge of the named work (title + author). If unsure of a
     specific framework or claim, do a quick web check rather than inventing it.

3. Open the tracker named by `config.tracker` (default `reflection/private/tracker.md`).
   Determine today's date (YYYY-MM-DD). Count existing dated entries and read the most recent
   `FOCUS:` line to choose **this week's rotating focus** — advance to a *different* idea/
   theme/chapter from the source(s) than recent weeks, weighting any `focus_areas`.

4. Compose this week's block in this shape (keep the headings; fill the focus prompts from
   the source, leave answer lines blank):

   ```
   WEEK OF: <date>
   FOCUS: <this week's idea, drawn from the source(s)>

   CORE
   1. How was your week, overall (1-10) and why? ___
   2. What did you actually apply from <source> this week? ___
   3. One thing to carry into next week: ___

   THIS WEEK — <focus>
   4. <prompt grounded in the focus idea> ___
   5. <prompt grounded in the focus idea> ___
   6. <optional third focus prompt> ___
   ```

5. Append the block under the tracker's `## Entries` heading, below any existing blocks, and
   add a row to the at-a-glance grid: this week's date + the `FOCUS` + blank score/notes.
   Preserve ALL existing content exactly — never overwrite or fill earlier weeks.

6. Write `reflection/private/_REFLECTION_DUE.md` (the notify marker is also handled by the
   supervisor). Verify the block + grid row are present, then stop. Do **not** answer any
   prompt — only prepare the dated, blank entry.
