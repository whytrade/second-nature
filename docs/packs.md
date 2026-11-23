# Capability packs

![packs](packs.svg)

| File | Purpose |
|---|---|
| `packs/<key>/pack.toml` | key, name, version, description, capabilities, works_on, system_deps, tools |
| `packs/<key>/SKILL.md` | how the pack is meant to be used |
| `packs/<key>/tools.py` | `@tool` functions, typed input/output |
| `packs/<key>/views.toml` | optional: the pages the pack shows in the app, as data ([Add a view](#add-a-view)) |

| Pack | Tools | Needs |
|---|---|---|
| `core` | notes, files, tasks | always on |
| `media` | `media.videos`, `media.pictures`, `media.probe`, `media.transcode`, `media.thumbnail`; pages Videos, Pictures | ffmpeg, ffprobe |
| `research` | `research.fetch` + `research_ai` summary → insight | network |

| Install path | Detail |
|---|---|
| Suggest | facet `capabilities`, field `pack.<key>` (derived), from two kinds of evidence only: what was dropped that the pack's tools take (`works_on` in `pack.toml`: file kinds, or `links`; `packs.match_files`) and the person's own words matching `capabilities`. The reason names the evidence ("From your files: 5 videos. You mentioned "clips"."). Documents or sheets alone suggest nothing |
| Install | Settings, Packs, **Install** on the pack's row (or `POST /api/packs/<key>/install` signed in to the workspace) |
| Confirm | `on_confirm('capabilities')` hook installs the pack |
| Status | system deps checked with `shutil.which` |
| Source | local and vetted only; no remote registry |

## Add a view

A pack can show a page in the app without writing interface code or styles: `views.toml`
names the pack's own tools and fields, and the app draws the page from its few parts
(`web/src/kit/`: sections of rows; a row opens to show more and has at most one verb; a
section has at most one control). The page is at `/v/<pack>/<view>` and in the sidebar for
workspaces that installed the pack.

Nothing needs restarting. A new or edited `pack.toml`, `tools.py` or `views.toml` is picked
up the next time the app is asked for views or tools (the sidebar, opening a page, `/api/tools`,
a tool call): that pack's `tools.py` is loaded again, a tool it registers again replaces the
old one, a tool gone from the file goes away. A new pack folder is found the same way. Only
`packs/<key>/tools.py` itself runs (a link out of the folder is refused), and every tool in it
must say `pack="<key>"`.

| Rule | Detail |
|---|---|
| File | `views.toml` beside `pack.toml`: same format, optional; `pack.toml` stays the metadata the suggestion heuristic reads |
| Installed | a page shows only in a workspace that installed its pack: Settings, Packs, **Install** (`core` is always on) |
| Reading | each section names one of the pack's **read** tools; it runs through `tools.call` as the person looking (audited) every time the page opens |
| Rows | `rows` is a list field of that tool's output; `title`, up to three `facts`, `details`, and one of `text` / `video` / `image` are fields of its items. Format facts in the tool ("1080p", "3.0s"): the page shows values as they come |
| Verbs | `[view.section.verb]` on each row, `[view.section.control]` on the section; `tool` is one of the pack's tools; `from_row` maps tool input fields to row fields, `input` fixes or prefills values, `ask` lists input fields asked in a short form (text, numbers, a few named choices, yes/no) |
| Effects | a read or write verb runs as the person who pressed it; send/spend/delete/publish never runs from a page: it becomes a task at the run gate and waits in Needs you, unless a confirmed prior covers that exact tool |
| Checked | each view on its own, against the tools' typed models: unknown keys, another pack's tool, a section tool that is not read-only, a field the output or input does not have, a required input nobody gives. A view that fails hides only itself; the pack's other views stay |
| Marks | `mark` is one of `home`, `folder`, `globe`, `camera`, `message`, `bell`, `bot`, `lightbulb`, `clock`, `calendar`, `key`, `lock`, `eye`, `upload`, `download`, `send`, `star`, `rocket`, `money`, `music`, `bug`, `book`, `bookmark`, `briefcase`, `cube`, `puzzle`, `mail`, `map`, `megaphone`, `palette`, `laptop`, `headphones`, `building`, `receipt`, `trophy`, `bolt`, `pin`, `clapperboard`, `mic`, `search`, `person`, `people`, `gear`, `shield`, `flag`, `question`, `warning`, `blocker`, `badge`, `list`, `chart`, `plug`, `sliders`, `sparkle`, `inbox`, `file`, `video`, `image`, `wrench`, `terminal`, `server`, `cloud`, `branch`, `hourglass`, `thumbsup`, `undo`. The list lives in `web/src/components/glass/own/index.ts` (`OWN`); an unknown name draws a plain cube |

### When a view does not show

The reason is one sentence: what is wrong, then where.

| Where to read it | What it says |
|---|---|
| `/v/<pack>/<view>` in the app (an owner) | the reason, in place of the page |
| `GET /api/views` (an owner) | `failed: [{pack, key, reason}]` next to `views`; `key` is null when the whole file or the pack's `tools.py` / `pack.toml` does not load |
| `GET /api/views/<pack>/<view>` (an owner) | 404, `detail` is the reason |
| the API log | `pack view not shown: <reason>` |

```text
No tool named 'media.pictures' (media/views.toml view 'pictures' section 'all').
Rows of 'media.pictures' have no field 'headline' (media/views.toml view 'pictures' section 'all').
media/tools.py does not load (line 12): NameError: name 'Picture' is not defined.
Media is not installed in this workspace. Install it in Settings, Packs.
```

A `tools.py` that does not load keeps the tools it last loaded, so the pack's other pages keep
working; fix the file and open the page again.

### Worked example: the media pack's Videos page

1. A read tool that returns a list, with display-ready strings (`packs/media/tools.py`):

```python
class VideosIn(BaseModel):
    limit: int = Field(default=60, ge=1, le=200)


class Video(BaseModel):
    name: str
    project: str = Field(title="Project")
    height: str = Field(title="Height")   # "1080p"
    length: str = Field(title="Length")   # "3.0s"
    frame: str = Field(title="Frame")     # "1920×1080"
    size: str = Field(title="Size")
    codec: str = Field(title="Codec")
    made: str = Field(title="From")       # "Made here" / "Yours"
    path: str = Field(title="Path")       # what media.transcode takes as input
    url: str                              # /api/artifacts/<id>/download


class VideosOut(BaseModel):
    items: list[Video]


@tool(name="media.videos", description="List this workspace's videos, newest first.",
      effect="read", pack="media")
def videos(inp: VideosIn, *, conn: db.TenantConn) -> VideosOut:
    require_enabled(conn, "media", "media.videos")
    ...  # SELECT the tenant's video artifacts (RLS scopes them), build Video rows
```

The `title=` of each field is its label in the opened row.

2. Add it to `tools` in `packs/media/pack.toml`.

3. Write `packs/media/views.toml`:

```toml
[[view]]
key = "videos"            # the page is /v/media/videos
name = "Videos"
mark = "video"

  [[view.section]]
  key = "all"
  name = "Newest first"
  read = "media.videos"
  rows = "items"
  title = "name"
  facts = ["project", "height", "length"]
  details = ["frame", "size", "codec", "made"]
  video = "url"

    [view.section.verb]
    label = "Resize"
    tool = "media.transcode"
    from_row = { input = "path" }
    input = { height = 720 }
    ask = ["height", "format"]
```

A section control (`[view.section.control]`) is a verb without `from_row`: everything it
takes is fixed in `input` or asked in `ask`. What a verb returns is not shown; the page reads
again after it, so make its effect appear in the read tool's rows.

4. Check it without the app:
   `uv run python -c "from backend.packs import views as v; print([x.key for x in v.views_of('media')], [f.reason for f in v.failures_of('media')])"`
   prints the views that show and the reason for each that does not. In the app: install the
   pack in the workspace (Settings, Packs, **Install**), then open `/v/media/videos`; it is in the
   sidebar too.

5. Test through the API like `tests/integration/test_pack_views.py`: the page lists only for a
   workspace that installed the pack; opening it writes a `tool_call_log` row for the read
   tool; a verb's row names the person; a send/spend/delete/publish verb leaves a pending
   run-gate proposal and runs only after a person accepts it.
