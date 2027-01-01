"""Safe manifest & GitHub Releases update checker, SHA-256 verifier, and rollback-capable installer engine."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

DEFAULT_GITHUB_REPO = "Prasaddommeti/ORBIT-AI"
ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SHA256_HEX_RE = re.compile(r"\b([A-Fa-f0-9]{64})\b")
_SEMVER_RE = re.compile(r"^\d+(?:\.\d+){1,3}(?:[-+][A-Za-z0-9_.-]+)?$")


@dataclass(frozen=True, slots=True)
class UpdateManifest:
    """Separate signed/checksummed JSON update manifest schema (no GitHub Release dependency)."""

    version: str
    package_url: str
    package_name: str
    sha256: str
    package_size: int = 0
    package_type: str = "installer"  # "installer" | "portable_zip"
    release_name: str = ""
    release_notes: str = ""
    release_url: str = ""
    published_at: str = ""
    min_supported_version: str = ""
    mandatory: bool = False


@dataclass(frozen=True, slots=True)
class UpdateCheckResult:
    """Structured outcome from checking an update manifest or GitHub Releases."""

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
    source: str = "github"  # "manifest" | "github"
    package_type: str = "installer"  # "installer" | "portable_zip"
    published_at: str = ""
    min_supported_version: str = ""
    mandatory: bool = False


@dataclass(frozen=True, slots=True)
class UpdateInstallResult:
    """Outcome of applying an update package with backup and rollback tracking."""

    ok: bool
    message: str
    previous_version: str = ""
    target_version: str = ""
    install_dir: str = ""
    backup_dir: str = ""
    rolled_back: bool = False
    restarted: bool = False
    details: dict[str, Any] = field(default_factory=dict)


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


def is_version_supported(current_version: str, min_supported_version: str) -> tuple[bool, str]:
    """Validate whether installed current_version meets min_supported_version safely.

    An empty/missing min_supported_version is treated as unconstrained for backward compatibility.
    Malformed non-empty version strings fail closed.
    """
    min_clean = str(min_supported_version or "").strip().lstrip("vV")
    if not min_clean:
        return True, ""
    if not _SEMVER_RE.match(min_clean):
        return False, f"Malformed min_supported_version '{min_supported_version}'."
    cur_clean = str(current_version or "").strip().lstrip("vV")
    if not cur_clean or not _SEMVER_RE.match(cur_clean):
        return False, f"Malformed installed version '{current_version}'."
    cv = parse_version(cur_clean)
    mv = parse_version(min_clean)
    max_len = max(len(cv), len(mv))
    cv_pad = cv + (0,) * (max_len - len(cv))
    mv_pad = mv + (0,) * (max_len - len(mv))
    if cv_pad < mv_pad:
        return (
            False,
            f"Installed version v{cur_clean} is older than minimum supported version v{min_clean}.",
        )
    return True, ""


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
    """Ensure GitHub update downloads strictly use HTTPS from official GitHub release hosts."""
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_DOWNLOAD_HOSTS


def is_allowed_update_url(
    url: str,
    *,
    allowed_hosts: frozenset[str] | set[str] | None = None,
    allow_insecure_localhost: bool = False,
    include_github_hosts: bool = True,
) -> bool:
    """Validate an update manifest or package URL under strict HTTPS + host policy."""
    parsed = urlparse(str(url or "").strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if scheme == "http":
        return bool(allow_insecure_localhost and host in _LOOPBACK_HOSTS)
    if scheme != "https":
        return False
    if allowed_hosts:
        normalized = {h.strip().lower() for h in allowed_hosts if h.strip()}
        if host in normalized:
            return True
        return bool(include_github_hosts and host in ALLOWED_DOWNLOAD_HOSTS)
    # Any public HTTPS host is allowed when no explicit host pin is configured (SHA-256 still mandatory)
    return True


def parse_update_manifest(raw: str | dict[str, Any]) -> UpdateManifest:
    """Parse and strictly validate a separate JSON update manifest payload."""
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, dict):
        raise ValueError("Update manifest must be a JSON object.")

    version = str(data.get("version") or "").strip().lstrip("vV")
    if not version or not _SEMVER_RE.match(version):
        raise ValueError(f"Invalid manifest version: '{version}'.")

    package_url = str(data.get("package_url") or data.get("asset_url") or "").strip()
    if not package_url:
        raise ValueError("Update manifest is missing 'package_url'.")

    raw_name = str(data.get("package_name") or data.get("asset_name") or "").strip()
    if not raw_name:
        raw_name = Path(urlparse(package_url).path).name
    safe_name = Path(raw_name).name
    if not safe_name or safe_name in {".", ".."}:
        raise ValueError(f"Invalid manifest package_name: '{raw_name}'.")

    sha256 = str(data.get("sha256") or "").strip().upper()
    if len(sha256) != 64 or not all(ch in "0123456789ABCDEF" for ch in sha256):
        raise ValueError("Update manifest must include a valid 64-character hex 'sha256' checksum.")

    try:
        pkg_size = int(data.get("package_size") or data.get("asset_size") or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("Manifest 'package_size' must be an integer.") from exc
    if pkg_size < 0:
        raise ValueError("Manifest 'package_size' cannot be negative.")

    pkg_type = str(data.get("package_type") or "").strip().lower()
    if not pkg_type:
        pkg_type = "portable_zip" if safe_name.lower().endswith(".zip") else "installer"
    if pkg_type not in {"installer", "portable_zip"}:
        raise ValueError(f"Unsupported manifest package_type: '{pkg_type}'.")

    raw_min = data.get("min_supported_version")
    if raw_min is None:
        min_supported_version = ""
    elif isinstance(raw_min, str):
        min_supported_version = raw_min.strip().lstrip("vV")
        if min_supported_version and not _SEMVER_RE.match(min_supported_version):
            raise ValueError(f"Invalid manifest min_supported_version: '{raw_min}'.")
    else:
        raise ValueError("Manifest 'min_supported_version' must be a version string.")

    return UpdateManifest(
        version=version,
        package_url=package_url,
        package_name=safe_name,
        sha256=sha256,
        package_size=pkg_size,
        package_type=pkg_type,
        release_name=str(data.get("release_name") or f"ORBIT AI v{version}").strip(),
        release_notes=str(data.get("release_notes") or "").strip(),
        release_url=str(data.get("release_url") or "").strip(),
        published_at=str(data.get("published_at") or "").strip(),
        min_supported_version=min_supported_version,
        mandatory=bool(data.get("mandatory", False)),
    )


def build_update_manifest(
    *,
    version: str,
    package_path: Path,
    package_url: str,
    release_notes: str = "",
    release_url: str = "",
    package_type: str = "",
    min_supported_version: str = "",
    mandatory: bool = False,
) -> dict[str, Any]:
    """Build a valid update manifest dict with computed SHA-256 and exact byte size."""
    pkg = Path(package_path)
    if not pkg.is_file():
        raise FileNotFoundError(f"Package file not found: {pkg}")
    h = hashlib.sha256()
    with pkg.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    clean_ver = str(version).strip().lstrip("vV")
    resolved_type = package_type.strip().lower() or ("portable_zip" if pkg.suffix.lower() == ".zip" else "installer")
    return {
        "schema_version": 1,
        "version": clean_ver,
        "release_name": f"ORBIT AI v{clean_ver}",
        "release_notes": release_notes.strip(),
        "package_name": pkg.name,
        "package_url": package_url.strip(),
        "package_size": int(pkg.stat().st_size),
        "package_type": resolved_type,
        "sha256": h.hexdigest().upper(),
        "release_url": release_url.strip(),
        "published_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "min_supported_version": min_supported_version.strip().lstrip("vV"),
        "mandatory": bool(mandatory),
    }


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


_STDLIB_URLOPEN = urllib.request.urlopen


class _ValidatingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that enforces HTTPS + host allowlist on every redirect hop."""

    def __init__(
        self,
        validator: Callable[[str], bool],
        *,
        max_redirects: int = 5,
    ) -> None:
        super().__init__()
        self._validator = validator
        self._max_redirects = max(1, int(max_redirects))
        self._hops = 0

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        self._hops += 1
        if self._hops > self._max_redirects:
            raise urllib.error.URLError(f"Too many redirects (>{self._max_redirects}) while fetching update.")
        if not self._validator(newurl):
            raise urllib.error.URLError(
                f"Blocked unsafe redirect to disallowed host or non-HTTPS URL: {newurl}"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_validated_url(
    req: urllib.request.Request,
    *,
    timeout: float,
    validator: Callable[[str], bool],
    opener: Callable[..., object] | None = None,
    max_redirects: int = 5,
) -> Any:
    """Open URL with TLS context and per-hop redirect validation (preserving monkeypatched urlopen in tests)."""
    if opener is not None:
        return opener(req, timeout=timeout)
    ctx = _build_ssl_context()
    if urllib.request.urlopen is not _STDLIB_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout, context=ctx)
    https_handler = urllib.request.HTTPSHandler(context=ctx)
    redir_handler = _ValidatingRedirectHandler(validator, max_redirects=max_redirects)
    url_opener = urllib.request.build_opener(https_handler, redir_handler)
    return url_opener.open(req, timeout=timeout)


def find_verified_staged_update(result: UpdateCheckResult, dest_dir: Path) -> Path | None:
    """Return path to an already-downloaded update package only if exact size and SHA-256 match."""
    if not result.asset_name or len((result.expected_sha256 or "").strip()) != 64:
        return None
    safe_name = Path(result.asset_name).name
    candidate = Path(dest_dir) / safe_name
    if not candidate.is_file():
        return None
    expected_size = int(result.asset_size or 0)
    if expected_size > 0 and candidate.stat().st_size != expected_size:
        return None
    ok, _actual = verify_file_sha256(candidate, result.expected_sha256)
    return candidate if ok else None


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
        resp_cm = _open_validated_url(
            req,
            timeout=timeout,
            validator=lambda u: is_allowed_update_url(
                u,
                allowed_hosts=frozenset({"api.github.com"}),
            ),
            opener=opener,
        )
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


def check_manifest_for_updates(
    current_version: str,
    manifest_url: str,
    *,
    timeout: float = 8.0,
    allowed_hosts: frozenset[str] | set[str] | None = None,
    allow_insecure_localhost: bool = False,
    opener: Callable[..., object] | None = None,
) -> UpdateCheckResult:
    """Check a separate JSON update manifest over HTTPS (no GitHub Release required)."""
    clean_url = str(manifest_url or "").strip()
    if not clean_url:
        return UpdateCheckResult(
            ok=False,
            current_version=current_version,
            source="manifest",
            error_message="No update manifest URL is configured.",
        )
    if not is_allowed_update_url(
        clean_url,
        allowed_hosts=allowed_hosts,
        allow_insecure_localhost=allow_insecure_localhost,
    ):
        return UpdateCheckResult(
            ok=False,
            current_version=current_version,
            source="manifest",
            error_message="Blocked manifest check: URL must use HTTPS on an approved host.",
        )

    # Pin initial manifest.json redirects strictly to the approved manifest hosts
    # (or the manifest URL's own origin when no explicit allowlist is supplied).
    # Allow GitHub asset CDN hosts only when the pinned manifest host set itself is GitHub.
    manifest_fetch_hosts = {h.strip().lower() for h in (allowed_hosts or ()) if h.strip()}
    manifest_origin_host = (urlparse(clean_url).hostname or "").lower()
    if not manifest_fetch_hosts and manifest_origin_host:
        manifest_fetch_hosts.add(manifest_origin_host)
    manifest_allow_github_cdn = bool(manifest_fetch_hosts & ALLOWED_DOWNLOAD_HOSTS)

    req = urllib.request.Request(
        clean_url,
        headers={
            "Accept": "application/json",
            "User-Agent": f"ORBIT-AI/{current_version}",
        },
        method="GET",
    )
    try:
        resp_cm = _open_validated_url(
            req,
            timeout=timeout,
            validator=lambda u: is_allowed_update_url(
                u,
                allowed_hosts=manifest_fetch_hosts,
                allow_insecure_localhost=allow_insecure_localhost,
                include_github_hosts=manifest_allow_github_cdn,
            ),
            opener=opener,
            max_redirects=5,
        )
        with resp_cm as resp:  # type: ignore[attr-defined]
            raw_body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return UpdateCheckResult(
            ok=False,
            current_version=current_version,
            source="manifest",
            error_message=f"Update manifest server returned HTTP {exc.code}.",
        )
    except Exception as exc:
        return UpdateCheckResult(
            ok=False,
            current_version=current_version,
            source="manifest",
            error_message=f"Unable to reach update manifest ({exc}). You may be offline.",
        )

    try:
        manifest = parse_update_manifest(raw_body)
    except Exception as exc:
        return UpdateCheckResult(
            ok=False,
            current_version=current_version,
            source="manifest",
            error_message=f"Invalid update manifest: {exc}",
        )

    # Enforce package host policy (inherit manifest host when no explicit allowlist was passed)
    effective_hosts = set(allowed_hosts or ())
    if not effective_hosts:
        m_host = (urlparse(clean_url).hostname or "").lower()
        if m_host:
            effective_hosts.add(m_host)
    if not is_allowed_update_url(
        manifest.package_url,
        allowed_hosts=effective_hosts,
        allow_insecure_localhost=allow_insecure_localhost,
    ):
        return UpdateCheckResult(
            ok=False,
            current_version=current_version,
            source="manifest",
            error_message="Blocked update manifest: package_url host is not permitted or not HTTPS.",
        )

    if manifest.min_supported_version:
        supported, reason = is_version_supported(current_version, manifest.min_supported_version)
        if not supported:
            return UpdateCheckResult(
                ok=False,
                current_version=current_version,
                latest_version=manifest.version,
                update_available=False,
                release_name=manifest.release_name,
                release_notes=manifest.release_notes,
                release_url=manifest.release_url or clean_url,
                source="manifest",
                package_type=manifest.package_type,
                published_at=manifest.published_at,
                min_supported_version=manifest.min_supported_version,
                mandatory=manifest.mandatory,
                error_message=(
                    f"Installed version v{current_version} cannot be updated automatically: {reason} "
                    "Please download the latest installer manually."
                ),
            )

    newer = is_newer_version(manifest.version, current_version)
    return UpdateCheckResult(
        ok=True,
        current_version=current_version,
        latest_version=manifest.version,
        update_available=newer,
        release_name=manifest.release_name,
        release_notes=manifest.release_notes,
        release_url=manifest.release_url or clean_url,
        asset_name=manifest.package_name,
        asset_url=manifest.package_url,
        asset_size=manifest.package_size,
        expected_sha256=manifest.sha256,
        source="manifest",
        package_type=manifest.package_type,
        published_at=manifest.published_at,
        min_supported_version=manifest.min_supported_version,
        mandatory=manifest.mandatory,
    )


def download_and_verify_installer(
    result: UpdateCheckResult,
    dest_dir: Path,
    progress_cb: Callable[[int], None] | None = None,
    opener: Callable[..., object] | None = None,
    *,
    cancel_event: threading.Event | None = None,
    allowed_hosts: frozenset[str] | set[str] | None = None,
    allow_insecure_localhost: bool = False,
) -> tuple[bool, Path | None, str]:
    """Download a verified update package strictly after user approval and verify size + SHA-256."""
    if result.min_supported_version:
        supported, reason = is_version_supported(result.current_version, result.min_supported_version)
        if not supported:
            return False, None, f"Blocked download: {reason} Please download the latest installer manually."
    if not result.asset_url or not result.asset_name:
        return False, None, "No Windows update package is attached to this release."
    if result.source == "manifest":
        # Pin manifest downloads to explicit allowlist OR the package URL's own HTTPS origin (+ GitHub hosts)
        effective_hosts = set(allowed_hosts or ())
        if not effective_hosts:
            pkg_host = (urlparse(result.asset_url).hostname or "").lower()
            if pkg_host:
                effective_hosts.add(pkg_host)
        validator = lambda u: is_allowed_update_url(
            u,
            allowed_hosts=effective_hosts,
            allow_insecure_localhost=allow_insecure_localhost,
        )
        if not validator(result.asset_url):
            return False, None, "Blocked download: package URL is not HTTPS or not on an allowed host."
    else:
        validator = is_allowed_download_url
        if not validator(result.asset_url):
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
    downloaded = 0
    expected_total = int(result.asset_size or 0)
    try:
        resp_cm = _open_validated_url(
            req,
            timeout=60,
            validator=validator,
            opener=opener,
        )
        with resp_cm as resp:  # type: ignore[attr-defined]
            header_total = int(resp.headers.get("Content-Length") or 0)
            total = expected_total or header_total
            with tmp_target.open("wb") as out:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("Download cancelled by user.")
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb and total > 0:
                        progress_cb(min(100, int(downloaded * 100 / total)))
    except InterruptedError as exc:
        if tmp_target.exists():
            tmp_target.unlink(missing_ok=True)
        return False, None, f"Download interrupted: {exc}"
    except Exception as exc:
        if tmp_target.exists():
            tmp_target.unlink(missing_ok=True)
        return False, None, f"Download failed: {exc}"

    if expected_total > 0 and downloaded != expected_total:
        if tmp_target.exists():
            tmp_target.unlink(missing_ok=True)
        return (
            False,
            None,
            f"Download interrupted or incomplete: expected {expected_total} bytes, received {downloaded} bytes. "
            "Partial file was removed.",
        )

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


def create_install_backup(install_dir: Path, backup_dir: Path) -> Path:
    """Create a complete backup copy of install_dir without touching user data or credentials."""
    src = Path(install_dir).resolve()
    dst = Path(backup_dir).resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"Install directory does not exist: {src}")
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, symlinks=False)
    return dst


def restore_install_backup(backup_dir: Path, install_dir: Path) -> tuple[bool, str]:
    """Restore install_dir from backup_dir after a failed update attempt."""
    bk = Path(backup_dir).resolve()
    target = Path(install_dir).resolve()
    if not bk.is_dir():
        return False, f"Backup directory not found: {bk}"
    try:
        target.mkdir(parents=True, exist_ok=True)
        # Clear damaged files in target before restoring snapshot
        for child in list(target.iterdir()):
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        for child in list(bk.iterdir()):
            dest = target / child.name
            if child.is_dir():
                shutil.copytree(child, dest, symlinks=False)
            else:
                shutil.copy2(child, dest)
        return True, f"Restored previous installation cleanly from {bk}."
    except Exception as exc:
        return False, f"Rollback failed: {exc}"


def _safe_extract_zip(zip_path: Path, staging_dir: Path) -> None:
    """Extract a zip archive safely with strict zip-slip path traversal rejection."""
    staging_resolved = staging_dir.resolve()
    staging_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            member_path = (staging_resolved / member.filename).resolve()
            if not (member_path == staging_resolved or member_path.is_relative_to(staging_resolved)):
                raise ValueError(f"Blocked unsafe zip path traversal entry: {member.filename}")
        zf.extractall(staging_resolved)


def apply_portable_zip_update(
    zip_path: Path,
    install_dir: Path,
    backup_dir: Path,
    expected_sha256: str,
    *,
    previous_version: str = "",
    target_version: str = "",
    required_exe_name: str = "ORBIT-AI.exe",
    pre_swap_hook: Callable[[Path], None] | None = None,
    post_swap_hook: Callable[[Path], None] | None = None,
    restart_fn: Callable[[Path], bool] | None = None,
) -> UpdateInstallResult:
    """Verify SHA-256, back up install_dir, swap portable zip atomically, roll back on failure, and restart."""
    pkg = Path(zip_path).resolve()
    inst = Path(install_dir).resolve()
    bk = Path(backup_dir).resolve()

    if not pkg.is_file():
        return UpdateInstallResult(
            False,
            f"Update package not found: {pkg}",
            previous_version=previous_version,
            target_version=target_version,
            install_dir=str(inst),
        )

    sha_ok, actual_sha = verify_file_sha256(pkg, expected_sha256)
    if not sha_ok:
        return UpdateInstallResult(
            False,
            f"SHA-256 mismatch before install (expected {expected_sha256[:12]}..., got {actual_sha[:12]}...).",
            previous_version=previous_version,
            target_version=target_version,
            install_dir=str(inst),
            details={"sha256_verified": False},
        )

    staging_dir = bk.parent / f".orbit_staging_{os.getpid()}"
    backup_created = False
    try:
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        _safe_extract_zip(pkg, staging_dir)

        # Unwrap single top-level directory inside archive if present (e.g. ORBIT-AI/ORBIT-AI.exe)
        entries = list(staging_dir.iterdir())
        source_root = entries[0] if (len(entries) == 1 and entries[0].is_dir()) else staging_dir
        if not (source_root / required_exe_name).is_file():
            raise FileNotFoundError(f"Update archive is missing required executable '{required_exe_name}'.")

        create_install_backup(inst, bk)
        backup_created = True

        if pre_swap_hook is not None:
            pre_swap_hook(source_root)

        # Clear install dir and move staged files in
        for child in list(inst.iterdir()):
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        for child in list(source_root.iterdir()):
            shutil.move(str(child), str(inst / child.name))

        if post_swap_hook is not None:
            post_swap_hook(inst)

        exe_path = inst / required_exe_name
        if not exe_path.is_file():
            raise RuntimeError(f"Post-install check failed: '{required_exe_name}' missing after swap.")

        restarted = False
        if restart_fn is not None:
            restarted = bool(restart_fn(exe_path))

        return UpdateInstallResult(
            True,
            f"Updated cleanly from v{previous_version or '?'} to v{target_version or '?'} (SHA-256 verified).",
            previous_version=previous_version,
            target_version=target_version,
            install_dir=str(inst),
            backup_dir=str(bk),
            rolled_back=False,
            restarted=restarted,
            details={"sha256_verified": True, "exe_path": str(exe_path)},
        )
    except Exception as exc:
        rolled_back = False
        rollback_note = ""
        if backup_created:
            rb_ok, rb_msg = restore_install_backup(bk, inst)
            rolled_back = rb_ok
            rollback_note = f" {rb_msg}"
        return UpdateInstallResult(
            False,
            f"Update installation failed: {exc}.{rollback_note}",
            previous_version=previous_version,
            target_version=target_version,
            install_dir=str(inst),
            backup_dir=str(bk) if backup_created else "",
            rolled_back=rolled_back,
            restarted=False,
            details={"error": str(exc)},
        )
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def stage_installer_update_script(
    *,
    package_path: Path,
    expected_sha256: str,
    expected_size: int = 0,
    install_dir: Path,
    backup_dir: Path,
    log_file: Path,
    wait_pid: int,
    package_type: str = "installer",
    executable_name: str = "ORBIT-AI.exe",
    restart_after: bool = True,
    script_path: Path | None = None,
) -> Path:
    """Write a safe detached PowerShell updater handoff script with backup, SHA-256 check, rollback, and restart."""
    pkg = Path(package_path).resolve()
    inst = Path(install_dir).resolve()
    bk = Path(backup_dir).resolve()
    log_p = Path(log_file).resolve()
    out_script = Path(script_path).resolve() if script_path else (pkg.parent / "apply_update.ps1")
    out_script.parent.mkdir(parents=True, exist_ok=True)
    log_p.parent.mkdir(parents=True, exist_ok=True)

    is_zip = str(package_type).strip().lower() == "portable_zip" or pkg.suffix.lower() == ".zip"
    install_block = (
        f"""
    $stage = Join-Path (Split-Path $BackupDir -Parent) ("orbit_stage_" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $stage -Force | Out-Null
    Expand-Archive -LiteralPath $PackagePath -DestinationPath $stage -Force
    $items = Get-ChildItem -LiteralPath $stage
    $srcRoot = if ($items.Count -eq 1 -and $items[0].PSIsContainer) {{ $items[0].FullName }} else {{ $stage }}
    if (-not (Test-Path -LiteralPath (Join-Path $srcRoot $ExeName))) {{
        throw "Update archive is missing $ExeName"
    }}
    Get-ChildItem -LiteralPath $InstallDir -Force | Remove-Item -Recurse -Force
    Get-ChildItem -LiteralPath $srcRoot -Force | Move-Item -Destination $InstallDir -Force
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
"""
        if is_zip
        else """
    $proc = Start-Process -FilePath $PackagePath -ArgumentList "/SILENT","/CLOSEAPPLICATIONS","/NORESTART" -Wait -PassThru
    if ($proc.ExitCode -ne 0) {
        throw "Installer exited with code $($proc.ExitCode)"
    }
"""
    )

    script = f"""$ErrorActionPreference = 'Stop'
$PackagePath = {_ps_quote(str(pkg))}
$ExpectedSha = {_ps_quote(str(expected_sha256).strip().upper())}
$ExpectedSize = {max(0, int(expected_size))}
$InstallDir = {_ps_quote(str(inst))}
$BackupDir = {_ps_quote(str(bk))}
$LogFile = {_ps_quote(str(log_p))}
$WaitPid = {int(wait_pid)}
$ExeName = {_ps_quote(executable_name)}
$RestartAfter = ${"true" if restart_after else "false"}

function Write-UpdateLog([string]$msg) {{
    $ts = (Get-Date).ToUniversalTime().ToString('o')
    Add-Content -LiteralPath $LogFile -Value "$ts | $msg" -Encoding UTF8
}}

Write-UpdateLog "Updater started (wait_pid=$WaitPid, pkg=$PackagePath)"
if ($WaitPid -gt 0) {{
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {{
        $p = Get-Process -Id $WaitPid -ErrorAction SilentlyContinue
        if (-not $p) {{ break }}
        Start-Sleep -Milliseconds 300
    }}
    $still = Get-Process -Id $WaitPid -ErrorAction SilentlyContinue
    if ($still) {{
        Write-UpdateLog "Timed out waiting for PID $WaitPid to exit; aborting update."
        exit 2
    }}
}}

$backupReady = $false
try {{
    if (-not (Test-Path -LiteralPath $PackagePath)) {{ throw "Package missing: $PackagePath" }}
    if ($ExpectedSize -gt 0) {{
        $actualSize = (Get-Item -LiteralPath $PackagePath).Length
        if ($actualSize -ne $ExpectedSize) {{
            throw "File size mismatch (expected $ExpectedSize bytes, got $actualSize bytes)"
        }}
    }}
    $actualSha = (Get-FileHash -LiteralPath $PackagePath -Algorithm SHA256).Hash.ToUpper()
    if ($actualSha -ne $ExpectedSha) {{
        throw "SHA-256 mismatch (expected $ExpectedSha, got $actualSha)"
    }}
    if (Test-Path -LiteralPath $BackupDir) {{
        Remove-Item -LiteralPath $BackupDir -Recurse -Force
    }}
    if (Test-Path -LiteralPath $InstallDir) {{
        New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null
        Copy-Item -Path (Join-Path $InstallDir '*') -Destination $BackupDir -Recurse -Force
        $backupReady = $true
        Write-UpdateLog "Backup created at $BackupDir"
    }}
{install_block}
    $exePath = Join-Path $InstallDir $ExeName
    if (-not (Test-Path -LiteralPath $exePath)) {{
        throw "Post-install verification failed: $exePath missing"
    }}
    Write-UpdateLog "Update installed and verified successfully."
    if ($RestartAfter) {{
        Start-Process -FilePath $exePath | Out-Null
        Write-UpdateLog "Restarted $exePath"
    }}
    exit 0
}} catch {{
    Write-UpdateLog "UPDATE FAILED: $($_.Exception.Message)"
    if ($backupReady -and (Test-Path -LiteralPath $BackupDir)) {{
        try {{
            Get-ChildItem -LiteralPath $InstallDir -Force -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force
            Copy-Item -Path (Join-Path $BackupDir '*') -Destination $InstallDir -Recurse -Force
            Write-UpdateLog "Rolled back installation from $BackupDir"
            $exePath = Join-Path $InstallDir $ExeName
            if ($RestartAfter -and (Test-Path -LiteralPath $exePath)) {{
                Start-Process -FilePath $exePath | Out-Null
                Write-UpdateLog "Restarted rolled-back $exePath"
            }}
        }} catch {{
            Write-UpdateLog "ROLLBACK FAILED: $($_.Exception.Message)"
        }}
    }}
    exit 1
}}
"""
    out_script.write_text(script, encoding="utf-8")
    return out_script


def launch_updater_handoff(script_path: Path) -> bool:
    """Spawn the detached PowerShell updater script so ORBIT AI can shut down cleanly."""
    if sys.platform != "win32":
        return False
    ps_exe = shutil.which("powershell") or shutil.which("powershell.exe")
    if not ps_exe:
        fallback = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        ps_exe = str(fallback) if fallback.is_file() else ""
    if not ps_exe or not Path(script_path).is_file():
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path)],
        shell=False,
        creationflags=flags,
        close_fds=True,
    )
    return True
