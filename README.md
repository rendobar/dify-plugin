# Rendobar for Dify

<p align="center"><img src="_assets/icon.png" alt="Rendobar" width="96"></p>

Render videos, run FFmpeg, add captions, compress and probe media from a Dify workflow, chatflow or agent. Rendobar runs the work on hosted runners, so there is nothing to install on the plugin host. Files go in as Dify files and come back as Dify files.

- Source: https://github.com/rendobar/dify-plugin (MIT)
- Docs: https://rendobar.com/docs/automation/dify
- API key: https://app.rendobar.com
- Privacy: [PRIVACY.md](PRIVACY.md)

## Setup

1. Create an account at [app.rendobar.com](https://app.rendobar.com) and make an API key under **API keys**. It starts with `rb_`.
2. In Dify, open **Plugins**, install **Rendobar**, then paste the key under **Authorize**. Dify checks it with one read of your account before saving.

## Tools

| Tool | What it does |
| --- | --- |
| **Render Video** | Renders a video from a JSON timeline: tracks, clips, text, shapes, transitions, audio. Use `file:1`, `file:2` as a clip `src` to put Dify files on the timeline. |
| **Run FFmpeg** | Runs an FFmpeg command on a hosted runner. Dify files arrive as `input_1.<ext>`, `input_2.<ext>`. |
| **Add Captions** | Burns captions into a video: classic subtitles in any language (auto-transcribed or from an SRT or VTT file), or animated English captions from a preset. |
| **Compress Video** | Shrinks a video, image or audio file to a quality preset or a size in MB. |
| **Probe Media** | Returns codec, resolution, frame rate, duration and streams. |
| **Get Job** | Looks up a job by id, optionally waiting for it. |
| **Validate Timeline** | Checks a timeline for free and returns the per-minute price. Nothing is rendered or billed. |

Every tool that runs a job returns JSON, a text line and these variables: `job_id`, `status`, `type`, `url`, `cost`. Probe Media also returns `data`.

## Files in and out

- **In.** Give a tool a Dify file or a public https URL. A public URL is passed to Rendobar as it is. A file Dify holds (an upload, or the output of an earlier node) is read through Dify's file URL and uploaded to Rendobar, because Dify's own file URLs are signed, expire after five minutes and are often on an address Rendobar cannot reach. The plugin stages up to 100 MB per file.
- **Out.** With **Return the result as a Dify file** on, the finished file is added to the node's files with its MIME type, so the next node can use it. Results above 25 MB come back as a URL only. The `url` expires about an hour after the job ends.

On a self-hosted Dify, `FILES_URL` and `INTERNAL_FILES_URL` must be reachable from the plugin container, as for any plugin that reads files.

## Waiting, and what "running" means

A tool waits up to **Wait up to (seconds)**: 240 by default, 280 at most. If the job is still going, the tool returns `status: "running"` and the `job_id`, with no error and nothing cancelled. Add a Delay node and call **Get Job** with that `job_id`.

A job that fails is a tool error, so Dify's error branch runs. The message carries the error code and request id, never your API key or a signed URL.

Dify's node retry runs the tool again, which starts a new job. Set **Idempotency key** (an order id, say) and a repeat with the same key and inputs returns the first job and bills once.

## Run FFmpeg: read this first

Run FFmpeg sends a command you or an agent wrote to a hosted runner. It cannot touch your Dify host or your Dify files beyond the ones you pass in. It is still arbitrary FFmpeg, so:

- Limit its cost with **Stop the job after (seconds)** (default 600).
- Check what an agent may send before you give it this tool. Prefer Render Video, Add Captions or Compress Video when one of them does the job.

## Pricing

Taken from Rendobar's price list, which is the source of truth: https://rendobar.com/pricing

- **Render Video** is $0.06 per minute of finished video, billed by the second, with a 15-second minimum.
- Every other job bills the compute it used, with a $0.01 minimum per job that runs.
- A new account gets $5 of free credit.
- Validate Timeline is free.

## Limits

- Wait up to 280 seconds per call. Longer jobs finish anyway and are read with Get Job.
- 100 MB per input file staged through the plugin.
- Files returned to Dify up to 25 MB. Dify caps what a plugin can send back (30 MB on older versions, 50 MB by default now), and this stays under both.

## Develop

```bash
uv venv --python 3.12 && uv pip install -r requirements.txt pytest
python -m pytest
dify plugin package .          # builds rendobar.difypkg
```

`rendobar_api.py` holds the Rendobar logic and imports nothing from Dify, so its tests run alone. The tools in `tools/` read Dify parameters and yield messages. Scripts and tests can point the module at another API host with `RENDOBAR_API_URL`. A running Dify does not pass its own environment to plugin processes, so that variable has no effect inside Dify.
