"""Tests for rendobar_api: no Dify imports, no network beyond a local server."""

import hashlib
import http.server
import threading
from types import SimpleNamespace

import httpx
import pytest
from rendobar import BadRequestError, JobCancelled, JobComplete, JobFailed, JobRunning, UntypedJob, WaitTimeoutError

import rendobar_api as api


# ---- reachable_url -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://cdn.example.com/video.mp4", True),
        ("https://cdn.example.com/video.mp4?X-Amz-Signature=abc", True),
        ("http://cdn.example.com/video.mp4", False),
        ("https://localhost/video.mp4", False),
        ("https://api/video.mp4", False),
        ("https://10.0.0.5/video.mp4", False),
        ("https://192.168.1.10/video.mp4", False),
        ("https://8.8.8.8/video.mp4", True),
        ("https://dify.internal/video.mp4", False),
        ("https://nas.lan/video.mp4", False),
        ("https://media.home.arpa/video.mp4", False),
        ("https://box.localdomain/video.mp4", False),
        ("https://share.corp/video.mp4", False),
        ("https://localhost./video.mp4", False),
        ("https://my-lan.io/video.mp4", True),
        ("http://api:5001/files/abc/file-preview?timestamp=1&nonce=2&sign=3", False),
        ("https://upload.dify.ai/files/abc/file-preview?timestamp=1&nonce=2&sign=3", False),
        ("https://self-hosted.example.com/files/tools/abc.mp4?timestamp=1&nonce=2&sign=3", False),
        ("https://self-hosted.example.com/files/abc/file-preview", False),
        ("not a url", False),
        ("", False),
    ],
)
def test_reachable_url(url, expected):
    assert api.reachable_url(url) is expected


# ---- errors never carry secrets ----------------------------------------------------------------------------


def test_scrub_drops_query_strings_and_keys():
    text = "fetch https://x.r2.cloudflarestorage.com/b/k?X-Amz-Signature=deadbeef&X-Amz-Credential=abc failed with key rb_live_abcdef123456"
    out = api.scrub(text)
    assert "deadbeef" not in out and "X-Amz" not in out and "abcdef123456" not in out
    assert "https://x.r2.cloudflarestorage.com/b/k" in out


def test_describe_error_keeps_code_and_request_id_and_hides_signatures():
    err = BadRequestError(
        "Input https://api.example.com/f.mp4?sign=SECRET could not be read (request req_1)",
        code="INPUT_FETCH_FAILED",
        status_code=400,
        request_id="req_1",
    )
    out = api.describe_error(err)
    assert "SECRET" not in out and "sign=" not in out
    assert "req_1" in out


def test_describe_error_for_network_and_unknown_errors():
    import httpx

    assert api.describe_error(httpx.ConnectError("boom https://a/b?sign=SECRET")) == "Network error: ConnectError"
    assert "SECRET" not in api.describe_error(ValueError("bad https://a/b?sign=SECRET"))


# ---- wait budget -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value, expected",
    [(None, 240.0), ("", 240.0), (0, 0.0), ("30", 30.0), (240, 240.0), (999, 280.0), (-5, 0.0)],
)
def test_clamp_wait(value, expected):
    assert api.clamp_wait(value) == expected


def test_clamp_wait_rejects_text():
    with pytest.raises(api.PluginError):
        api.clamp_wait("soon")


def test_budget_counts_down():
    budget = api.Budget(10, started=0.0)
    assert budget.wait_left() < 0  # monotonic clock is far past 10 s from start 0
    fresh = api.Budget(10)
    assert 9 < fresh.wait_left() <= 10
    assert fresh.hard_left() > 280


# ---- timeline ----------------------------------------------------------------------------------------------


def test_compose_params_substitutes_file_references():
    timeline = '{"timeline": {"tracks": [{"clips": [{"asset": {"type": "video", "src": "file:1"}}, {"asset": {"type": "image", "src": "file:2"}}, {"asset": {"type": "text", "text": "file:10 stays"}}]}]}}'
    params = api.compose_params(timeline, ["asset://a1", "https://x.com/b.png"])
    clips = params["timeline"]["tracks"][0]["clips"]
    assert clips[0]["asset"]["src"] == "asset://a1"
    assert clips[1]["asset"]["src"] == "https://x.com/b.png"
    assert clips[2]["asset"]["text"] == "file:10 stays"


def test_compose_params_unwraps_params_and_refuses_missing_files():
    assert api.compose_params({"params": {"timeline": {}}}, []) == {"timeline": {}}
    with pytest.raises(api.PluginError, match="file:3"):
        api.compose_params('{"timeline": {"src": "file:3"}}', ["asset://a"])


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", ""])
def test_compose_params_refuses_bad_json(text):
    with pytest.raises(api.PluginError):
        api.compose_params(text, [])


# ---- job builders ------------------------------------------------------------------------------------------


def _file(name="clip.mp4", url="https://cdn.example.com/clip.mp4", size=10):
    return SimpleNamespace(url=url, filename=name, mime_type="video/mp4", size=size, extension=".mp4")


def test_ffmpeg_job_names_files_input_n():
    files = [_file("My Holiday Clip.MOV"), _file("voice.wav")]
    job = api.ffmpeg_job("ffmpeg -i input_1.mov -i input_2.wav out.mp4", ["asset://a", "asset://b"], files, 120)
    assert job.type == "ffmpeg"
    assert dict(job.inputs) == {"input_1.mov": "asset://a", "input_2.wav": "asset://b"}
    assert job.params == {"command": "ffmpeg -i input_1.mov -i input_2.wav out.mp4", "timeout": 120}


def test_ffmpeg_job_refuses_empty_command():
    with pytest.raises(api.PluginError):
        api.ffmpeg_job("  ", [], [])


def test_captions_job_classic_and_animated():
    classic = api.captions_job("asset://v", animated=False, subtitles="https://x.com/a.srt", language="es", preset="neon", position="top", font_size="64")
    assert classic.type == "caption.burn"
    assert dict(classic.inputs) == {"source": "asset://v", "subtitles": "https://x.com/a.srt"}
    assert classic.params == {"language": "es", "position": "top", "fontSize": 64}
    animated = api.captions_job("asset://v", animated=True, subtitles=None, language="es", preset="neon", position="top", font_size=None)
    assert animated.type == "captions.animate"
    assert animated.params == {"preset": "neon"}


def test_compress_job_size_target_wins_over_quality():
    job = api.compress_job("asset://v", target="efficient", target_size_mb="8", max_resolution="720p")
    assert job.type == "compress.target"
    assert job.params == {"for": "web", "target": {"maxBytes": 8 * 1024 * 1024}, "maxResolution": "720p"}
    assert api.compress_job("asset://v", target="balanced", target_size_mb=None, max_resolution="none").params == {"for": "web", "target": "balanced"}
    with pytest.raises(api.PluginError):
        api.compress_job("asset://v", target=None, target_size_mb=0, max_resolution=None)


def test_probe_job_uses_the_reference_as_command():
    assert api.probe_job("asset://v").params == {"command": "asset://v"}


def test_split_urls_and_media_url_check():
    assert api.split_urls("https://a.com/1.mp4, https://b.com/2.mp4\nhttps://c.com/3.mp4") == [
        "https://a.com/1.mp4",
        "https://b.com/2.mp4",
        "https://c.com/3.mp4",
    ]
    with pytest.raises(api.PluginError):
        api.stage_inputs(None, [], ["ftp://x.com/a.mp4"], api.Budget(10))  # type: ignore[arg-type]


# ---- staging input files -----------------------------------------------------------------------------------


class _Served:
    """A local HTTP server for one blob, standing in for Dify's internal files URL."""

    def __init__(self, payload: bytes):
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.hits += 1
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.hits = 0
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/files/abc/file-preview?timestamp=1&nonce=2&sign=3"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class _FakeUploads:
    def __init__(self):
        self.calls = []

    def create(self, path, **kwargs):
        with open(path, "rb") as handle:
            self.calls.append({"bytes": handle.read(), "path": path, **kwargs})
        return SimpleNamespace(id="asset_42")


def test_reachable_file_is_passed_through_without_any_download():
    uploads = _FakeUploads()
    client = SimpleNamespace(uploads=uploads)
    ref = api.stage_file(client, _file(url="https://cdn.example.com/clip.mp4"), api.Budget(30))
    assert ref == "https://cdn.example.com/clip.mp4" and uploads.calls == []


def test_dify_signed_file_is_streamed_and_uploaded_with_a_checksum():
    payload = b"x" * 3_000_000
    served = _Served(payload)
    uploads = _FakeUploads()
    try:
        ref = api.stage_file(SimpleNamespace(uploads=uploads), _file("holiday.mp4", served.url, size=len(payload)), api.Budget(30))
    finally:
        served.close()
    assert ref == "asset://asset_42"
    call = uploads.calls[0]
    assert call["bytes"] == payload
    assert call["checksum"] == hashlib.sha256(payload).hexdigest()
    assert call["filename"] == "holiday.mp4" and call["content_type"] == "video/mp4"
    import os

    assert not os.path.exists(call["path"])  # the temp file is gone


def test_oversize_file_is_refused_by_declared_size_and_by_streamed_size(monkeypatch):
    uploads = _FakeUploads()
    big = _file(url="http://api:5001/files/a/file-preview?timestamp=1&nonce=2&sign=3", size=api.INPUT_MAX_BYTES + 1)
    with pytest.raises(api.PluginError, match="MB"):
        api.stage_file(SimpleNamespace(uploads=uploads), big, api.Budget(30))
    monkeypatch.setattr(api, "INPUT_MAX_BYTES", 1000)
    served = _Served(b"y" * 5000)
    try:
        with pytest.raises(api.PluginError, match="larger than"):
            api.stage_file(SimpleNamespace(uploads=uploads), _file(url=served.url, size=None), api.Budget(30))
    finally:
        served.close()
    assert uploads.calls == []


def test_unreadable_dify_url_gets_an_actionable_error():
    uploads = _FakeUploads()
    with pytest.raises(api.PluginError, match="FILES_URL"):
        api.stage_file(SimpleNamespace(uploads=uploads), _file(url="http://127.0.0.1:9/files/a/file-preview?timestamp=1&nonce=2&sign=3", size=None), api.Budget(30))


# ---- outcomes ----------------------------------------------------------------------------------------------


def _complete(size=1000):
    from rendobar._generated.types.job_output import JobOutput
    from rendobar import OutputFile

    file = OutputFile.model_construct(url="https://api.rendobar.com/dl/job_1?token=T&exp=1", path="out.mp4", type="video", size=size)
    output = JobOutput.model_construct(files=[file], data=None, file=file, expires_at=123)
    cost = SimpleNamespace(formatted="$0.0021")
    return JobComplete.model_construct(id="job_1", type="ffmpeg", output=output, cost=cost)


def test_complete_job_outcome_and_dict():
    outcome = api.outcome_of(_complete())
    assert outcome.status == "complete" and outcome.url.startswith("https://api.rendobar.com/dl/")
    data = outcome.as_dict()
    assert data["job_id"] == "job_1" and data["cost"] == "$0.0021" and data["files"][0]["name"] == "out.mp4"
    assert "error" not in data and "poll_hint" not in data


def test_failed_job_is_an_error_and_cancelled_too():
    failed = JobFailed.model_construct(id="job_2", type="ffmpeg", error=SimpleNamespace(code="FFMPEG_FAILED", message="exit 1 at https://x/y?sign=SECRET"), cost=None)
    outcome = api.outcome_of(failed)
    assert outcome.status == "failed"
    with pytest.raises(api.PluginError) as raised:
        api.raise_if_failed(outcome)
    assert "job_2" in str(raised.value) and "FFMPEG_FAILED" in str(raised.value) and "SECRET" not in str(raised.value)
    cancelled = api.outcome_of(JobCancelled.model_construct(id="job_3", type="ffmpeg", error=None, cost=None))
    assert cancelled.status == "cancelled"


class _Jobs:
    def __init__(self, waits):
        self.waits = waits
        self.created = []

    def create(self, job, **kwargs):
        self.created.append((job, kwargs))
        return SimpleNamespace(id="job_9")

    def wait(self, job_id, **kwargs):
        self.timeout = kwargs["timeout"]
        result = self.waits
        if isinstance(result, Exception):
            raise result
        return result

    def get(self, job_id):
        return JobRunning.model_construct(id=job_id, type="ffmpeg")


def test_wait_timeout_returns_running_with_the_job_id_and_no_error():
    running = JobRunning.model_construct(id="job_9", type="ffmpeg")
    jobs = _Jobs(WaitTimeoutError("job_9", "running", 5.0, running))
    outcome = api.run_job(SimpleNamespace(jobs=jobs), UntypedJob("ffmpeg", {"command": "x"}), api.Budget(5), idempotency_key="order-7")
    assert outcome.status == "running" and outcome.job_id == "job_9"
    assert outcome.as_dict()["poll_hint"]
    assert jobs.created[0][1]["idempotency_key"] == "order-7"
    api.raise_if_failed(outcome)  # running is not an error


def test_wait_uses_the_remaining_budget_and_skips_waiting_when_it_is_spent():
    jobs = _Jobs(_complete())
    api.run_job(SimpleNamespace(jobs=jobs), UntypedJob("ffmpeg"), api.Budget(100))
    assert 95 < jobs.timeout <= 100
    spent = api.Budget(0)
    assert api.wait_job(SimpleNamespace(jobs=jobs), "job_9", spent).status == "running"


def test_blank_idempotency_key_is_not_sent():
    jobs = _Jobs(_complete())
    api.run_job(SimpleNamespace(jobs=jobs), UntypedJob("ffmpeg"), api.Budget(10), idempotency_key="")
    assert jobs.created[0][1]["idempotency_key"] is None


# ---- result file -------------------------------------------------------------------------------------------


def test_fetch_result_returns_bytes_and_skips_big_or_late_files():
    served = _Served(b"RESULT")
    try:
        outcome = api.outcome_of(_complete(size=6))
        outcome.files[0]["url"] = served.url
        assert api.fetch_result(outcome, api.Budget(30)) == (b"RESULT", "video/mp4", "out.mp4")
        big = api.outcome_of(_complete(size=api.RETURN_FILE_MAX_BYTES + 1))
        big.files[0]["url"] = served.url
        hits = served.hits
        assert api.fetch_result(big, api.Budget(30)) is None and served.hits == hits  # refused before any download
        late = api.Budget(30, started=api.time.monotonic() - 290)
        assert api.fetch_result(outcome, late) is None
    finally:
        served.close()
    assert api.fetch_result(api.Outcome("running", "job_1"), api.Budget(30)) is None


# ---- credentials and validation ----------------------------------------------------------------------------


def test_make_client_names_the_plugin_as_the_client():
    header = api.make_client({"api_key": "rb_test_key"})._headers["X-Rendobar-Client"]
    assert header.startswith(f"dify/{api.PLUGIN_VERSION} (python/")
    assert "app/" not in header


def test_make_client_needs_a_key():
    with pytest.raises(api.PluginError):
        api.make_client({"api_key": "  "})


def test_base_url_can_be_pointed_at_staging(monkeypatch):
    monkeypatch.setenv("RENDOBAR_API_URL", "https://api-staging.rendobar.com/")
    assert api.base_url() == "https://api-staging.rendobar.com"
    monkeypatch.delenv("RENDOBAR_API_URL")
    assert api.base_url() == "https://api.rendobar.com"


def test_validate_credentials_makes_one_account_read(monkeypatch):
    calls = []

    class Client:
        account = SimpleNamespace(capabilities=lambda: calls.append("GET /account"))

        def close(self):
            calls.append("close")

    monkeypatch.setattr(api, "make_client", lambda credentials: Client())
    api.validate_credentials({"api_key": "rb_x"})
    assert calls == ["GET /account", "close"]


def test_validate_credentials_reports_a_rejected_key_without_the_key(monkeypatch):
    from rendobar import AuthenticationError

    class Client:
        account = SimpleNamespace(capabilities=lambda: (_ for _ in ()).throw(AuthenticationError("API key rejected: rb_live_abcdef123456", code="INVALID_API_KEY", status_code=401)))

        def close(self):
            pass

    monkeypatch.setattr(api, "make_client", lambda credentials: Client())
    with pytest.raises(api.PluginError) as raised:
        api.validate_credentials({"api_key": "rb_live_abcdef123456"})
    assert "abcdef123456" not in str(raised.value) and "INVALID_API_KEY" in str(raised.value)


def test_validate_timeline_returns_price_or_problems():
    price = SimpleNamespace(per_minute_usd=0.06, min_seconds=15)
    good = SimpleNamespace(valid=True, price=price, warnings=[])
    bad = SimpleNamespace(valid=False, problems=[SimpleNamespace(path=("timeline", "tracks"), message="needs a clip", upgrade_to=None)])
    seen = []

    def validate(params):
        seen.append(params)
        return good if "ok" in params else bad

    client = SimpleNamespace(compose=SimpleNamespace(validate=validate))
    assert api.validate_timeline(client, '{"ok": 1}', []) == {"valid": True, "price": {"per_minute_usd": 0.06, "min_seconds": 15}, "warnings": []}
    assert api.validate_timeline(client, '{"x": 1}', [])["problems"] == [{"path": "timeline.tracks", "message": "needs a clip", "upgrade_to": None}]


def test_outcome_data_drops_signed_query_strings():
    data = {"format": {"filename": "https://acct.r2.cloudflarestorage.com/b/a.mp4?X-Amz-Signature=abc", "streams": [{"tag": "ok"}]}}
    scrubbed = api._scrub_tree(data)
    assert scrubbed["format"]["filename"] == "https://acct.r2.cloudflarestorage.com/b/a.mp4"
    assert scrubbed["format"]["streams"] == [{"tag": "ok"}]


def test_ffmpeg_job_always_sends_a_capped_timeout():
    assert api.ffmpeg_job("ffmpeg -i a.mp4 b.mp4", [], []).params["timeout"] == 600
    assert api.ffmpeg_job("ffmpeg -i a.mp4 b.mp4", [], [], "").params["timeout"] == 600
    assert api.ffmpeg_job("ffmpeg -i a.mp4 b.mp4", [], [], 999999).params["timeout"] == 3600
    for bad in ("abc", "nan", "inf", -5):
        with pytest.raises(api.PluginError):
            api.ffmpeg_job("ffmpeg -i a.mp4 b.mp4", [], [], bad)


def test_stage_file_reads_only_dify_signed_urls():
    for url in ("http://169.254.169.254/latest/meta-data/", "http://redis:6379/", "https://2130706433/x", "http://api:5001/files/x"):
        with pytest.raises(api.PluginError, match="not one Rendobar can read"):
            api.stage_file(object(), _file(url=url), api.Budget(30))
    with pytest.raises(api.PluginError, match="FILES_URL"):
        api.stage_file(object(), _file(url="/files/abc/file-preview?timestamp=1&nonce=2&sign=3"), api.Budget(30))


def test_media_url_strings_must_be_reachable():
    for url in ("http://api:5001/files/x?timestamp=1&nonce=2&sign=3", "http://example.com/a.mp4", "https://localhost/a.mp4"):
        with pytest.raises(api.PluginError, match="public https"):
            api.stage_inputs(object(), [], [url], api.Budget(30))
    assert api.stage_inputs(object(), [], ["https://cdn.example.com/a.mp4"], api.Budget(30)) == ["https://cdn.example.com/a.mp4"]


def test_extension_ignores_odd_filenames():
    assert api.staged_name(_file(name="Final v2.mp4 (1)"), 1) == "input_1.mp4"
    assert api.staged_name(_file(name="clip."), 1) == "input_1.mp4"


def test_a_connection_error_while_polling_keeps_the_job_id():
    class Jobs:
        def wait(self, *a, **k):
            raise httpx.ConnectError("down")

    outcome = api.wait_job(SimpleNamespace(jobs=Jobs()), "job_1", api.Budget(30))
    assert (outcome.status, outcome.job_id) == ("running", "job_1")
