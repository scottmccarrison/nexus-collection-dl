"""Download and parse collection bundle manifest (collection.json)."""

import json
import tempfile
from pathlib import Path
from typing import Any

import requests

from .errmsg import exception_reason
from .extractor import extract_archive


class ManifestError(Exception):
    """Raised when manifest download or parsing fails.

    Download failures carry categorical reason text only: request URLs
    (which can hold signing query parameters) never surface.
    """


class CollectionManifest:
    """Parsed collection.json from a collection bundle."""

    def __init__(
        self,
        mod_rules: list[dict[str, Any]],
        plugins: list[dict[str, Any]],
        plugin_rules: list[dict[str, Any]],
        mod_phases: dict[int, int],  # mod_id -> phase
        logical_name_to_mod_id: dict[str, int] | None = None,
        mod_choices: dict[int, dict] | None = None,
    ):
        self.mod_rules = mod_rules
        self.plugins = plugins
        self.plugin_rules = plugin_rules
        self.mod_phases = mod_phases
        # Maps logicalFilename -> modId for resolving mod rules
        self.logical_name_to_mod_id = logical_name_to_mod_id or {}
        self.mod_choices = mod_choices or {}

    def to_dict(self) -> dict[str, Any]:
        """Serialize for state storage."""
        return {
            "mod_rules": self.mod_rules,
            "plugins": self.plugins,
            "plugin_rules": self.plugin_rules,
            "mod_phases": {str(k): v for k, v in self.mod_phases.items()},
            "logical_name_to_mod_id": self.logical_name_to_mod_id,
            "mod_choices": {str(k): v for k, v in self.mod_choices.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CollectionManifest":
        """Deserialize from state storage."""
        return cls(
            mod_rules=data.get("mod_rules", []),
            plugins=data.get("plugins", []),
            plugin_rules=data.get("plugin_rules", []),
            mod_phases={int(k): v for k, v in data.get("mod_phases", {}).items()},
            logical_name_to_mod_id={
                k: int(v)
                for k, v in data.get("logical_name_to_mod_id", {}).items()
            },
            mod_choices={int(k): v for k, v in data.get("mod_choices", {}).items()},
        )


NEXUS_API_BASE = "https://api.nexusmods.com"


def _transport_reason(exc: requests.RequestException) -> str:
    """Short reason class for a manifest fetch failure, never a URL.

    requests exception text embeds the full request URL, and a bundle
    URL is signed (md5/expires/token query parameters), so failures are
    classified instead of quoted: these few reason words are the only
    vocabulary that can reach a caller.
    """
    if isinstance(exc, requests.Timeout):
        return "timed out"
    if isinstance(exc, requests.ConnectionError):
        return "connection error"
    if isinstance(exc, requests.HTTPError):
        return "server error"
    return "request error"


def download_and_parse_manifest(
    download_url: str,
    session: requests.Session | None = None,
) -> CollectionManifest:
    """
    Download collection bundle, extract it, and parse collection.json.

    The bundle is an archive (usually .7z) containing collection.json
    with mod rules, plugin order, and phase assignments.

    Args:
        download_url: Full URL or relative API path (e.g. /v2/collections/...)
        session: Authenticated requests session (required for relative API paths)
    """
    # Resolve relative API paths to the download_link endpoint
    if download_url.startswith("/"):
        download_url = f"{NEXUS_API_BASE}{download_url}"

    http = session or requests.Session()

    with tempfile.TemporaryDirectory(prefix="nexus-manifest-") as tmp_dir:
        tmp_path = Path(tmp_dir)

        # The download_link endpoint returns JSON with CDN URLs, not the file itself
        cdn_url = _resolve_download_url(download_url, http)

        # Download the actual bundle from CDN. A transport failure at
        # any point (connect, status check, mid-stream) is wrapped
        # categorically: requests exception text embeds the request
        # URL, and a bundle URL is signed (md5/expires/token query
        # parameters), the credential class the downloader and api
        # modules wrap. "from None" is deliberate: the cause's own
        # message is where the URL lives, so a suppressed context keeps
        # it out of any traceback that prints the chain.
        bundle_path = tmp_path / "bundle.7z"
        try:
            response = requests.get(cdn_url, stream=True)
            response.raise_for_status()
            with open(bundle_path, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        # Not a secret. CodeQL propagates the signed bundle
                        # URL's taint into the response body, so writing the
                        # downloaded archive looks like storing a credential
                        # in clear text. The archive is the payload, not the
                        # URL, and it lands in a private TemporaryDirectory
                        # that is removed on exit.
                        f.write(chunk)
        except requests.RequestException as e:
            raise ManifestError(
                f"manifest download failed: {_transport_reason(e)}"
            ) from None

        # Extract the bundle
        extract_dir = tmp_path / "extracted"
        extract_dir.mkdir()
        try:
            extract_archive(bundle_path, extract_dir)
        except Exception as e:
            raise ManifestError(f"Failed to extract collection bundle: {exception_reason(e)}")

        # Find and parse collection.json
        collection_json = _find_collection_json(extract_dir)
        if collection_json is None:
            raise ManifestError(
                "collection.json not found in bundle. "
                f"Contents: {[p.name for p in extract_dir.rglob('*') if p.is_file()]}"
            )

        try:
            with open(collection_json) as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            raise ManifestError(f"Failed to parse collection.json: {exception_reason(e)}")

        return _parse_collection_json(data)


def _resolve_download_url(api_url: str, session: requests.Session) -> str:
    """Resolve a Nexus download_link endpoint to a CDN URL.

    Every failure is categorical: transport errors and malformed
    response bodies surface as ManifestError text that never carries
    the request URL (which can hold signing parameters) or the api
    path the caller passed in.
    """
    # Same categorical wrap as the bundle fetch: a transport failure's
    # text embeds the request URL and must never surface.
    try:
        response = session.get(api_url)
        response.raise_for_status()
    except requests.RequestException as e:
        raise ManifestError(
            f"manifest download failed: {_transport_reason(e)}"
        ) from None

    # The body-parse and link-extraction region gets the same wrap: a
    # non-JSON body raises requests.JSONDecodeError (itself a
    # RequestException) and a differently shaped body raises
    # AttributeError/KeyError/TypeError. None of these may reach the
    # ManifestError-only service callers as a raw traceback. The empty
    # links case raises ManifestError inside the try on purpose; it is
    # not in the except tuple, so it propagates untouched. "from None"
    # everywhere: a cause message is a foreign body snippet or decoder
    # line, never useful here, and must not ride along in a traceback.
    try:
        data = response.json()
        links = data.get("download_links", [])
        if not links:
            raise ManifestError(
                "manifest download failed: no download links returned"
            )
        link = links[0]["URI"]
    except (requests.RequestException, ValueError, AttributeError,
            IndexError, KeyError, TypeError):
        raise ManifestError(
            "manifest download failed: malformed response"
        ) from None
    if not isinstance(link, str) or not link.strip():
        raise ManifestError("manifest download failed: malformed response")
    return link.strip()


def _find_collection_json(extract_dir: Path) -> Path | None:
    """Find collection.json in extracted bundle (may be nested)."""
    for path in extract_dir.rglob("collection.json"):
        return path
    return None


def _parse_collection_json(data: dict[str, Any]) -> CollectionManifest:
    """Parse collection.json into a CollectionManifest."""
    # Extract mod rules (before/after/requires/conflicts between mods)
    mod_rules = data.get("modRules", [])

    # Extract plugin rules (load before/after between plugins)
    plugin_rules = data.get("pluginRules", [])

    # Build mod_id -> phase mapping and logicalFilename -> modId lookup
    mod_phases: dict[int, int] = {}
    logical_name_to_mod_id: dict[str, int] = {}
    mod_choices: dict[int, dict] = {}
    for mod_entry in data.get("mods", []):
        source = mod_entry.get("source", {})
        mod_id = source.get("modId")
        phase = mod_entry.get("phase", 0)
        if mod_id is not None:
            mod_phases[int(mod_id)] = int(phase)
            # Map logicalFilename to modId for resolving mod rules
            logical = source.get("logicalFilename", "")
            if logical:
                logical_name_to_mod_id[logical] = int(mod_id)

        choices = mod_entry.get("choices")
        if choices and mod_id is not None:
            mod_choices[int(mod_id)] = choices

    # Plugin load order: prefer "loadOrder" (has actual ESM/ESP entries with
    # enabled status) over "plugins" (often empty)
    load_order = data.get("loadOrder", [])
    plugins_raw = data.get("plugins", [])

    plugins: list[dict[str, Any]] = []
    if load_order:
        # loadOrder entries: {"enabled": true, "id": "foo.esm", "name": "foo.esm", ...}
        for entry in load_order:
            # loadOrder entries are either a dict ({name, enabled}) or a
            # bare plugin filename string. The string form shows up in
            # community collections and used to crash the parser.
            if isinstance(entry, str):
                plugins.append({"filename": entry, "enabled": True})
            elif isinstance(entry, dict):
                plugins.append({
                    "filename": entry.get("name", entry.get("id", "")),
                    "enabled": entry.get("enabled", True),
                })
    elif plugins_raw:
        # Fallback to plugins array if loadOrder is empty
        plugins = plugins_raw

    return CollectionManifest(
        mod_rules=mod_rules,
        plugins=plugins,
        plugin_rules=plugin_rules,
        mod_phases=mod_phases,
        logical_name_to_mod_id=logical_name_to_mod_id,
        mod_choices=mod_choices,
    )
