# Privacy

This plugin sends the data you give it to Rendobar, and to no one else. It does not log, store or forward anything itself.

## What leaves your Dify workspace

| Data | Sent to | Why |
| --- | --- | --- |
| Your Rendobar API key, as a bearer token | `api.rendobar.com` | Authenticates every request |
| The timeline JSON, FFmpeg command or settings you pass to a tool, and job IDs you look up | `api.rendobar.com` | Creates and reads your jobs |
| Files you pass to a tool, when Dify holds them (an upload, or a Dify file URL) | `*.r2.cloudflarestorage.com` (Rendobar's storage, through a one-time upload URL that `api.rendobar.com` hands out) | The Rendobar runner needs the file. It is kept for 24 hours, then deleted |
| Public file URLs you pass | `api.rendobar.com`, which fetches them when the job runs | The runner reads the file |
| A `User-Agent` naming this plugin's SDK and the app tag `dify` | `api.rendobar.com` | Tells Rendobar which integration made the request |

When a tool returns a result as a Dify file, the plugin downloads it from the URL Rendobar gives back (`api.rendobar.com` or `cdn.rendobar.com`) and hands the bytes to Dify.

## What the plugin keeps

Nothing. The API key lives in Dify's credential store. Temporary copies of input files exist on the plugin's disk only while a tool runs and are deleted when it ends. Error messages shown in Dify never include your API key or signed file URLs.

## What Rendobar does with it

Rendobar processes your files and parameters to run your jobs, stores outputs for a limited time, and bills the account that owns the API key. Its handling of data is described in its privacy policy: https://rendobar.com/privacy
