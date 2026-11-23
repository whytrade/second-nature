---
name: core
description: Always-on basics — save and list notes and text files, and create or plan tasks. Use for any small write that should leave a record.
---

# Core

Always enabled for every workspace.

## Tools

| Tool | Effect | Use it to |
|---|---|---|
| `notes.create {title, body, project_id?}` | write | keep a short text note, optionally on a project |
| `notes.list {project_id?, limit?}` | read | list notes, newest first |
| `files.save {name, content}` | write | save a text file (≤ 1 MB) into the workspace's files |
| `files.list {project_id?, limit?}` | read | list saved files, newest first |
| `tasks.create`, `tasks.apply_plan`, … | write | built into the engine; create tasks and apply accepted plans |

## When to use

- A finding, decision or summary someone will want later → `notes.create`.
- Output that is a document (markdown, CSV, JSON) → `files.save`; it becomes a downloadable artifact.
- Never create tasks to "remember" something; use a note.

## How

- Notes and files are artifacts: they show on the task and project they were made for.
- File names are sanitised and made unique; the saved path is returned.
