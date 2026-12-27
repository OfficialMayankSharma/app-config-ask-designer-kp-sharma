"""Check the latest completed production release on Google Play and update config.json.

Uses the Google Play Developer API (androidpublisher v3) because the public Play Store
listing does not expose versionCode.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from google.oauth2 import service_account
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/androidpublisher"]
SEMVER_RE = re.compile(r"^\d+(?:\.\d+)*$")
PLAY_NAME_PAREN_RE = re.compile(r"^\d+\s*\(([^)]+)\)$")


def extract_version_name(release_name: str | None) -> str:
    """Normalize a Google Play release name into a versionName string."""
    if not release_name:
        return ""
    cleaned = release_name.strip()
    match = PLAY_NAME_PAREN_RE.match(cleaned)
    if match:
        return match.group(1).strip()
    return cleaned


def parse_version_tuple(version_name: str) -> tuple[int, ...] | None:
    """Parse dotted numeric version names like '1.0.2' into (1, 0, 2)."""
    if not SEMVER_RE.match(version_name):
        return None
    return tuple(int(part) for part in version_name.split("."))


def is_newer_version(
    play_code: int,
    play_name: str,
    config_code: int,
    config_name: str,
) -> bool:
    """Return True if the Play Store release is newer than config.json."""
    if play_code > config_code:
        return True
    if play_code < config_code:
        return False

    play_tuple = parse_version_tuple(play_name)
    config_tuple = parse_version_tuple(config_name)
    if play_tuple is not None and config_tuple is not None:
        max_len = max(len(play_tuple), len(config_tuple))
        play_padded = play_tuple + (0,) * (max_len - len(play_tuple))
        config_padded = config_tuple + (0,) * (max_len - len(config_tuple))
        return play_padded > config_padded

    return play_name != config_name and bool(play_name)


def pick_latest_release(releases: list[dict[str, Any]]) -> tuple[int, str] | None:
    """Pick the highest-versionCode completed release from a Play track."""
    best: tuple[int, str] | None = None
    for release in releases:
        if release.get("status") != "completed":
            continue
        version_codes = [int(code) for code in release.get("versionCodes", [])]
        if not version_codes:
            continue
        max_code = max(version_codes)
        version_name = extract_version_name(release.get("name"))
        if not version_name:
            print(
                f"::warning::Skipping completed release with versionCode {max_code} "
                "because it has no release name.",
                file=sys.stderr,
            )
            continue
        if best is None or max_code > best[0]:
            best = (max_code, version_name)
    return best


def fetch_latest_play_release(
    service_account_json: str,
    package_name: str,
    track: str,
) -> tuple[int, str] | None:
    """Read the latest completed release on the given Google Play track."""
    info = json.loads(service_account_json)
    credentials = service_account.Credentials.from_service_account_info(
        info, scopes=SCOPES
    )
    service = build("androidpublisher", "v3", credentials=credentials, cache_discovery=False)

    edits = service.edits()
    edit = edits.insert(body={}, packageName=package_name).execute()
    edit_id = edit["id"]
    try:
        track_data = edits.tracks().get(
            packageName=package_name,
            editId=edit_id,
            track=track,
        ).execute()
        releases = track_data.get("releases", [])
        return pick_latest_release(releases)
    finally:
        # Clean up the temporary edit without committing any changes.
        try:
            edits.delete(packageName=package_name, editId=edit_id).execute()
        except Exception as exc:
            print(f"::warning::Failed to delete temporary Play edit {edit_id}: {exc}", file=sys.stderr)


def write_summary(lines: list[str]) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    with open(summary_path, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def set_output(key: str, value: str) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path:
        return
    with open(output_path, "a", encoding="utf-8") as handle:
        handle.write(f"{key}={value}\n")


def main() -> int:
    package_name = os.environ.get("PLAY_PACKAGE_NAME", "com.ask.designerkpsharma").strip()
    track = os.environ.get("PLAY_TRACK", "production").strip()
    config_path = Path(os.environ.get("CONFIG_PATH", "config.json"))
    service_account_json = os.environ.get("PLAY_STORE_SERVICE_ACCOUNT_JSON", "").strip()

    if not service_account_json:
        print("::error::Missing PLAY_STORE_SERVICE_ACCOUNT_JSON secret.", file=sys.stderr)
        write_summary([
            "## Play Store Version Check",
            "",
            "**Status:** `FAILED`",
            "**Reason:** Missing `PLAY_STORE_SERVICE_ACCOUNT_JSON` secret.",
        ])
        return 1

    if not config_path.is_file():
        print(f"::error::Config file not found: {config_path}", file=sys.stderr)
        return 1

    config: dict[str, Any] = json.loads(config_path.read_text(encoding="utf-8"))
    config_code = int(config.get("latest_version_code", 0))
    config_name = str(config.get("latest_version_name", "")).strip()

    latest = fetch_latest_play_release(service_account_json, package_name, track)
    if latest is None:
        msg = f"No completed release found on Google Play '{track}' track for {package_name}."
        print(msg)
        set_output("updated", "false")
        write_summary([
            "## Play Store Version Check",
            "",
            f"- **Package:** `{package_name}`",
            f"- **Track:** `{track}`",
            f"- **Config version:** `{config_name}` (`{config_code}`)",
            f"- **Result:** {msg}",
        ])
        return 0

    play_code, play_name = latest
    print(f"Config version:     {config_name} (code {config_code})")
    print(f"Play Store ({track}): {play_name} (code {play_code})")

    if not is_newer_version(play_code, play_name, config_code, config_name):
        print("config.json is already up to date.")
        set_output("updated", "false")
        write_summary([
            "## Play Store Version Check",
            "",
            f"- **Package:** `{package_name}`",
            f"- **Track:** `{track}`",
            f"- **Config version:** `{config_name}` (`{config_code}`)",
            f"- **Play Store version:** `{play_name}` (`{play_code}`)",
            "- **Result:** Already up to date.",
        ])
        return 0

    config["latest_version_code"] = play_code
    config["latest_version_name"] = play_name
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    print(f"Updated {config_path} to {play_name} (code {play_code}).")
    set_output("updated", "true")
    set_output("version_code", str(play_code))
    set_output("version_name", play_name)
    write_summary([
        "## Play Store Version Check",
        "",
        f"- **Package:** `{package_name}`",
        f"- **Track:** `{track}`",
        f"- **Previous config version:** `{config_name}` (`{config_code}`)",
        f"- **New config version:** `{play_name}` (`{play_code}`)",
        "- **Result:** Updated `config.json`.",
    ])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
