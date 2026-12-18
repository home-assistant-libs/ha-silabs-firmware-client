"""Firmware update client."""

from __future__ import annotations

import asyncio
import logging

from aiohttp import ClientSession
from packaging.version import Version
from yarl import URL

from .models import FirmwareManifest, FirmwareMetadata

_LOGGER = logging.getLogger(__name__)


class ManifestMissing(Exception):
    """Manifest is missing from the GitHub release."""


class FirmwareUpdateClient:
    """Client to manage firmware updates."""

    def __init__(
        self, url: str, session: ClientSession, *, prerelease: bool = False
    ) -> None:
        """Initialize the firmware update client."""
        self.url = url
        self.session = session

        self._prerelease = prerelease
        self._manifest: FirmwareManifest | None = None
        self._latest_release_url: str | None = None

    def update_prerelease(self, prerelease: bool) -> None:
        """Update whether to include prereleases."""
        self._prerelease = prerelease

    async def async_update_data(self) -> FirmwareManifest:
        async with self.session.get(
            self.url,
            headers={"X-GitHub-Api-Version": "2022-11-28"},
            raise_for_status=True,
        ) as rsp:
            releases = await rsp.json()

        if self._prerelease:
            filtered_releases = releases
        else:
            # Ignore prereleases if we aren't opted in
            filtered_releases = [r for r in releases if not r["prerelease"]]

        # Pick the latest release
        sorted_releases = sorted(
            filtered_releases,
            key=lambda r: Version(r["tag_name"]),
            reverse=True,
        )

        if not sorted_releases:
            # The releases API occasionally answers with an empty list. Keep serving
            # the previous manifest rather than leaving the caller with nothing.
            if self._manifest is not None:
                _LOGGER.debug("No releases found, reusing the previous manifest")
                return self._manifest

            raise ManifestMissing("No GitHub releases found")

        obj = sorted_releases[0]

        release_url = obj["html_url"]

        if release_url == self._latest_release_url and self._manifest is not None:
            return self._manifest

        try:
            manifest_asset = next(
                a for a in obj["assets"] if a["name"] == "manifest.json"
            )
        except StopIteration as exc:
            # Firmware builds take the better part of an hour, so a release exists for
            # a while before its assets finish uploading. The previous manifest is
            # still perfectly usable in the meantime, so keep serving it rather than
            # leaving the caller with nothing. `_latest_release_url` is deliberately
            # left alone so that the next poll picks up the assets once they land.
            if self._manifest is not None:
                _LOGGER.debug(
                    "Release %s has no manifest yet, reusing the previous one",
                    release_url,
                )
                return self._manifest

            raise ManifestMissing(
                "GitHub release assets haven't been uploaded yet"
            ) from exc

        # Within the metadata, download the `manifest.json` file
        async with self.session.get(
            manifest_asset["browser_download_url"], raise_for_status=True
        ) as rsp:
            manifest_obj = await rsp.json(content_type=None)

        manifest = FirmwareManifest.from_json(
            manifest_obj,
            url=URL(manifest_asset["browser_download_url"]),
            html_url=URL(release_url),
        )

        # Only set the release URL down here to make sure that we don't invalidate
        # future requests if an exception is raised halfway through this method
        self._manifest = manifest
        self._latest_release_url = release_url

        return self._manifest

    async def async_fetch_firmware(self, meta: FirmwareMetadata) -> bytes:
        """Fetch the firmware file."""
        async with self.session.get(meta.url, raise_for_status=True) as rsp:
            data = await rsp.read()

        await asyncio.get_running_loop().run_in_executor(
            None, meta.validate_firmware, data
        )

        return data
