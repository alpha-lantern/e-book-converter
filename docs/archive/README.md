# Archive

Everything in this folder is **historical**. These are AI-assisted planning notes, session summaries and guides written during early development. They are kept for context only and **may not match the current code**.

Known examples of drift:

- Many documents describe a Flutter admin dashboard (`admin/`). It was removed; the React editor (`editor/`) replaced it.
- Several documents describe a Next.js renderer. The reader is actually built with **Astro 6 + React** (`reader/`).
- Data models, block types and database details in these notes predate the current parser and migrations.
- Roadmaps and milestones are not commitments and may already be obsolete.

For current information, start with the root [README](../../README.md) and the docs in [`docs/`](../README.md). Where a document here conflicts with the code, the code wins.

Contents:

- `planning/`: original MVP planning documents (formerly `context/` at the repo root).
- `SESSION_SUMMARY.md`, `PERFORMANCE_ROADMAP.md`: development session notes.
- `TESTING_GUIDE.md`: the old manual testing guide. Its useful parts were folded into the root README.
