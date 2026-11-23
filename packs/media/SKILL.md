---
name: media
description: Probe, transcode and thumbnail video with the local ffmpeg/ffprobe. Use when a task mentions resizing, converting, compressing or previewing a video.
---

# Media

Runs the real `ffmpeg` and `ffprobe` installed on the host (system deps; the
Packs screen shows whether they are present).

## Tools

| Tool | Effect | Input | Output |
|---|---|---|---|
| `media.videos` | read | `limit=60` | `items`: each video's `name, project, height, length, frame, size, codec, made, path, url` |
| `media.probe` | read | `input` | `width, height, duration_s, codec, bytes` |
| `media.transcode` | write | `input, height=1080, format=mp4\|webm, crf=28` | `output_path, artifact_id, width, height, duration_s, bytes` |
| `media.thumbnail` | write | `input, at_seconds=0.5` | `output_path, artifact_id` |

`input` is `"sample"` (a bundled 3-second 1280x720 clip) or a path inside the
workspace's files (e.g. a previous `output_path`). Paths outside the workspace
are refused.

## When to use

- "Make a 720p version", "compress for the web", "convert to webm" → `media.transcode`.
- To find a video to work on, list them with `media.videos` (its `path` is the `input`).
- Before choosing settings, check the source with `media.probe`.
- A cover image or preview → `media.thumbnail`.

## How

- Prefer `mp4` (h264) for compatibility; `webm` (vp9) for smaller web files.
- `crf`: 18–23 high quality, 28 default, 32+ small. Do not upscale above the source height unless asked.
- Each output becomes a file artifact and is journalled as a `tool` + `artifact` checkpoint.
- Learned defaults (e.g. a preferred height) arrive as priors on facet `media`, field `transcode.height`.
