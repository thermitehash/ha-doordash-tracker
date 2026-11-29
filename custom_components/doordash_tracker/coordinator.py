"""Polling coordinator for DoorDash Tracker."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path

import aiohttp
from yarl import URL

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import DOMAIN, MAX_TRACK_TIME, POLL_INTERVAL, TERMINAL_HOLD, USER_AGENT
from .parser import (
    STATE_ERROR,
    STATE_IDLE,
    extract_code,
    extract_code_from_page,
    extract_order_online,
    extract_short_link,
    order_online_url,
    page_summary,
    parse,
    tracking_url,
)

_LOGGER = logging.getLogger(__name__)

# Written only while debug logging is on, so a real page can be inspected.
DEBUG_PAGE_FILE = "doordash_tracker_last_page.html"

IDLE = {"state": STATE_IDLE, "label": "", "detail": "", "eta": "", "destination": ""}

HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}


async def resolve_short_link(
    session: aiohttp.ClientSession, link: str
) -> tuple[str | None, str | None]:
    """Follow a short link. Returns (Drive urlCode, order.online order ID).

    At most one is set; both are None if neither is found. They are taken from
    the redirect chain first, then from the page.
    """
    try:
        async with session.get(
            link, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)
        ) as resp:
            hops = [str(h.url) for h in resp.history]
            hops += [h.headers.get("Location", "") for h in resp.history]
            hops.append(str(resp.url))
            _LOGGER.debug(
                "Short link redirect hosts: %s",
                [URL(h).host for h in hops if h],
            )
            for hop in hops:
                if order_id := extract_order_online(hop):
                    return None, order_id
                if code := extract_code(hop):
                    return code, None
            if resp.status != 200:
                _LOGGER.debug("Short link ended at HTTP %s", resp.status)
                return None, None
            raw = await resp.text()
            if order_id := extract_order_online(raw):
                return None, order_id
            return extract_code_from_page(raw), None
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        _LOGGER.debug("Short link fetch failed: %s", err)
        return None, None


class DoorDashCoordinator(DataUpdateCoordinator[dict]):
    """Fetches the tracking page while a URL is set; idles otherwise."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=POLL_INTERVAL,
        )
        self.url_value: str = ""
        self.url_code: str | None = None
        self.url_order: str | None = None
        self.url_short: str | None = None
        self.started: datetime | None = None
        self._terminal_since: datetime | None = None

    def set_url(self, value: str) -> None:
        """Set (or clear) the tracking link."""
        order_id = extract_order_online(value)
        code = extract_code(value)
        short = None if (code or order_id) else extract_short_link(value)
        found = bool(code or order_id or short)
        self.url_value = value if found else ""
        self.url_code = code
        self.url_order = order_id
        self.url_short = short
        self.started = dt_util.utcnow() if found else None
        self._terminal_since = None

    def _clear(self) -> dict:
        self.set_url("")
        return dict(IDLE)

    @callback
    def async_stop(self) -> None:
        """Stop tracking now: clear the link and push idle to every entity."""
        _LOGGER.debug("Tracking stopped by request")
        self.async_set_updated_data(self._clear())

    @property
    def tracking(self) -> bool:
        """True once the link has led to a page to poll."""
        return bool(self.url_code or self.url_order)

    async def _async_update_data(self) -> dict:
        if not (self.url_code or self.url_order or self.url_short):
            return dict(IDLE)

        now = dt_util.utcnow()
        if self.started and now - self.started > MAX_TRACK_TIME:
            _LOGGER.debug("Max tracking time reached; clearing link")
            return self._clear()

        if not self.tracking:
            code, order_id = await resolve_short_link(
                async_get_clientsession(self.hass), self.url_short
            )
            if code:
                _LOGGER.debug("Short link resolved to a Drive tracking code")
            elif order_id:
                _LOGGER.debug("Short link resolved to an order.online order")
            self.url_code, self.url_order = code, order_id

        if self.url_code:
            result = await self._fetch(tracking_url(self.url_code))
        elif self.url_order:
            result = await self._fetch(order_online_url(self.url_order), order_online=True)
        else:
            result = {
                **IDLE,
                "state": STATE_ERROR,
                "detail": "short link did not lead to a tracking page",
            }

        if result["state"] in ("4", STATE_ERROR):
            if self._terminal_since is None:
                self._terminal_since = now
            elif now - self._terminal_since > TERMINAL_HOLD:
                _LOGGER.debug("Terminal state held %s; clearing link", TERMINAL_HOLD)
                return self._clear()
        else:
            self._terminal_since = None

        return result

    async def _fetch(self, url: str, order_online: bool = False) -> dict:
        session = async_get_clientsession(self.hass)
        kind = "order.online" if order_online else "Drive"
        try:
            async with session.get(
                url,
                headers=HEADERS,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                status = resp.status
                raw = await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            return {**IDLE, "state": STATE_ERROR, "detail": f"fetch failed: {err}"}

        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug("%s page HTTP %s: %s", kind, status, page_summary(raw))
            await self._save_debug_page(raw)

        if status != 200:
            return {**IDLE, "state": STATE_ERROR, "detail": f"HTTP {status}"}

        parsed = parse(raw)
        if parsed is None:
            detail = (
                "order.online page not supported yet"
                if order_online
                else "no step found (expired link or bot check)"
            )
            return {**IDLE, "state": STATE_ERROR, "detail": detail}
        if eta_utc := parsed.pop("eta_utc", ""):
            if when := dt_util.parse_datetime(eta_utc):
                local = dt_util.as_local(when)
                parsed["eta"] = f"{local.hour % 12 or 12}:{local.minute:02d} " + (
                    "AM" if local.hour < 12 else "PM"
                )
        return parsed

    async def _save_debug_page(self, raw: str) -> None:
        """Write the last fetched page to the config folder (debug only)."""
        path = Path(self.hass.config.path(DEBUG_PAGE_FILE))
        try:
            await self.hass.async_add_executor_job(path.write_text, raw, "utf-8")
        except OSError as err:
            _LOGGER.debug("Could not save %s: %s", path, err)
