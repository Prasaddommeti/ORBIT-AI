"""Safe GitHub Releases update checker and SHA-256 verified installer downloader."""

from __future__ import annotations

import hashlib
import json
import re
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

DEFAULT_GITHUB_REPO = "Prasaddommeti/ORBIT-AI"
ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
_SHA256_HEX_RE = re.compile(r"\b([A-Fa-f0-9]{64})\b")


@dataclass(frozen=True, slots=True)
class UpdateCheckResult:
    """Structured outcome from checking GitHub Releases for a newer ORBIT AI version."""

    ok: bool
    current_version: str
    latest_version: str = ""
    update_available: bool = False
    release_name: str = ""
    release_notes: str = ""
    release_url: str = ""
    asset_name: str = ""
    asset_url: str = ""
    asset_size: int = 0
    expected_sha256: str = ""
    error_message: str = ""


def parse_version(raw: str) -> tuple[int, ...]:
    """Parse a semantic version string like 'v0.5.0' or '0.4.1' into an integer tuple."""
    cleaned = str(raw or "").strip().lstrip("vV")
    core = cleaned.split("-", 1)[0].split("+", 1)[0]
    parts: list[int] = []
    for piece in core.split("."):
        if piece.isdigit():
            parts.append(int(piece))
        else:
            m = re.match(r"^(\d+)", piece)
            parts.append(int(m.group(1)) if m else 0)
    return tuple(parts) if parts else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True when latest semantic version is strictly greater than current."""
    lv = parse_version(latest)
    cv = parse_version(current)
    max_len = max(len(lv), len(cv))
    lv_pad = lv + (0,) * (max_len - len(lv))
    cv_pad = cv + (0,) * (max_len - len(cv))
    return lv_pad > cv_pad


def extract_sha256_from_release(asset: dict[str, object] | None, release_body: str) -> str:
    """Extract an expected 64-hex SHA-256 digest from GitHub asset digest metadata or release notes."""
    if isinstance(asset, dict):
        digest = str(asset.get("digest") or "").strip()
        if digest.lower().startswith("sha256:"):
            candidate = digest.split(":", 1)[1].strip()
            if len(candidate) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in candidate):
                return candidate.upper()
    if release_body:
        match = _SHA256_HEX_RE.search(release_body)
        if match:
            return match.group(1).upper()
    return ""


def is_allowed_download_url(url: str) -> bool:
    """Ensure update downloads strictly use HTTPS from official GitHub release hosts."""
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_DOWNLOAD_HOSTS


def make_remind_later_timestamp(hours: int = 24, now: datetime | None = None) -> str:
    """Return an ISO-8601 UTC timestamp `hours` in the future for snoozing update prompts."""
    base = now or datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return (base + timedelta(hours=max(1, int(hours)))).isoformat()


def should_notify_update(
    result: UpdateCheckResult,
    *,
    skipped_version: str = "",
    remind_after: str = "",
    now: datetime | None = None,
) -> bool:
    """Return True when a background update check should notify the user."""
    if not result.ok or not result.update_available:
        return False
    latest = (result.latest_version or "").strip().lstrip("vV")
    if skipped_version and latest and latest == skipped_version.strip().lstrip("vV"):
        return False
    remind_raw = (remind_after or "").strip()
    if remind_raw:
        try:
            target_dt = datetime.fromisoformat(remind_raw.replace("Z", "+00:00"))
            if target_dt.tzinfo is None:
                target_dt = target_dt.replace(tzinfo=timezone.utc)
            current_dt = now or datetime.now(timezone.utc)
            if current_dt.tzinfo is None:
                current_dt = current_dt.replace(tzinfo=timezone.utc)
            if current_dt < target_dt:
                return False
        except ValueError:
            pass
    return True


def verify_file_sha256(file_path: Path, expected_sha256: str) -> tuple[bool, str]:
    """Compute SHA-256 of file_path and compare against expected_sha256 (case-insensitive)."""
    expected = str(expected_sha256 or "").strip().upper()
    if len(expected) != 64:
        return False, "No valid SHA-256 checksum provided."
    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    actual = h.hexdigest().upper()
    return (actual == expected), actual


def _build_ssl_context() -> ssl.SSLContext:
    """Build a reliable TLS context using certifi when available (critical in PyInstaller builds)."""
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def check_for_updates(
    current_version: str,
    repo: str = DEFAULT_GITHUB_REPO,
    timeout: float = 8.0,
    opener: Callable[..., object] | None = None,
) -> UpdateCheckResult:
    """Check official GitHub Releases API for a newer stable release without downloading anything."""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    fallback_url = f"https://github.com/{repo}/releases"
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"ORBIT-AI/{current_version}",
        },
        method="GET",
    )
    try:
        if opener is None:
            ctx = _build_ssl_context()
            resp_cm = urllib.request.urlopen(req, timeout=timeout, context=ctx)
        else:
            resp_cm = opener(req, timeout=timeout)  # type: ignore[operator]
        with resp_cm as resp:  # type: ignore[attr-defined]
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return UpdateCheckResult(
                ok=True,
                current_version=current_version,
                latest_version=current_version,
                update_available=False,
                release_url=fallback_url,
                error_message="No published GitHub releases found yet.",
            )
        return UpdateCheckResult(
            ok=False,
            current_version=current_version,
            release_url=fallback_url,
            error_message=f"GitHub returned HTTP {exc.code}. Check the official releases page.",
        )
    except Exception as exc:
        return UpdateCheckResult(
            ok=False,
            current_version=current_version,
            release_url=fallback_url,
            error_message=f"Unable to reach GitHub Releases ({exc}). You may be offline.",
        )

    if data.get("draft") or data.get("prerelease"):
        return UpdateCheckResult(
            ok=True,
            current_version=current_version,
            latest_version=current_version,
            update_available=False,
            release_url=fallback_url,
        )

    tag_name = str(data.get("tag_name") or "").strip()
    release_name = str(data.get("name") or tag_name).strip()
    release_notes = str(data.get("body") or "").strip()
    release_url = str(data.get("html_url") or fallback_url).strip()

    chosen_asset: dict[str, object] | None = None
    for item in data.get("assets") or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "")
            if name.lower().endswith(".exe") and "win" in name.lower():
                chosen_asset = item
                break
    if chosen_asset is None:
        for item in data.get("assets") or []:
            if isinstance(item, dict) and str(item.get("name") or "").lower().endswith(".exe"):
                chosen_asset = item
                break

    asset_name = str(chosen_asset.get("name") or "") if chosen_asset else ""
    asset_url = str(chosen_asset.get("browser_download_url") or "") if chosen_asset else ""
    asset_size = int(chosen_asset.get("size") or 0) if chosen_asset else 0
    sha256_hex = extract_sha256_from_release(chosen_asset, release_notes)
    newer = bool(tag_name) and is_newer_version(tag_name, current_version)

    return UpdateCheckResult(
        ok=True,
        current_version=current_version,
        latest_version=tag_name.lstrip("vV") or current_version,
        update_available=newer,
        release_name=release_name,
        release_notes=release_notes,
        release_url=release_url,
        asset_name=asset_name,
        asset_url=asset_url,
        asset_size=asset_size,
        expected_sha256=sha256_hex,
    )


def download_and_verify_installer(
    result: UpdateCheckResult,
    dest_dir: Path,
    progress_cb: Callable[[int], None] | None = None,
    opener: Callable[..., object] | None = None,
) -> tuple[bool, Path | None, str]:
    """Download a release installer strictly after user approval and verify SHA-256 before returning."""
    if not result.asset_url or not result.asset_name:
        return False, None, "No Windows installer asset is attached to this release."
    if not is_allowed_download_url(result.asset_url):
        return False, None, "Blocked download: URL is not an HTTPS official GitHub release host."
    if len((result.expected_sha256 or "").strip()) != 64:
        return (
            False,
            None,
            "Refused automatic download: release does not publish a SHA-256 checksum for verification. "
            "Please download manually from the official GitHub Releases page.",
        )

    safe_name = Path(result.asset_name).name
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / safe_name
    tmp_target = dest_dir / f"{safe_name}.downloading"

    req = urllib.request.Request(
        result.asset_url,
        headers={"User-Agent": f"ORBIT-AI/{result.current_version}"},
        method="GET",
    )
    try:
        if opener is None:
            ctx = _build_ssl_context()
            resp_cm = urllib.request.urlopen(req, timeout=60, context=ctx)
        else:
            resp_cm = opener(req, timeout=60)  # type: ignore[operator]
        with resp_cm as resp:  # type: ignore[attr-defined]
            total = int(result.asset_size or resp.headers.get("Content-Length") or 0)
            downloaded = 0
            with tmp_target.open("wb") as out:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb and total > 0:
                        progress_cb(min(100, int(downloaded * 100 / total)))
    except Exception as exc:
        if tmp_target.exists():
            tmp_target.unlink(missing_ok=True)
        return False, None, f"Download failed: {exc}"

    ok, actual_sha = verify_file_sha256(tmp_target, result.expected_sha256)
    if not ok:
        tmp_target.unlink(missing_ok=True)
        return (
            False,
            None,
            f"SHA-256 verification failed! Expected {result.expected_sha256[:12]}..., got {actual_sha[:12]}.... "
            "Downloaded file was deleted for safety.",
        )

    if target.exists():
        target.unlink(missing_ok=True)
    tmp_target.rename(target)
    return True, target, f"Verified SHA-256 ({actual_sha[:16]}...) and saved to {target}."
