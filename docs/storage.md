# Storage

Where a workspace's files live, how they are named, and how to operate them.

## Layout

Every stored file is a `file` row in `artifacts`. Its `path` is a **key relative to the
workspace's file area** — never an absolute path.

| Key | What goes there |
|---|---|
| `<PROJECT KEY>/sources/<relative path>` | files a person dropped or filed into a project |
| `<PROJECT KEY>/results/<file name>` | files a task of that project produced |
| `inbox/<YYYY-MM-DD>/<relative path>` | dropped files not tied to a project yet (onboarding drops) |
| `<PROJECT KEY>/sources/<link name>/<path>`, `inbox/sources/<link name>/<path>` | a linked folder's files (one stable place per link; [connections.md](connections.md#linked-folders)) |
| `inbox/results/<file name>` | files produced by a one-off task (the Inbox project) or outside any task |
| `.staging/…`, `.previews/…` | uploads in flight, scratch files, video poster frames; never listed |

Examples:

```
NL/sources/shoot/day 1/intro.mp4        dropped into project NL
NL/results/intro-1080p.mp4              made from it by task NL-3
inbox/2026-11-24/Downloads/contract draft.pdf
```

- Names stay human: a result is `<source stem>-<what it is>.<ext>` (`intro-1080p.mp4`,
  `intro-thumb.jpg`). A taken name gets `-2`, `-3`…. A dropped file whose exact bytes
  are already recorded at that place (the name, or a numbered copy of it) is the same
  file arriving again: the one record is kept (its batch updated), no second copy.
- The dropped files a first project rests on move (record and bytes together) into its
  `sources/` when onboarding starts it (`storage.move`).
- The Inbox project shares the lowercase `inbox` folder, so no two folders differ by case
  alone (that would not survive a copy between a Mac and a Linux server).
- On disk (`STORAGE=local`) the file area is `DATA_DIR/<tenant id>/`.

## What a file knows

| Column | Meaning |
|---|---|
| `path` | its key |
| `sha256` | content fingerprint, computed while writing |
| `origin` | `dropped` (a person brought it), `produced` (a tool made it), `linked` (from a linked folder on another computer), `seeded` (recorded without a tool saying how) |
| `derived_from` | for a result: the artifact it was made from (composite FK inside the tenant) |
| `project_id`, `task_id`, `run_id` | where it belongs and what produced it |

Server folders (`workspace.*`) are read in place and are not stored files. A linked folder's
files are stored files (`origin = linked`): a changed file replaces the content of the same
artifact (same key, new fingerprint); a removed one keeps its bytes and gets `meta.gone_at`.

## The interface

`backend/storage.py` — `Store`, addressed by key only:

| Method | |
|---|---|
| `put(key, stream, overwrite=False)` | write, hashing as it goes; returns size + sha256; refuses a taken key |
| `put_path(key, local_path)` | take over a scratch file from `temp_path` |
| `open(key)`, `stat(key)`, `exists(key)` | read |
| `move(src, dest)` | rename; never overwrites |
| `delete(key)` | remove if present |
| `list(prefix)` | every file under a prefix, hidden areas excluded |
| `local_path(key)` | context manager: a real path for tools that need one (ffmpeg) |
| `temp_path(suffix)` | context manager: a scratch path to write to, then `put_path` |

`LocalStore` (a folder) is the only implementation; `STORAGE=local` is the only value.
Callers get the tenant's store from `get_store(tenant_id)` / `store_for(conn)` /
`ctx.store`; the tenant comes from the session. Tools file bytes with
`backend/packs/artifacts.py:store_file`, which picks the key, writes, and records
fingerprint, origin and source in one place.

### What a bucket backend would have to provide

Nothing in the callers changes. A second class implementing `Store` with:

- the **same keys** (object name = `<tenant id>/<key>`), so the database needs no rewrite;
- `put` hashing the stream while uploading and refusing an existing key unless `overwrite`
  (a conditional write);
- `move` as copy-then-delete that refuses an existing destination;
- `list` skipping keys with a dot-prefixed segment;
- `local_path` downloading the object to a temp file and deleting it when the block ends;
- `temp_path` returning a system temp file, and `put_path` uploading it then deleting it;
- a branch in `get_store` for the new `STORAGE` value.

Downloads already hold `local_path` open until the response body is sent.

## Tools

All in `backend/tools/storage.py`, called through `tools.call` (audited in `tool_call_log`).

| Tool | Effect | Does |
|---|---|---|
| `storage.list` | read | files under a folder (`NL`, `NL/results`, `inbox`…), sorted by name / date / size / kind, paged |
| `storage.move` | write | one file to another project (`sources` or `results`, optional subfolder) or to the inbox. The artifact keeps its id. The record is updated first and the bytes move last, inside the tool's savepoint: if the bytes cannot move, the record is rolled back |
| `storage.verify` | read | recomputes fingerprints; reports `missing` (recorded, no bytes), `changed` (bytes differ), `unrecorded` (bytes, no record) |
| `storage.adopt` | write | moves files from older layouts (`intake/<batch>/…`, `media/…`, `files/…`) into this one; fills missing fingerprints, origin and source links; hides old poster frames; `dry_run` reports without changing. A second run changes nothing. It also re-finds the bytes of a move whose record was lost |

`files.intake` takes an optional `project_id` (→ `<KEY>/sources/`); without it files land in
`inbox/<date>/`. `folder_links.receive` / `folder_links.mark_gone` keep a linked folder's files;
only that link's own client can cause them. There is no delete or export tool.

Migrating an existing workspace: `make migrate` (adds the columns; touches no file), then
call `storage.adopt` once per workspace, then `storage.verify`.

## Seeing it

`GET /api/files?prefix=&sort=name|kind|size|date&descending=&limit=&offset=` returns the
folder tree (projects → sources / results, inbox) and one page of files. The Files screen
shows where each file came from (dropped, or the task that produced it) and what a result
was made from. Ticked files go into a project (or back to the Inbox) with one select:
`POST /api/files/move {artifact_ids, project_id?}`, one audited `storage.move` each.

## Moving to a server

Copy `DATA_DIR` and dump/restore the database. Point `DATA_DIR` (and `DATABASE_URL`) at
the new places. Nothing is rewritten: every `path` is relative to the workspace's file
area. `storage.verify` on the server confirms every file arrived intact.
