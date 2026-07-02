# Adding source files

Most well-known **books** need nothing here — just name them in `private/config.json`
(`{"type":"book","title":"…","author":"…"}`) and the agent works from its own knowledge
(with a web check for specifics).

Use a **file** when the source is a paper, a lesser-known work, your own notes, or anything
you want the agent to read verbatim:

1. Drop the file into **`reflection/private/sources/`** (this folder is gitignored — files
   stay local). Supported: `.pdf`, `.md`, `.txt`, `.epub`-exported text.
2. Reference it from a source entry's `"file"` field, **relative to `private/`**:
   ```json
   { "type": "paper", "title": "Attention Is All You Need", "file": "sources/attention.pdf" }
   ```
3. You can mix named books and file-backed sources freely — a "compilation" is just several
   entries in the `sources` array.

Nothing in `private/sources/` is ever committed or pushed.
