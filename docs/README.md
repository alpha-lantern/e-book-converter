# Project Codex Documentation

Technical documentation for **Project Codex**, the PDF-to-web-book conversion engine. For an overview and quickstart, see the root [README](../README.md).

## Available Documentation

### Architecture & Database
- **[Database Schema](./database_schema.md)**: Reference for the PostgreSQL schema (tables, relationships, RLS policies, enums, triggers). The SQL in `supabase/migrations/` is the source of truth.
- **[Codex Specification](./codex_specification.md)**: Overview of the Codex Manifest data structure. The generated JSON Schema at `packages/codex-ui/src/types/codex.schema.json` is authoritative.

### Workflow Guides
- **[Python Engine Setup](./python_engine_setup.md)**: Setting up the Python parser environment, running tests and linting.

## Archive
Early planning documents, session notes and the old testing guide live in [`archive/`](./archive/README.md). They are historical and may not match the current code.
