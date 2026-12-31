"""Rendobar logic for the Dify plugin, with no Dify imports so it can be tested alone.

The tools in tools/ only read Dify parameters, call this module and yield messages.
"""

from __future__ import annotations

import hashlib
import mimetypes
import ipaddress
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol
from urllib.parse import parse_qs, urlsplit

import httpx
from rendobar import (
    JobCancelled,
    JobComplete,
    JobFailed,
    Rendobar,
    RendobarError,
    UntypedJob,
    WaitTimeoutError,
)

DEFAULT_BASE_URL = "https://api.rendobar.com"
# The version this plugin reports in X-Rendobar-Client. tests/test_package.py fails when it differs from manifest.yaml.
PLUGIN_VERSION = "0.1.0"

# Dify stops a tool call at MAX_REQUEST_TIMEOUT (300 s, set in main.py). The job wait gets the user's
# budget; fetching the result file may use the rest, up to HARD_LIMIT_SECONDS.
DEFAULT_WAIT_SECONDS = 240
MAX_WAIT_SECONDS = 280
DEFAULT_JOB_TIMEOUT_SECONDS = 600
MAX_JOB_TIMEOUT_SECONDS = 3600
HARD_LIMIT_SECONDS = 295

# A Dify file is streamed to disk, never held in memory. Above this size the tool refuses it.
INPUT_MAX_BYTES = 100 * 1024 * 1024
# Dify's API merges returned files under PLUGIN_MAX_FILE_SIZE (30 MB before 1.x, 50 MB by default now).
# Above this the tool returns the download URL only.
RETURN_FILE_MAX_BYTES = 25 * 1024 * 1024

_URL = re.compile(r"https?://[^\s\"'<>]+")
_KEY = re.compile(r"rb_[A-Za-z0-9_-]{6,}")


class PluginError(Exception):
    """An error whose message is safe to show a user: no key, no signed URL."""


class DifyFile(Protocol):
    url: str
    filename: str | None
    mime_type: str | None
    size: int | None


def base_url() -> str:
    """The API host. RENDOBAR_API_URL points scripts and tests at another host. Dify does not pass its environment to plugins."""
    return os.environ.get("RENDOBAR_API_URL", DEFAULT_BASE_URL).rstrip("/")


def make_client(credentials: Mapping[str, Any]) -> Rendobar:
    key = str(credentials.get("api_key") or "").strip()
    if not key:
        raise PluginError("Add your Rendobar API key to the plugin credentials.")
    return Rendobar(key, base_url=base_url(), client=f"dify/{PLUGIN_VERSION}", timeout=30.0)


def scrub(text: str) -> str:
    """Drop query strings and API keys from text. Presigned and Dify-signed URLs carry signatures there."""
    text = _URL.sub(lambda m: m.group(0).split("?", 1)[0], text)
    return _KEY.sub("rb_***", text)


def describe_error(err: BaseException) -> str:
    """One safe line for an error: the code, the message and the request id. Never the URL or key."""
    if isinstance(err, PluginError):
        return str(err)
    if isinstance(err, RendobarError):
        # str(err) already holds the code, the message and the request id.
        text = scrub(str(err))
        for problem in list(getattr(err, "problems", None) or [])[:5]:
            path = ".".join(str(p) for p in getattr(problem, "path", ()))
            text += f"; {path}: {scrub(str(problem.message))}" if path else f"; {scrub(str(problem.message))}"
        return text
    if isinstance(err, httpx.HTTPError):
        return f"Network error: {type(err).__name__}"
    return f"{type(err).__name__}: {scrub(str(err))}"


def validate_credentials(credentials: Mapping[str, Any]) -> None:
    """One cheap authenticated read of the account (the capabilities call). A wrong key answers 401."""
    client = make_client(credentials)
    try:
        client.account.capabilities()
    except RendobarError as err:
        raise PluginError(describe_error(err)) from err
    finally:
        client.close()


# ---- time budget -------------------------------------------------------------------------------------------


@dataclass
class Budget:
    """One clock for the whole tool call: staging inputs, waiting and fetching the result all count."""

    wait_seconds: float
    started: float = field(default_factory=time.monotonic)

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def wait_left(self) -> float:
        return self.wait_seconds - self.elapsed()

    def hard_left(self) -> float:
        return HARD_LIMIT_SECONDS - self.elapsed()


def clamp_wait(value: object) -> float:
    """The user's wait in seconds: 240 when unset, never above 280, never negative."""
    if value is None or value == "":
        return float(DEFAULT_WAIT_SECONDS)
    try:
        seconds = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as err:
        raise PluginError("Wait (seconds) must be a number.") from err
    return max(0.0, min(seconds, float(MAX_WAIT_SECONDS)))


# ---- input files -------------------------------------------------------------------------------------------


# Names only a private network resolves (RFC 6762 appendix G, RFC 8375). The API refuses them at submit.
PRIVATE_SUFFIXES = (
    ".local", ".internal", ".localhost", ".lan", ".home", ".corp", ".private", ".intranet", ".localdomain",
    ".home.arpa",
)


def reachable_url(url: str) -> bool:
    """True when Rendobar can fetch this URL itself, so the file need not pass through the plugin.

    Dify hands a plugin an uploaded file as a signed `/files/...` URL on its own host, which self-hosted
    installs keep on an internal address (`http://api:5001`), and which expires after 5 minutes. Rendobar
    cannot fetch a one-label host such as `api`, a private network name (`.lan`, `.home.arpa` and the like)
    or a private IP, so the plugin passes the bytes instead of such a URL.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme != "https" or not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host or host == "localhost" or host.endswith(PRIVATE_SUFFIXES):
            return False
    else:
        if not address.is_global:
            return False
    query = parse_qs(parts.query)
    if {"timestamp", "nonce", "sign"} <= set(query):
        return False
    return not parts.path.startswith("/files/")


def dify_signed(url: str) -> bool:
    """A Dify file URL: a `/files/...` path carrying the timestamp, nonce and sign that Dify adds."""
    parts = urlsplit(url)
    return parts.path.startswith("/files/") and {"timestamp", "nonce", "sign"} <= set(parse_qs(parts.query))


def _extension(file: DifyFile) -> str:
    """The file's extension when it is plain letters and digits, else `bin`."""
    candidates = [(file.filename or "").rsplit(".", 1)[1] if "." in (file.filename or "") else "", getattr(file, "extension", None) or ""]
    for candidate in candidates:
        ext = candidate.lstrip(".").lower()
        if re.fullmatch(r"[a-z0-9]{1,8}", ext):
            return ext
    return "bin"


def staged_name(file: DifyFile, index: int) -> str:
    """The name a file gets inside a job: input_1.mp4, input_2.png. Dify's own names can hold spaces or be random."""
    return f"input_{index}.{_extension(file) or 'bin'}"


def fetch_to_disk(url: str, budget: Budget) -> tuple[str, int, str]:
    """Stream a file to a temp path and return (path, size, sha256). The caller deletes the file."""
    max_bytes = INPUT_MAX_BYTES
    digest = hashlib.sha256()
    size = 0
    handle, path = tempfile.mkstemp(prefix="rendobar-dify-")
    try:
        with os.fdopen(handle, "wb") as out, httpx.stream("GET", url, follow_redirects=False, timeout=30.0) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise PluginError(f"The file is larger than {max_bytes // (1024 * 1024)} MB, the most this plugin stages.")
                if budget.hard_left() <= 0:
                    raise PluginError("Ran out of time reading the input file from Dify.")
                digest.update(chunk)
                out.write(chunk)
    except BaseException:
        os.unlink(path)
        raise
    return path, size, digest.hexdigest()


def stage_file(client: Rendobar, file: DifyFile, budget: Budget) -> str:
    """The reference a job reads this file by: its own https URL, or `asset://<id>` after an upload."""
    if reachable_url(file.url):
        return file.url
    if file.size is not None and file.size > INPUT_MAX_BYTES:
        raise PluginError(f"{file.filename or 'The file'} is {file.size // (1024 * 1024)} MB. The plugin stages up to {INPUT_MAX_BYTES // (1024 * 1024)} MB.")
    parts = urlsplit(file.url)
    if not parts.hostname:
        raise PluginError("Dify gave the plugin a file address with no host. On a self-hosted Dify, set FILES_URL and INTERNAL_FILES_URL.")
    if not dify_signed(file.url):
        # Only Dify's own signed file URLs are read here. Any other address is fetched by Rendobar or not at all,
        # so a workflow user cannot make the plugin container request an internal host.
        raise PluginError("This file's address is not one Rendobar can read. Use a public https URL, or a file that Dify holds.")
    try:
        path, _size, sha = fetch_to_disk(file.url, budget)
    except httpx.HTTPError as err:
        raise PluginError(
            "Could not read the file from Dify. On a self-hosted Dify, check that FILES_URL / INTERNAL_FILES_URL are reachable "
            f"from the plugin container ({type(err).__name__})."
        ) from err
    if budget.hard_left() < 40:
        os.unlink(path)
        raise PluginError("Not enough time is left in this call to upload the file. Use a smaller file or start the step earlier.")
    try:
        # The checksum makes a repeat upload of the same bytes return the same asset, so an idempotency key still matches.
        asset = client.uploads.create(
            path,
            filename=file.filename or f"upload.{_extension(file)}",
            content_type=file.mime_type or None,
            checksum=sha,
        )
    finally:
        os.unlink(path)
    return f"asset://{asset.id}"


def stage_inputs(client: Rendobar, files: list[DifyFile], urls: list[str], budget: Budget) -> list[str]:
    """References for every file and URL the user gave, files first."""
    refs = [stage_file(client, f, budget) for f in files]
    for url in urls:
        if not reachable_url(url):
            raise PluginError("A media URL must be a public https address that Rendobar can reach. For a file Dify holds, use the file input.")
        refs.append(url)
    return refs


def split_urls(text: object) -> list[str]:
    """URLs from a form field: one per line or comma separated."""
    return [u for u in re.split(r"[\s,]+", str(text or "")) if u]


# ---- timeline ----------------------------------------------------------------------------------------------

_FILE_REF = re.compile(r"^file:(\d+)$")


def parse_json_object(text: object, what: str) -> dict[str, Any]:
    if isinstance(text, dict):
        return text
    try:
        value = json.loads(str(text or ""))
    except json.JSONDecodeError as err:
        raise PluginError(f"{what} is not valid JSON: {err.msg} (line {err.lineno}, column {err.colno}).") from err
    if not isinstance(value, dict):
        raise PluginError(f"{what} must be a JSON object.")
    return value


def substitute_files(node: Any, refs: list[str]) -> Any:
    """Replace the string `file:N` (1-based, in the order of the Files field) with that file's reference."""
    if isinstance(node, str):
        match = _FILE_REF.match(node)
        if match:
            index = int(match.group(1))
            if not 1 <= index <= len(refs):
                raise PluginError(f'"{node}" refers to a file that was not provided. {len(refs)} file(s) were given.')
            return refs[index - 1]
        return node
    if isinstance(node, list):
        return [substitute_files(item, refs) for item in node]
    if isinstance(node, dict):
        return {key: substitute_files(value, refs) for key, value in node.items()}
    return node


def compose_params(timeline: object, refs: list[str]) -> dict[str, Any]:
    """The compose job's params from the user's JSON. A `{"params": {...}}` wrapper is accepted."""
    document = parse_json_object(timeline, "The timeline")
    inner = document.get("params")
    if isinstance(inner, dict) and "timeline" not in document:
        document = inner
    return substitute_files(document, refs)  # type: ignore[no-any-return]


# ---- jobs --------------------------------------------------------------------------------------------------


@dataclass
class Outcome:
    status: str  # complete | failed | cancelled | running
    job_id: str
    job_type: str = ""
    files: list[dict[str, Any]] = field(default_factory=list)
    data: object = None
    cost: str | None = None
    error: dict[str, str] | None = None
    expires_at: int | None = None

    @property
    def url(self) -> str | None:
        return self.files[0]["url"] if self.files else None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"status": self.status, "job_id": self.job_id, "type": self.job_type}
        if self.status == "running":
            out["poll_hint"] = "Still running. Call Get Job with this job_id after a short delay, in a Delay node."
        if self.url:
            out["url"] = self.url
            out["files"] = self.files
        if self.data is not None:
            out["data"] = self.data
        if self.cost:
            out["cost"] = self.cost
        if self.error:
            out["error"] = self.error
        return out


def outcome_of(job: object) -> Outcome:
    job_id = str(getattr(job, "id", ""))
    job_type = str(getattr(job, "type", ""))
    cost = getattr(getattr(job, "cost", None), "formatted", None)
    if isinstance(job, JobComplete):
        output = job.output
        files = [
            {"url": f.url, "name": f.path.rsplit("/", 1)[-1], "type": f.type, "size": f.size}
            for f in (output.files or [])
        ]
        data = output.data if getattr(output, "data", None) is not None else None
        return Outcome("complete", job_id, job_type, files, _scrub_tree(_plain(data)), cost, None, getattr(output, "expires_at", None))
    if isinstance(job, (JobFailed, JobCancelled)):
        err = getattr(job, "error", None)
        error = {"code": str(getattr(err, "code", "CANCELLED")), "message": scrub(str(getattr(err, "message", "The job was cancelled.")))[:800]}
        return Outcome("failed" if isinstance(job, JobFailed) else "cancelled", job_id, job_type, cost=cost, error=error)
    return Outcome("running", job_id, job_type)


def _scrub_tree(value: object) -> object:
    """ffprobe echoes the input URL, signature included; strip it from every string in the result."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, list):
        return [_scrub_tree(v) for v in value]
    if isinstance(value, dict):
        return {k: _scrub_tree(v) for k, v in value.items()}
    return value


def _plain(value: object) -> object:
    """JSON-safe copy of an SDK value (models become dicts)."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", exclude_none=True)  # type: ignore[attr-defined]
    return json.loads(json.dumps(value, default=str)) if value is not None else None


def run_job(
    client: Rendobar,
    job: UntypedJob,
    budget: Budget,
    *,
    idempotency_key: str | None = None,
    label: str | None = None,
) -> Outcome:
    """Submit and wait. A job still running when the wait ends comes back as status `running`, not an error."""
    if budget.hard_left() < 15:
        raise PluginError("Not enough time is left in this call to start the job.")
    key = (idempotency_key or "").strip() or None
    submitted = client.jobs.create(job, idempotency_key=key, label=label or None)
    job_id = str(submitted.id)
    return wait_job(client, job_id, budget)


def wait_job(client: Rendobar, job_id: str, budget: Budget) -> Outcome:
    remaining = budget.wait_left()
    if remaining <= 0:
        return outcome_of(client.jobs.get(job_id))
    try:
        return outcome_of(client.jobs.wait(job_id, timeout=remaining, throw_on_failure=False))
    except WaitTimeoutError:
        return Outcome("running", job_id)
    except (RendobarError, httpx.HTTPError):
        # The job exists and keeps running. Losing the connection while polling must not lose its id.
        return Outcome("running", job_id)


def raise_if_failed(outcome: Outcome) -> None:
    """A failed or cancelled job is a tool error, so the Dify node's error branch runs. Running is not."""
    if outcome.status in ("failed", "cancelled") and outcome.error:
        raise PluginError(f"Job {outcome.job_id} {outcome.status}. {outcome.error['code']}: {outcome.error['message']}")


# ---- result file -------------------------------------------------------------------------------------------


def fetch_result(outcome: Outcome, budget: Budget) -> tuple[bytes, str, str] | None:
    """The first output file as (bytes, mime type, file name), or None to return the URL only."""
    if not outcome.files or budget.hard_left() < 10:
        return None
    first = outcome.files[0]
    if first["size"] > RETURN_FILE_MAX_BYTES:
        return None
    buffer = bytearray()
    try:
        with httpx.stream("GET", first["url"], follow_redirects=True, timeout=min(30.0, budget.hard_left())) as response:
            response.raise_for_status()
            mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if mime in ("", "application/octet-stream", "binary/octet-stream"):
                mime = mimetypes.guess_type(first["name"])[0] or "application/octet-stream"
            for chunk in response.iter_bytes(1024 * 1024):
                buffer.extend(chunk)
                if len(buffer) > RETURN_FILE_MAX_BYTES or budget.hard_left() <= 0:
                    return None
    except httpx.HTTPError:
        return None
    return bytes(buffer), mime, first["name"]


# ---- job builders ------------------------------------------------------------------------------------------


def render_job(timeline: object, refs: list[str]) -> UntypedJob:
    return UntypedJob("compose", compose_params(timeline, refs))


def ffmpeg_job(command: object, refs: list[str], files: list[DifyFile], timeout: object = None) -> UntypedJob:
    text = str(command or "").strip()
    if not text:
        raise PluginError("The FFmpeg command is empty.")
    try:
        seconds = float(str(timeout)) if timeout not in (None, "") else float(DEFAULT_JOB_TIMEOUT_SECONDS)
    except ValueError as err:
        raise PluginError("Stop the job after (seconds) must be a number.") from err
    if not 0 < seconds < float("inf"):
        raise PluginError("Stop the job after (seconds) must be a positive number.")
    # Always sent: a free-form command gets a cap even when the field is cleared.
    params: dict[str, object] = {"command": text, "timeout": int(min(seconds, MAX_JOB_TIMEOUT_SECONDS))}
    inputs = {staged_name(f, i + 1): ref for i, (f, ref) in enumerate(zip(files, refs))}
    # URLs after the files are written into the command by the user, so only files go in the inputs map.
    return UntypedJob("ffmpeg", params, inputs)


def captions_job(
    source: str, *, animated: bool, subtitles: str | None, language: str | None, preset: str | None, position: str | None, font_size: object
) -> UntypedJob:
    inputs: dict[str, str] = {"source": source}
    if subtitles:
        inputs["subtitles"] = subtitles
    params: dict[str, object] = {}
    if animated:
        if preset:
            params["preset"] = preset
        return UntypedJob("captions.animate", params, inputs)
    if language:
        params["language"] = language
    if position:
        params["position"] = position
    if font_size not in (None, ""):
        params["fontSize"] = int(float(str(font_size)))
    return UntypedJob("caption.burn", params, inputs)


def compress_job(source: str, *, target: str | None, target_size_mb: object, max_resolution: str | None) -> UntypedJob:
    params: dict[str, object] = {"for": "web"}
    if target_size_mb not in (None, ""):
        megabytes = float(str(target_size_mb))
        if megabytes <= 0:
            raise PluginError("Target size must be above 0 MB.")
        params["target"] = {"maxBytes": int(megabytes * 1024 * 1024)}
    elif target:
        params["target"] = target
    if max_resolution and max_resolution != "none":
        params["maxResolution"] = max_resolution
    return UntypedJob("compress.target", params, {"source": source})


def probe_job(ref: str) -> UntypedJob:
    """ffprobe takes its input as the command itself: an https URL or asset://<id>."""
    return UntypedJob("ffprobe", {"command": ref})


def validate_timeline(client: Rendobar, timeline: object, refs: list[str]) -> dict[str, Any]:
    """Check a timeline without rendering it. Free: nothing is stored or billed."""
    check = client.compose.validate(compose_params(timeline, refs))
    result: dict[str, Any] = {"valid": bool(check.valid)}
    if check.valid:
        price = check.price
        result["price"] = {"per_minute_usd": price.per_minute_usd, "min_seconds": price.min_seconds}
        result["warnings"] = [_plain(w) for w in check.warnings]
    else:
        result["problems"] = [
            {"path": ".".join(str(p) for p in getattr(item, "path", ())), "message": scrub(str(item.message)), "upgrade_to": getattr(item, "upgrade_to", None)}
            for item in check.problems
        ]
    return result

