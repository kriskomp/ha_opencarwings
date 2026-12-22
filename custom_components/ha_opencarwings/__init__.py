from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

DOMAIN = "ha_opencarwings"
PLATFORMS = ["sensor", "binary_sensor", "switch", "number", "device_tracker", "button"]

# default: 15 minutes
DEFAULT_SCAN_INTERVAL_MIN = 15
# 0 = off. Minutes between "Refresh data" commands while the car is charging.
DEFAULT_CHARGING_REFRESH_MIN = 0
# 0 = off. Minutes of silence after which a parked car is asked for data (hours or days).
DEFAULT_IDLE_REFRESH_MIN = 0
DEFAULT_DRIVING_CHECK_MIN = 0
# Live updates over WebSocket (on by default); REST stays as a slow safety poll.
DEFAULT_USE_WEBSOCKET = True
SAFETY_POLL_MIN = 30

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from .api import get_client
    from .util import CarData
    import opencarwings_client
    from opencarwings_client import CarSerializerList, ApiException, Car
    from typing import List
    import asyncio
    from datetime import timedelta

    """Set up the OpenCARWINGS integration from a config entry with a DataUpdateCoordinator."""
    hass.data.setdefault(DOMAIN, {})

    # Respect configured API base URL (options override initial data)
    opts = getattr(entry, "options", {}) or {}
    base_url = opts.get("api_base_url", entry.data.get("api_base_url"))
    api_token = opts.get("api_token", entry.data.get("api_token"))
    client = await hass.async_add_executor_job(get_client, hass, base_url, api_token)

    # Ensure base_url is accessible on the client instance (helps tests and some clients)
    if base_url:
        # set both common attribute names
        try:
            setattr(client, "base_url", base_url)
            setattr(client, "_base", base_url)
        except Exception:
            pass

    # Store client in hass.data under the entry id
    hass.data[DOMAIN][entry.entry_id] = {"client": client}

    async def _enrich_cars_with_details(cars: List[CarData]) -> List[CarData]:
        """Enrich lite car objects (from /api/car/) with detail fetched by VIN."""
        if not isinstance(cars, list) or not cars:
            return cars

        cars_api = opencarwings_client.CarsApi(client)
        tasks = []
        by_vin: dict[str, CarData] = {}
        for c in cars:
            by_vin[str(c.vin)] = c
            tasks.append(cars_api.api_car_read(str(c.vin)))

        if not tasks:
            return cars

        details = await asyncio.gather(*tasks, return_exceptions=True)

        for d in details:
            if isinstance(d, Exception) or not isinstance(d, Car):
                continue
            vin = d.vin
            if not vin:
                continue
            vin = str(vin)
            by_vin[vin].car_detail = d

        # Preserve list order
        out: List[CarData] = []
        for c in cars:
            if c.vin:
                out.append(by_vin.get(str(c.vin), c))
            else:
                out.append(c)

        return out

    async def _async_update_data() -> List[CarData]:
        """Fetch data from API."""
        try:
            cars_api = opencarwings_client.CarsApi(client)
            # Prefer dedicated helper if available
            cars_list: List[CarSerializerList] = await cars_api.api_car_list()

            cars = [CarData(vin=x.vin, list_car=x) for x in cars_list]

            # Try to enrich with detail endpoint (to get odometer, versions, etc.)
            try:
                cars = await _enrich_cars_with_details(cars)
            except Exception as err:
                _LOGGER.exception(err)
                _LOGGER.error("Could not enrich car list with details: %s", err)

            return cars
        except ApiException as err:
            raise UpdateFailed(err)
        except Exception as err:  # pragma: no cover - network or unexpected
            raise UpdateFailed(err)

    # Determine scan interval from options (or fallback to default)
    scan_min = opts.get("scan_interval", entry.data.get("scan_interval", DEFAULT_SCAN_INTERVAL_MIN))

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=f"{DOMAIN}_{entry.entry_id}",
        update_method=_async_update_data,
        update_interval=timedelta(minutes=int(scan_min)),
    )

    # store coordinator
    hass.data[DOMAIN][entry.entry_id]["coordinator"] = coordinator

    # Do initial refresh to populate data
    try:
        await coordinator.async_config_entry_first_refresh()
        hass.data[DOMAIN][entry.entry_id]["cars"] = coordinator.data or []
    except ApiException as err:
        _LOGGER.error(err)
        hass.config_entries.async_start_reauth(entry.entry_id)
        return False
    except Exception:
        # Log the error but continue setup so platforms can use cached data if available
        _LOGGER.exception("Error while initializing OpenCARWINGS coordinator during setup")
        hass.data[DOMAIN][entry.entry_id]["cars"] = hass.data[DOMAIN][entry.entry_id].get("cars", [])
        # Don't abort setup; proceed to forward platforms so entity platforms can be set up
        pass

    # A/C state kept between a command and the car's report (see ac.py)
    from .ac import AcController

    ac = AcController(hass, entry.entry_id)
    hass.data[DOMAIN][entry.entry_id]["ac"] = ac
    if hasattr(entry, "async_on_unload"):
        entry.async_on_unload(ac.cancel_all)

    # Tidy registry leftovers of earlier versions before the platforms register their entities
    from .cleanup import run_cleanup

    from .vehicle import cabin_temp_supported

    cars_now = [c for c in (coordinator.data or []) if c.vin]
    no_cabin_temp = [
        str(c.vin) for c in cars_now
        if cabin_temp_supported(getattr(c.get_latest_car(), "tcu_ver", None)) is False
    ]
    run_cleanup(hass, entry.entry_id, [str(c.vin) for c in cars_now], no_cabin_temp)

    # Thresholds the refresh logic and the Status sensor read (options; see freshness.py for the defaults)
    from .freshness import DEFAULT_COMMAND_TIMEOUT_SECONDS, DEFAULT_DRIVING_STALE_MINUTES

    entry_store = hass.data[DOMAIN][entry.entry_id]
    entry_store["command_timeout_s"] = int(
        opts.get("command_timeout_s", entry.data.get("command_timeout_s", DEFAULT_COMMAND_TIMEOUT_SECONDS))
        or DEFAULT_COMMAND_TIMEOUT_SECONDS
    )
    entry_store["driving_stale_min"] = int(
        opts.get("driving_stale_min", entry.data.get("driving_stale_min", DEFAULT_DRIVING_STALE_MINUTES))
        or DEFAULT_DRIVING_STALE_MINUTES
    )

    coordinator.push_connected = False
    await _async_setup_websocket(hass, entry, coordinator, opts, base_url, api_token, scan_min)

    # Forward setup to platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Periodic "Refresh data" while the car is charging (off by default)
    charging_min = int(opts.get("charging_refresh_interval", entry.data.get("charging_refresh_interval", DEFAULT_CHARGING_REFRESH_MIN)) or 0)
    if charging_min > 0:
        from homeassistant.helpers.event import async_track_time_interval
        from .charging_refresh import ChargingRefresh

        runner = ChargingRefresh(hass, entry.entry_id, charging_min)
        hass.data[DOMAIN][entry.entry_id]["charging_refresh"] = runner
        unsub = async_track_time_interval(hass, runner.async_tick, timedelta(minutes=charging_min))
        if hasattr(entry, "async_on_unload"):
            entry.async_on_unload(unsub)

    # Occasional "check on the parked car" command (off by default)
    idle_min = int(opts.get("idle_refresh_interval", entry.data.get("idle_refresh_interval", DEFAULT_IDLE_REFRESH_MIN)) or 0)
    if idle_min > 0:
        from homeassistant.helpers.event import async_track_time_interval
        from .charging_refresh import IDLE_CHECK_MINUTES, IdleRefresh

        idle = IdleRefresh(hass, entry.entry_id, idle_min)
        hass.data[DOMAIN][entry.entry_id]["idle_refresh"] = idle
        unsub_idle = async_track_time_interval(hass, idle.async_tick, timedelta(minutes=IDLE_CHECK_MINUTES))
        if hasattr(entry, "async_on_unload"):
            entry.async_on_unload(unsub_idle)

    # "Is it still driving?" question to a car that reports driving (off by default)
    driving_min = int(opts.get("driving_check_interval", entry.data.get("driving_check_interval", DEFAULT_DRIVING_CHECK_MIN)) or 0)
    if driving_min > 0:
        from homeassistant.helpers.event import async_track_time_interval
        from .charging_refresh import DrivingCheck

        driving = DrivingCheck(hass, entry.entry_id, driving_min)
        hass.data[DOMAIN][entry.entry_id]["driving_check"] = driving
        unsub_driving = async_track_time_interval(hass, driving.async_tick, timedelta(minutes=driving_min))
        if hasattr(entry, "async_on_unload"):
            entry.async_on_unload(unsub_driving)

    # Options (scan interval, charging refresh, freshness threshold) apply after a reload
    if hasattr(entry, "add_update_listener") and hasattr(entry, "async_on_unload"):
        async def _async_options_updated(hass_: HomeAssistant, updated: ConfigEntry) -> None:
            await hass_.config_entries.async_reload(updated.entry_id)

        entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    _LOGGER.info("OpenCARWINGS setup complete for %s", entry.title)
    return True


async def _async_setup_websocket(hass, entry, coordinator, opts, base_url, api_token, scan_min) -> None:
    """Start the live connection; REST polling slows down while it is up."""
    from datetime import timedelta

    use_ws = opts.get("use_websocket", entry.data.get("use_websocket", DEFAULT_USE_WEBSOCKET))
    if not use_ws or not api_token:
        return
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    from .api import DEFAULT_API_BASE
    from .charging_refresh import store_car
    from .connection import ConnectionWatch
    from .websocket import OcwWebSocket

    normal = timedelta(minutes=int(scan_min))
    safety = timedelta(minutes=max(SAFETY_POLL_MIN, int(scan_min)))

    def _on_car(car) -> None:
        store_car(coordinator, str(car.vin), car)

    async def _on_resync() -> None:
        await coordinator.async_refresh()

    watch: ConnectionWatch | None = None

    def _on_state(connected: bool) -> None:
        coordinator.push_connected = connected
        coordinator.update_interval = safety if connected else normal
        coordinator.async_update_listeners()
        if watch is not None:
            watch.on_state(connected)

    def _on_auth_failed() -> None:
        entry.async_start_reauth(hass)

    def _on_alert(data: dict) -> None:
        hass.bus.async_fire(f"{DOMAIN}_alert", {"entry_id": entry.entry_id, **data})
        ac = hass.data[DOMAIN].get(entry.entry_id, {}).get("ac")
        if ac is not None:
            ac.handle_alert(data)

    ws = OcwWebSocket(
        async_get_clientsession(hass),
        base_url or DEFAULT_API_BASE,
        api_token,
        on_car=_on_car,
        on_resync=_on_resync,
        on_state=_on_state,
        on_auth_failed=_on_auth_failed,
        on_alert=_on_alert,
    )
    hass.data[DOMAIN][entry.entry_id]["websocket"] = ws
    watch = ConnectionWatch(hass, entry.entry_id, ws)
    watch.start()  # not connected yet: the grace period starts now
    if hasattr(entry, "async_on_unload"):
        # Unload callbacks run last-in-first-out: stop the socket last, so the watch is closed before the socket
        # reports "disconnected" (the watch also ignores events after close, whatever the order).
        entry.async_on_unload(ws.stop)
        entry.async_on_unload(watch.close)
    if hasattr(hass, "async_create_background_task"):
        ws.start(lambda coro: hass.async_create_background_task(coro, f"{DOMAIN}_websocket"))
    else:  # minimal test stubs
        ws.start(hass.async_create_task)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Unload platforms
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    # Remove stored data
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unload_ok
