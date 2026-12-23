"""The plugin package is consistent: manifest, provider and tool files agree with each other and the code."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def load(path: str):
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


def test_manifest_points_at_real_files_and_matches_the_pins():
    manifest = load("manifest.yaml")
    assert manifest["version"] == manifest["meta"]["version"]
    assert manifest["repo"] == "https://github.com/rendobar/dify-plugin"
    assert (ROOT / manifest["privacy"]).read_text(encoding="utf-8").strip()
    assert (ROOT / "_assets" / manifest["icon"]).exists()
    assert manifest["meta"]["runner"] == {"language": "python", "version": "3.12", "entrypoint": "main"}
    assert manifest["network"]["domains"] == ["api.rendobar.com", "cdn.rendobar.com", "*.r2.cloudflarestorage.com"]
    for provider in manifest["plugins"]["tools"]:
        assert (ROOT / provider).exists()


def test_every_requirement_is_pinned_exactly():
    lines = [line for line in (ROOT / "requirements.txt").read_text().splitlines() if line.strip()]
    assert lines and all(re.fullmatch(r"[A-Za-z0-9_.-]+==[0-9][A-Za-z0-9.]*", line) for line in lines)


def test_tools_listed_in_the_provider_exist_and_read_only_declared_parameters():
    provider = load("provider/rendobar.yaml")
    assert set(provider["credentials_for_provider"]) == {"api_key"}
    assert provider["credentials_for_provider"]["api_key"]["type"] == "secret-input"
    names = [Path(t).stem for t in provider["tools"]]
    assert names == ["render_video", "run_ffmpeg", "add_captions", "compress_video", "probe_media", "get_job", "validate_timeline"]
    for tool_path in provider["tools"]:
        spec = load(tool_path)
        source = (ROOT / spec["extra"]["python"]["source"]).read_text(encoding="utf-8")
        declared = {p["name"] for p in spec["parameters"]}
        used = set(re.findall(r'p\.get\("([a-z_]+)"\)', source))
        assert used <= declared, f"{tool_path} reads undeclared {used - declared}"
        required = {p["name"] for p in spec["parameters"] if p.get("required")}
        assert required <= used, f"{tool_path} never reads required {required - used}"
        assert spec["description"]["llm"] and spec["output_schema"]["properties"]


def test_no_tool_source_contains_a_secret_or_a_raw_credential_print():
    for path in list((ROOT / "tools").glob("*.py")) + [ROOT / "common.py", ROOT / "rendobar_api.py", ROOT / "provider" / "rendobar.py"]:
        text = path.read_text(encoding="utf-8")
        assert "print(" not in text and "rb_live_" not in text and "rb_test_" not in text, path
