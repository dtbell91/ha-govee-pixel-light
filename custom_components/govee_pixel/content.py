"""What can be shown: image / weather / text / animation.

Each kind has a voluptuous schema for its options (shared by the show_* actions and playlist
items) and is turned into a renderer at display time, so playlist items such as weather are
redrawn with fresh data every time they come round.
"""
from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import animations, payload
from .const import (
    ATTR_ANIMATION, ATTR_BACKGROUND, ATTR_COLOR, ATTR_COLOR_EFFECT, ATTR_CONDITION, ATTR_FIT, ATTR_FORECAST,
    ATTR_FRAME_DURATION, ATTR_IMAGE_ENTITY, ATTR_IMAGE_PATH, ATTR_IMAGE_URL, ATTR_MAX_FRAMES, ATTR_MESSAGE, ATTR_MOTION,
    ATTR_RESAMPLE, ATTR_SIZE, ATTR_SPARKLES, ATTR_TEMPERATURE, ATTR_TEMPERATURE_UNIT, ATTR_WEATHER_BACKGROUND,
    ATTR_WEATHER_ENTITY, MAX_SOURCE_BYTES,
)

_LOGGER = logging.getLogger(__name__)

KIND_IMAGE = "image"
KIND_WEATHER = "weather"
KIND_TEXT = "text"
KIND_ANIMATION = "animation"
KIND_CLOCK = "clock"  # drawn live on lights running pixeld (keeps its own time)
KIND_CALENDAR = "calendar"  # upcoming events (reminders); nothing to show without events
KIND_NOW_PLAYING = "now_playing"  # album art + scrolling title while a media player plays
# Weather scenes drawn live by pixeld from the weather data (falling back to the weather / forecast animations
# where the light can't draw them: Govee's firmware, older pixeld builds).
KIND_WEATHER_LIVE = "weather_live"
KIND_FORECAST_LIVE = "forecast_live"
# Christmas and New Year scenes drawn live by pixeld (the tree, advent calendar, Santa's sleigh, the fireplace, the
# elf, fireworks), different every day of December.
KIND_FESTIVE = "festive"

ATTR_CALENDAR_ENTITY = "calendar_entity"
ATTR_HOURS = "hours"
ATTR_MEDIA_PLAYER = "media_player_entity"
ATTR_THIS_ROOM_ONLY = "this_room_only"  # now_playing: only when playing in the light's area ...
ATTR_AREAS = "areas"  # ... or in these areas (e.g. an open-plan space split into several HA areas)


class NothingToShow(HomeAssistantError):
    """The item has nothing to show right now (no events, nothing playing): leave it out of the rotation."""
CLOCK_DATES = ["weekday_day", "day_month", "month_day", "none"]
# pixeld: where the weather scene and the details (info pages, or the time) go: the scene on top and the details under
# it, the details on top, or the scene filling the panel with the details drawn over it
LAYOUTS = ["bottom", "top", "overlay"]

RGB = vol.All(vol.Coerce(tuple), vol.ExactSequence((cv.byte, cv.byte, cv.byte)))

IMAGE_OPTIONS = {
    vol.Exclusive(ATTR_IMAGE_PATH, "source"): cv.string,
    vol.Exclusive(ATTR_IMAGE_URL, "source"): cv.url,
    vol.Exclusive(ATTR_IMAGE_ENTITY, "source"): cv.entity_id,
    vol.Optional(ATTR_FIT, default=payload.FIT_CONTAIN): vol.In(
        [payload.FIT_CONTAIN, payload.FIT_COVER, payload.FIT_STRETCH]),
    vol.Optional(ATTR_RESAMPLE, default="lanczos"): vol.In(list(payload.RESAMPLE)),
    vol.Optional(ATTR_BACKGROUND, default=[0, 0, 0]): RGB,
    vol.Optional(ATTR_FRAME_DURATION): vol.All(
        vol.Coerce(int), vol.Range(payload.MIN_DURATION_MS, payload.MAX_DURATION_MS)),
    vol.Optional(ATTR_MAX_FRAMES, default=payload.MAX_FRAMES): vol.All(
        vol.Coerce(int), vol.Range(1, payload.MAX_FRAMES)),
}

WEATHER_OPTIONS = {
    vol.Optional(ATTR_WEATHER_ENTITY): cv.entity_domain("weather"),
    vol.Optional(ATTR_CONDITION): cv.string,
    vol.Optional(ATTR_TEMPERATURE): vol.Coerce(float),
    vol.Optional(ATTR_TEMPERATURE_UNIT): vol.In(["°C", "°F"]),
    vol.Optional(ATTR_FORECAST, default=False): cv.boolean,
}

TEXT_OPTIONS = {
    vol.Required(ATTR_MESSAGE): cv.string,
    vol.Optional(ATTR_COLOR): RGB,
    vol.Optional(ATTR_BACKGROUND, default=[0, 0, 0]): RGB,
    vol.Optional(ATTR_SIZE, default="large"): vol.In(["large", "small"]),
    vol.Optional(ATTR_FRAME_DURATION, default=50): vol.All(
        vol.Coerce(int), vol.Range(payload.MIN_DURATION_MS, 1000)),
    vol.Optional(ATTR_COLOR_EFFECT): vol.In(animations.TEXT_COLOR_EFFECTS),
    vol.Optional(ATTR_MOTION, default="none"): vol.In(animations.TEXT_MOTIONS),
    vol.Optional(ATTR_SPARKLES, default=False): cv.boolean,
}

ANIMATION_OPTIONS = {
    vol.Required(ATTR_ANIMATION): vol.In(list(animations.SCENES)),
}

CLOCK_OPTIONS = {
    vol.Optional("hour12", default=False): cv.boolean,
    vol.Optional("date", default="weekday_day"): vol.In(CLOCK_DATES),
    vol.Optional(ATTR_COLOR): RGB,
    vol.Optional("seconds", default=False): cv.boolean,
    # pixeld: the live weather scene behind the time, from this weather entity (left out: the one a weather_live
    # item in the same playlist uses); weather_background: false for a plain black background
    vol.Optional(ATTR_WEATHER_ENTITY): cv.entity_domain("weather"),
    vol.Optional(ATTR_WEATHER_BACKGROUND, default=True): cv.boolean,
    vol.Optional("lights", default=False): cv.boolean,  # fairy lights across the weather sky
    vol.Optional("layout", default="bottom"): vol.In(LAYOUTS),  # with the weather behind the time
}

# The weather card's info pages (pixeld), in their default order.
WEATHER_PAGES = ["temperature", "warnings", "high_low", "feels_like", "rain", "wind", "uv", "fire", "sun"]
PAGE_SECONDS = vol.All(vol.Coerce(float), vol.Range(1, 120))

WEATHER_LIVE_OPTIONS = {
    vol.Required(ATTR_WEATHER_ENTITY): cv.entity_domain("weather"),
    vol.Optional(ATTR_TEMPERATURE_UNIT): vol.In(["°C", "°F"]),
    vol.Optional("hour12", default=False): cv.boolean,  # sunrise / sunset times
    # found on the weather entity's device when left out (e.g. the Bureau of Meteorology's "… Hourly" entity
    # and "… Fire Danger 0" / "… Warnings" sensors)
    vol.Optional("hourly_entity"): cv.entity_domain("weather"),
    vol.Optional("fire_danger_entity"): cv.entity_domain("sensor"),
    vol.Optional("warnings_entity"): cv.entity_domain("sensor"),
    # how the info strip under the sky is shown: which pages, in what order, and for how long
    vol.Optional("pages"): vol.All(cv.ensure_list, [vol.In(WEATHER_PAGES)]),
    vol.Optional("page_seconds"): PAGE_SECONDS,
    vol.Optional("temp_seconds"): PAGE_SECONDS,
    vol.Optional("transition"): vol.All(vol.Coerce(float), vol.Range(0, 2)),
    vol.Optional("restart_pages", default=False): cv.boolean,
    vol.Optional("lights", default=False): cv.boolean,  # fairy lights strung across the top of the sky
    vol.Optional("layout", default="bottom"): vol.In(LAYOUTS),
}

FORECAST_LIVE_OPTIONS = {
    vol.Required(ATTR_WEATHER_ENTITY): cv.entity_domain("weather"),
    vol.Optional(ATTR_TEMPERATURE_UNIT): vol.In(["°C", "°F"]),
    vol.Optional("page_seconds"): PAGE_SECONDS,  # highs and lows, then days and rain chances
}

# The festive card's scenes (pixeld). Left out: the date's own (the elf and the advent calendar until Christmas,
# fireworks for New Year), in a different order each day.
FESTIVE_SCENES = ["tree", "advent", "sleigh", "fireplace", "elf", "fireworks"]

FESTIVE_OPTIONS = {
    vol.Optional("scenes"): vol.All(cv.ensure_list, [vol.In(FESTIVE_SCENES)]),
    vol.Optional("scene_seconds"): vol.All(vol.Coerce(float), vol.Range(3, 3600)),  # default 15
    vol.Optional(ATTR_MESSAGE): cv.string,  # scrolls along the bottom (left out: the day's greeting, if any)
    vol.Optional("message_color"): RGB,
    vol.Optional("stockings"): vol.All(vol.Coerce(int), vol.Range(0, 6)),  # on the mantel (default 4)
}

OPTIONS = {
    KIND_IMAGE: IMAGE_OPTIONS,
    KIND_WEATHER_LIVE: WEATHER_LIVE_OPTIONS,
    KIND_FORECAST_LIVE: FORECAST_LIVE_OPTIONS,
    KIND_WEATHER: WEATHER_OPTIONS,
    KIND_TEXT: TEXT_OPTIONS,
    KIND_ANIMATION: ANIMATION_OPTIONS,
    KIND_CLOCK: CLOCK_OPTIONS,
    KIND_FESTIVE: FESTIVE_OPTIONS,
}

CALENDAR_OPTIONS = {
    vol.Required(ATTR_CALENDAR_ENTITY): vol.All(cv.ensure_list, [cv.entity_domain("calendar")]),
    vol.Optional(ATTR_HOURS, default=24): vol.All(vol.Coerce(float), vol.Range(0.5, 24 * 14)),
    vol.Optional(ATTR_COLOR): RGB,
    vol.Optional(ATTR_SIZE, default="auto"): vol.In(["auto", "large"]),
}
NOW_PLAYING_OPTIONS = {
    # players to show, in order of preference; the first that's playing (in the room, if limited to it) is
    # shown. Limited to a room (areas / this_room_only), any other player playing there is shown too, so
    # the list can be left out.
    vol.Optional(ATTR_MEDIA_PLAYER, default=list): vol.All(cv.ensure_list, [cv.entity_domain("media_player")]),
    vol.Optional(ATTR_COLOR): RGB,
    vol.Optional(ATTR_THIS_ROOM_ONLY, default=False): cv.boolean,
    vol.Optional(ATTR_AREAS): vol.All(cv.ensure_list, [cv.string]),
}


def _players_or_room(data: dict) -> dict:
    if not data[ATTR_MEDIA_PLAYER] and not data.get(ATTR_AREAS) and not data[ATTR_THIS_ROOM_ONLY]:
        raise vol.Invalid(f"now_playing needs {ATTR_MEDIA_PLAYER}, {ATTR_AREAS} or {ATTR_THIS_ROOM_ONLY}")
    return data


OPTIONS[KIND_CALENDAR] = CALENDAR_OPTIONS
OPTIONS[KIND_NOW_PLAYING] = NOW_PLAYING_OPTIONS


def source_entities(hass: HomeAssistant, kind: str, data: dict) -> list[str]:
    """Entities whose changes should redraw an item of this kind."""
    if kind == KIND_WEATHER_LIVE:
        companions = weather_companions(hass, data)
        return [data[ATTR_WEATHER_ENTITY], *(e for e in companions.values() if e)]
    if kind == KIND_CLOCK and data.get(ATTR_WEATHER_ENTITY) and data.get(ATTR_WEATHER_BACKGROUND, True):
        return source_entities(hass, KIND_WEATHER_LIVE, {ATTR_WEATHER_ENTITY: data[ATTR_WEATHER_ENTITY]})
    if kind in (KIND_WEATHER, KIND_FORECAST_LIVE) and data.get(ATTR_WEATHER_ENTITY):
        return [data[ATTR_WEATHER_ENTITY]]
    if kind == KIND_CALENDAR:
        return list(data[ATTR_CALENDAR_ENTITY])
    if kind == KIND_NOW_PLAYING:
        return candidate_players(hass, data)
    if kind == KIND_IMAGE and data.get(ATTR_IMAGE_ENTITY, "").startswith("image."):
        return [data[ATTR_IMAGE_ENTITY]]
    return []


# Kinds that can have nothing to show (left out of the rotation then).
CONDITIONAL_KINDS = {KIND_CALENDAR, KIND_NOW_PLAYING}

# Kinds the light draws itself (pixeld cards) rather than Home Assistant rendering an image.
CARD_KINDS = {KIND_CLOCK, KIND_WEATHER_LIVE, KIND_FORECAST_LIVE, KIND_FESTIVE}
# ... and the pixeld card type each is drawn as (px/info "cards" lists the types a build draws).
CARD_TYPES = {KIND_CLOCK: "clock", KIND_WEATHER_LIVE: "weather", KIND_FORECAST_LIVE: "forecast",
              KIND_FESTIVE: "festive"}


def clock_card(hass: HomeAssistant, data: dict) -> dict:
    """pixeld card spec for a clock item, in Home Assistant's time zone."""
    card = {"type": "clock", "tz": hass.config.time_zone, "hour12": data.get("hour12", False),
            "date": data.get("date", "weekday_day"), "seconds": data.get("seconds", False)}
    if data.get("layout", "bottom") != "bottom":
        card["layout"] = data["layout"]
    if data.get(ATTR_COLOR):
        card["color"] = list(data[ATTR_COLOR])
    return card


_COMPASS = {d: i * 22.5 for i, d in enumerate(
    "N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW".split())}


_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


def _num(v: Any, digits: int = 1) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, digits) if math.isfinite(f) else None


def _bearing(v: Any) -> float | None:
    if isinstance(v, str) and v.strip().upper() in _COMPASS:
        return _COMPASS[v.strip().upper()]
    return _num(v, 0)


async def _forecasts(hass: HomeAssistant, entity_id: str, kind: str) -> list[dict]:
    """The entity's forecast of this kind ("daily", "hourly"), [] if it has none."""
    try:
        resp = await hass.services.async_call("weather", "get_forecasts", {"entity_id": entity_id, "type": kind},
                                              blocking=True, return_response=True)
    except HomeAssistantError as err:
        _LOGGER.debug("%s: no %s forecast: %s", entity_id, kind, err)
        return []
    return [f for f in (resp or {}).get(entity_id, {}).get("forecast", []) if isinstance(f, dict)]


def _local(hass: HomeAssistant, f: dict) -> datetime | None:
    from homeassistant.util import dt as dt_util

    if (when := dt_util.parse_datetime(str(f.get("datetime", "")))) is None:
        return None
    return dt_util.as_local(when)


def _compact(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None and v != ""}


_FEATURE_HOURLY = 2  # WeatherEntityFeature.FORECAST_HOURLY


def _has_hourly(hass: HomeAssistant, entity_id: str) -> bool:
    state = hass.states.get(entity_id)
    return bool(state and int(state.attributes.get("supported_features") or 0) & _FEATURE_HOURLY)


def weather_companions(hass: HomeAssistant, data: dict) -> dict[str, str | None]:
    """The entities a live weather item takes extra data from: an hourly forecast (the weather entity itself,
    or another weather entity on its device that has one), and fire danger and warnings sensors on its device.
    Options name them by hand."""
    from homeassistant.helpers import entity_registry as er

    entity_id = data[ATTR_WEATHER_ENTITY]
    found = {"hourly": data.get("hourly_entity") or (entity_id if _has_hourly(hass, entity_id) else None),
             "fire": data.get("fire_danger_entity"), "warnings": data.get("warnings_entity")}
    reg = er.async_get(hass)
    entry = reg.async_get(entity_id)
    if entry is None or entry.device_id is None or all(found.values()):
        return found
    for e in er.async_entries_for_device(reg, entry.device_id):
        if e.disabled_by is not None or e.entity_id == entity_id:
            continue
        uid = str(e.unique_id).lower()
        if found["hourly"] is None and e.domain == "weather" and _has_hourly(hass, e.entity_id):
            found["hourly"] = e.entity_id
        elif e.domain == "sensor" and found["fire"] is None and (
                uid.endswith("_0_fire_danger") or e.entity_id.endswith("_fire_danger_0")):
            found["fire"] = e.entity_id  # today's rating
        elif e.domain == "sensor" and found["warnings"] is None and (
                uid.endswith("_warnings") or e.entity_id.endswith("_warnings")):
            found["warnings"] = e.entity_id
    return found


def _hex_rgb(v: Any) -> list[int] | None:
    v = str(v or "").lstrip("#")
    if len(v) != 6:
        return None
    try:
        return [int(v[i:i + 2], 16) for i in (0, 2, 4)]
    except ValueError:
        return None


async def async_card(hass: HomeAssistant, kind: str, data: dict) -> dict:
    """pixeld card spec for a card item (clock, weather_live, forecast_live, festive), with the data it draws."""
    from homeassistant.util import dt as dt_util

    if kind == KIND_FESTIVE:
        return _compact({"type": "festive", "tz": hass.config.time_zone, "lat": round(hass.config.latitude, 2),
                         "lon": round(hass.config.longitude, 2), "scenes": data.get("scenes") or None,
                         "scene_seconds": data.get("scene_seconds"), "message": data.get(ATTR_MESSAGE),
                         "message_color": list(data["message_color"]) if data.get("message_color") else None,
                         "stockings": data.get("stockings")})
    if kind == KIND_CLOCK:
        card = clock_card(hass, data)
        if (entity_id := data.get(ATTR_WEATHER_ENTITY)) and data.get(ATTR_WEATHER_BACKGROUND, True):
            try:  # the sky behind the time; without it, still a clock
                sky = await async_card(hass, KIND_WEATHER_LIVE,
                                       {ATTR_WEATHER_ENTITY: entity_id, "lights": data.get("lights", False)})
            except HomeAssistantError as err:
                _LOGGER.debug("clock: no weather background: %s", err)
            else:
                card["weather"] = {k: v for k, v in sky.items() if k not in ("type", "tz")}
        return card
    entity_id = data[ATTR_WEATHER_ENTITY]
    state = hass.states.get(entity_id)
    if state is None or state.state in ("unavailable", "unknown"):
        raise HomeAssistantError(f"No current weather available ({entity_id})")
    a = state.attributes
    unit = data.get(ATTR_TEMPERATURE_UNIT) or a.get("temperature_unit") or hass.config.units.temperature_unit
    base = {"tz": hass.config.time_zone, "lat": round(hass.config.latitude, 2),
            "lon": round(hass.config.longitude, 2), "unit": unit}
    now = dt_util.now()
    daily = await _forecasts(hass, entity_id, "daily")

    if kind == KIND_FORECAST_LIVE:
        days = []
        for f in daily:
            if (when := _local(hass, f)) is not None and when.date() < now.date():
                continue
            if f.get("temperature") is None:
                continue
            days.append(_compact({
                "condition": f.get("condition") or "", "high": _num(f.get("temperature")),
                "low": _num(f.get("templow")), "chance": _num(f.get("precipitation_probability"), 0),
                "day": _WEEKDAYS[when.weekday()] if when else "",
                "today": bool(when and when.date() == now.date()) or None}))
            if len(days) == 3:
                break
        if not days:
            raise HomeAssistantError(f"{entity_id} returned no daily forecast")
        return _compact({"type": "forecast", **base, "days": days, "page_seconds": data.get("page_seconds")})

    card = {"type": "weather", **base, "hour12": data.get("hour12", False), "condition": state.state,
            "temperature": _num(a.get("temperature")), "apparent": _num(a.get("apparent_temperature")),
            "wind": _num(a.get("wind_speed"), 0), "wind_unit": a.get("wind_speed_unit"),
            "bearing": _bearing(a.get("wind_bearing")), "uv": _num(a.get("uv_index")),
            "cloud": _num(a.get("cloud_coverage"), 0), "precip_unit": a.get("precipitation_unit"),
            # how the info pages are shown
            "pages": data.get("pages"), "page_seconds": data.get("page_seconds"),
            "temp_seconds": data.get("temp_seconds"), "transition": data.get("transition"),
            "restart_pages": data.get("restart_pages") or None, "lights": data.get("lights") or None,
            "layout": data.get("layout") if data.get("layout", "bottom") != "bottom" else None}
    # today's high and low and rain from the daily forecast, if its first day is today
    today = next((f for f in daily[:2] if (w := _local(hass, f)) is not None and w.date() == now.date()), None)
    if today is None and daily and (w := _local(hass, daily[0])) is not None and w - now < timedelta(hours=12):
        today = daily[0]
    if today:
        card.update(high=_num(today.get("temperature")), low=_num(today.get("templow")),
                    chance=_num(today.get("precipitation_probability"), 0), precip=_num(today.get("precipitation")))
    companions = weather_companions(hass, data)
    # how hard it's raining (or snowing) now, and the UV index: the next hour's forecast
    hourly = await _forecasts(hass, companions["hourly"], "hourly") if companions["hourly"] else []
    if hourly := [f for f in hourly if (w := _local(hass, f)) is None or w > now - timedelta(hours=1)]:
        card["rate"] = _num(hourly[0].get("precipitation"))
        if card.get("uv") is None:
            card["uv"] = _num(hourly[0].get("uv_index"))
        if card.get("cloud") is None:
            card["cloud"] = _num(hourly[0].get("cloud_coverage"), 0)
        if card.get("chance") is None:
            chances = [c for f in hourly[:12] if (c := _num(f.get("precipitation_probability"), 0)) is not None]
            card["chance"] = max(chances) if chances else None
    # fire danger rating (e.g. "Moderate", in the Bureau's colours) and how many warnings are in force
    if companions["fire"] and (fire := hass.states.get(companions["fire"])) is not None and \
            fire.state not in ("unknown", "unavailable", "", "No Rating"):
        card["fire"] = fire.state
        card["fire_color"] = _hex_rgb(fire.attributes.get("color_fill"))
    if companions["warnings"] and (warn := hass.states.get(companions["warnings"])) is not None:
        try:
            card["warnings"] = int(float(warn.state)) or None
        except ValueError:
            pass
    return _compact(card)


def _check_image(data: dict) -> dict:
    if not any(k in data for k in (ATTR_IMAGE_PATH, ATTR_IMAGE_URL, ATTR_IMAGE_ENTITY)):
        raise vol.Invalid("give one of image_path, image_url or image_entity")
    return data


def _check_weather(data: dict) -> dict:
    if data.get(ATTR_FORECAST) and ATTR_WEATHER_ENTITY not in data:
        raise vol.Invalid("a forecast needs weather_entity")
    if ATTR_WEATHER_ENTITY not in data and (ATTR_CONDITION not in data or ATTR_TEMPERATURE not in data):
        raise vol.Invalid("give weather_entity, or both condition and temperature")
    return data


CHECKS: dict[str, Callable[[dict], dict]] = {KIND_IMAGE: _check_image, KIND_WEATHER: _check_weather,
                                             KIND_NOW_PLAYING: _players_or_room}


def options_schema(kind: str) -> vol.Schema:
    """Schema for one kind's options (no device_id), with cross-field checks."""
    schema = vol.Schema(OPTIONS[kind])
    return vol.All(schema, CHECKS[kind]) if kind in CHECKS else schema


Render = Callable[[payload.Size, int], list[payload.Frame]]


@dataclass
class Prepared:
    render: Render  # (matrix size, most frames the light takes) -> frames (blocking, run in the executor)
    background: tuple[int, int, int]
    label: str
    source: bytes | None = None  # original file, for sending a GIF unchanged when possible


def _generated(render: Callable[[int], animations.Frames]) -> Render:
    """Adapt a 32x32 animation renderer (given the most frames the light takes) to the target matrix size."""
    def run(size: payload.Size, max_frames: int) -> list[payload.Frame]:
        images, ms = render(max_frames)
        w, h = payload.dims(size)
        # Square art on a wide panel (H6631, 52x32) is centered, not stretched.
        fit = payload.FIT_STRETCH if w == h else payload.FIT_CONTAIN
        return payload.frames_from_images(((im, ms) for im in images), size=size, fit=fit,
                                          resample="nearest", max_frames=max_frames)
    return run


async def _read_body(resp: aiohttp.ClientResponse, limit: int) -> bytes:
    """The whole response body, up to limit + 1 bytes (`content.read(n)` returns only what has arrived)."""
    body = bytearray()
    async for chunk in resp.content.iter_chunked(64 * 1024):
        body += chunk
        if len(body) > limit:
            break
    return bytes(body)


async def _load_image(hass: HomeAssistant, data: dict) -> bytes:
    if path := data.get(ATTR_IMAGE_PATH):
        if not hass.config.is_allowed_path(path):
            raise ServiceValidationError(
                f"{path} is not in allowlist_external_dirs (files under /config/www and /media are allowed by default)")
        try:
            return await hass.async_add_executor_job(Path(path).read_bytes)
        except OSError as err:
            raise ServiceValidationError(f"Cannot read {path}: {err}") from err
    if url := data.get(ATTR_IMAGE_URL):
        try:
            async with async_get_clientsession(hass).get(url, timeout=aiohttp.ClientTimeout(total=30)) as r:
                r.raise_for_status()
                body = await _read_body(r, MAX_SOURCE_BYTES)
        except aiohttp.ClientError as err:
            raise HomeAssistantError(f"Cannot fetch {url}: {err}") from err
        if len(body) > MAX_SOURCE_BYTES:
            raise ServiceValidationError(f"{url} is larger than {MAX_SOURCE_BYTES} bytes")
        return body
    entity_id = data[ATTR_IMAGE_ENTITY]
    domain = entity_id.split(".", 1)[0]
    if domain == "camera":
        from homeassistant.components.camera import async_get_image
    elif domain == "image":
        from homeassistant.components.image import async_get_image
    else:
        raise ServiceValidationError(f"{entity_id} is not a camera or image entity")
    return (await async_get_image(hass, entity_id)).content


async def _prepare_image(hass: HomeAssistant, data: dict) -> Prepared:
    source = await _load_image(hass, data)
    background = tuple(data[ATTR_BACKGROUND])
    label = data.get(ATTR_IMAGE_PATH) or data.get(ATTR_IMAGE_URL) or data.get(ATTR_IMAGE_ENTITY)
    untouched = ATTR_FRAME_DURATION not in data and data[ATTR_MAX_FRAMES] == payload.MAX_FRAMES
    return Prepared(lambda size, _max_frames: payload.frames_from_image(
        source, size=size, fit=data[ATTR_FIT], resample=data[ATTR_RESAMPLE], background=background,
        duration=data.get(ATTR_FRAME_DURATION), max_frames=data[ATTR_MAX_FRAMES]), background, f"image {label}",
        source if untouched else None)


def _weather_frames(max_frames: int) -> int:
    """Smooth weather for pixeld; fewer frames, so a smaller download, for Govee's own firmware."""
    return animations.WEATHER_FRAMES if max_frames > payload.MAX_FRAMES else animations.WEATHER_FRAMES_STOCK


async def _prepare_weather(hass: HomeAssistant, data: dict) -> Prepared:
    condition, temperature = data.get(ATTR_CONDITION), data.get(ATTR_TEMPERATURE)
    unit = data.get(ATTR_TEMPERATURE_UNIT)
    entity_id = data.get(ATTR_WEATHER_ENTITY)
    if entity_id:
        if (state := hass.states.get(entity_id)) is None:
            raise ServiceValidationError(f"{entity_id} not found")
        condition = condition or state.state
        if temperature is None:
            temperature = state.attributes.get("temperature")
        unit = unit or state.attributes.get("temperature_unit")
    unit = unit or hass.config.units.temperature_unit

    if data.get(ATTR_FORECAST):
        try:
            resp = await hass.services.async_call(
                "weather", "get_forecasts", {"entity_id": entity_id, "type": "daily"},
                blocking=True, return_response=True)
        except HomeAssistantError as err:
            raise HomeAssistantError(f"{entity_id} has no daily forecast: {err}") from err
        days = [(f.get("condition", ""), f["temperature"], f.get("templow"))
                for f in (resp or {}).get(entity_id, {}).get("forecast", [])[:3] if f.get("temperature") is not None]
        if not days:
            raise HomeAssistantError(f"{entity_id} returned no daily forecast")
        return Prepared(_generated(lambda max_frames: animations.forecast(days, unit, _weather_frames(max_frames))),
                        (0, 0, 0), "forecast")

    if not condition or condition in ("unavailable", "unknown") or temperature is None:
        raise HomeAssistantError(f"No current weather available ({entity_id or 'condition/temperature'})")
    try:
        temperature = float(temperature)
    except (TypeError, ValueError) as err:
        raise ServiceValidationError(f"Temperature {temperature!r} is not a number") from err
    return Prepared(_generated(lambda max_frames: animations.weather(condition, temperature, unit,
                                                                     _weather_frames(max_frames))), (0, 0, 0),
                    f"weather {condition} {round(temperature)}")


async def _prepare_text(hass: HomeAssistant, data: dict) -> Prepared:
    color = tuple(data[ATTR_COLOR]) if ATTR_COLOR in data else None
    background = tuple(data[ATTR_BACKGROUND])
    return Prepared(_generated(lambda max_frames: animations.scrolling_text(
        data[ATTR_MESSAGE], color, background, data[ATTR_SIZE] == "large", data[ATTR_FRAME_DURATION], max_frames,
        data.get(ATTR_COLOR_EFFECT), data[ATTR_MOTION], data[ATTR_SPARKLES])),
        background, f"text {data[ATTR_MESSAGE]!r}")


async def _prepare_calendar(hass: HomeAssistant, data: dict) -> Prepared:
    from homeassistant.util import dt as dt_util

    now = dt_util.now()
    end = now + timedelta(hours=data[ATTR_HOURS])
    try:
        resp = await hass.services.async_call(
            "calendar", "get_events", {"entity_id": data[ATTR_CALENDAR_ENTITY], "start_date_time": now.isoformat(),
                                       "end_date_time": end.isoformat()}, blocking=True, return_response=True)
    except HomeAssistantError as err:
        raise HomeAssistantError(f"Cannot read {data[ATTR_CALENDAR_ENTITY]}: {err}") from err
    events = []
    for cal in (resp or {}).values():
        for ev in cal.get("events", []):
            all_day = "T" not in ev["start"]
            start = (dt_util.as_local(dt_util.start_of_local_day(dt_util.parse_date(ev["start"]))) if all_day
                     else dt_util.as_local(dt_util.parse_datetime(ev["start"])))
            events.append((start, all_day, ev.get("summary") or "event"))
    if not events:
        raise NothingToShow("no upcoming events")
    events.sort(key=lambda e: e[0])
    start, all_day, summary = events[0]
    day = (start.date() - now.date()).days
    when = "TDAY" if day <= 0 else "TMRW" if day == 1 else start.strftime("%a").upper()  # 4 chars fit
    time_label = "" if all_day else (start.strftime("%I").lstrip("0") + ("" if start.minute == 0 else start.strftime(":%M"))
                                     + start.strftime("%p")[0])
    same_day = [e[2] for e in events if e[0].date() == start.date()]
    summary = " & ".join(dict.fromkeys(same_day))  # e.g. bin collections: "Garbage & Recycling"
    if later := len(events) - len(same_day):
        summary = f"{summary} +{later}"
    color = tuple(data[ATTR_COLOR]) if data.get(ATTR_COLOR) else (255, 200, 60)
    return Prepared(_generated(lambda _: animations.reminder(start.day, when, time_label, summary, color,
                                                                    data.get(ATTR_SIZE, "auto"))), (0, 0, 0),
                    f"calendar {events[0][2]}")


async def _prepare_now_playing(hass: HomeAssistant, data: dict) -> Prepared:
    from homeassistant.helpers.network import NoURLAvailableError, get_url

    entity_id = next((e for e in data[ATTR_MEDIA_PLAYER] if (s := hass.states.get(e)) and s.state == "playing"),
                     None)
    if entity_id is None:
        raise NothingToShow("nothing is playing")
    state = hass.states.get(entity_id)
    title = state.attributes.get("media_title") or ""
    artist = state.attributes.get("media_artist") or state.attributes.get("media_album_artist") or ""
    art = None
    if picture := state.attributes.get("entity_picture"):
        try:
            url = picture if picture.startswith("http") else get_url(hass, prefer_external=False) + picture
            async with async_get_clientsession(hass).get(url, timeout=aiohttp.ClientTimeout(total=15)) as r:
                r.raise_for_status()
                art = await _read_body(r, MAX_SOURCE_BYTES)
        except (aiohttp.ClientError, asyncio.TimeoutError, NoURLAvailableError) as err:
            _LOGGER.debug("No artwork for %s: %s", entity_id, err)
    caption = " - ".join(x for x in (title, artist) if x).upper()
    color = tuple(data[ATTR_COLOR]) if data.get(ATTR_COLOR) else (255, 255, 255)

    def render(size: payload.Size, _max_frames: int) -> list[payload.Frame]:
        w, h = payload.dims(size)
        side = min(w, h)  # now_playing draws a square; a wide panel gets it centered
        cover = None
        if art:
            try:
                cover = payload.frames_from_image(art, size=side, fit=payload.FIT_COVER, max_frames=1)[0].image
            except (OSError, ValueError) as err:  # unreadable artwork: show the track without it, never a stale one
                _LOGGER.debug("Artwork for %s unreadable: %s", entity_id, err)
        frames = [payload.Frame(im, ms) for im, ms in animations.now_playing(cover, caption, color, side)]
        if (w, h) == (side, side):
            return frames
        return payload.frames_from_images(((f.image, f.duration) for f in frames), size=(w, h),
                                          fit=payload.FIT_CONTAIN, resample="nearest")

    return Prepared(render, (0, 0, 0), f"now playing {title}")


def resolve_areas(hass: HomeAssistant, areas: list[str]) -> set[str]:
    """Area ids for area ids, names or aliases (any case); unknown ones are logged and left out."""
    from homeassistant.helpers import area_registry as ar

    reg = ar.async_get(hass)
    out = set()
    for a in areas:
        area = reg.async_get_area(a) or reg.async_get_area_by_name(a)
        if area is None:
            key = a.strip().casefold()
            area = next((x for x in reg.async_list_areas()
                         if x.name.casefold() == key or key in {al.casefold() for al in x.aliases}), None)
        if area is None:
            _LOGGER.warning("now_playing: unknown area %r", a)
            continue
        out.add(area.id)
    return out


def playing_in_areas(hass: HomeAssistant, entity_id: str, area_ids: set[str]) -> bool:
    """Whether a media player plays in one of area_ids: the player itself is there, or what it reports
    playing on (`source`, e.g. a Spotify Connect device) is the name of a media player or device there."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    state = hass.states.get(entity_id)
    if not area_ids or state is None or state.state != "playing":
        return False
    ent_reg, dev_reg = er.async_get(hass), dr.async_get(hass)

    def area_of(entry: er.RegistryEntry | None) -> str | None:
        if entry is None:
            return None
        if entry.area_id:
            return entry.area_id
        device = dev_reg.async_get(entry.device_id) if entry.device_id else None
        return device.area_id if device else None

    if area_of(ent_reg.async_get(entity_id)) in area_ids:
        return True
    if not (source := str(state.attributes.get("source") or "").strip().casefold()):
        return False
    # e.g. Music Assistant's Spotify Connect players: "Kitchen | Music Assistant"
    sources = {source, source.split("|")[0].strip()}
    names: set[str] = set()
    for entry in ent_reg.entities.values():
        if entry.domain != "media_player" or area_of(entry) not in area_ids:
            continue
        if (player := hass.states.get(entry.entity_id)) is not None:
            names.add(player.name.casefold())
        if entry.device_id and (device := dev_reg.async_get(entry.device_id)) is not None:
            names.update(n.casefold() for n in (device.name_by_user, device.name) if n)
    return bool(sources & names)


def candidate_players(hass: HomeAssistant, data: dict) -> list[str]:
    """The players a now_playing item may show, in order of preference: those listed, then (limited to a
    room) every other media player, those saying what they play (title and artwork) first, so a speaker's
    Music Assistant player wins over a bare one playing the same."""
    listed = list(data[ATTR_MEDIA_PLAYER])
    if not data.get(ATTR_AREAS) and not data.get(ATTR_THIS_ROOM_ONLY):
        return listed

    def rank(entity_id: str) -> tuple:
        a = state.attributes if (state := hass.states.get(entity_id)) else {}
        return (not a.get("media_title"), not a.get("entity_picture"), entity_id)

    others = sorted((e for e in hass.states.async_entity_ids("media_player") if e not in listed), key=rank)
    return listed + others


def pick_player(hass: HomeAssistant, data: dict, light_area: str | None) -> str | None:
    """The now_playing item's player to show: the first candidate that's playing, in the room if limited to
    it (`areas`, else the light's own area with `this_room_only`)."""
    areas = None
    if data.get(ATTR_AREAS):
        areas = resolve_areas(hass, data[ATTR_AREAS])
    elif data.get(ATTR_THIS_ROOM_ONLY):
        areas = {light_area} if light_area else set()
    for entity_id in candidate_players(hass, data):
        state = hass.states.get(entity_id)
        if state is None or state.state != "playing":
            continue
        if areas is None or playing_in_areas(hass, entity_id, areas):
            return entity_id
    return None


async def _prepare_weather_live(hass: HomeAssistant, data: dict) -> Prepared:
    """Where the light can't draw the live weather itself: the weather animation."""
    return await _prepare_weather(hass, {**data, ATTR_FORECAST: False})


async def _prepare_forecast_live(hass: HomeAssistant, data: dict) -> Prepared:
    return await _prepare_weather(hass, {**data, ATTR_FORECAST: True})


async def _prepare_clock(hass: HomeAssistant, data: dict) -> Prepared:
    raise HomeAssistantError("clock items are drawn by the light itself and need the pixeld connection type")


async def _prepare_festive(hass: HomeAssistant, data: dict) -> Prepared:
    raise HomeAssistantError("festive items are drawn by the light itself and need pixeld 0.7 or later")


async def _prepare_animation(hass: HomeAssistant, data: dict) -> Prepared:
    name = data[ATTR_ANIMATION]
    return Prepared(_generated(lambda _: animations.scene(name)), (0, 0, 0), f"animation {name}")


PREPARE = {
    KIND_IMAGE: _prepare_image,
    KIND_WEATHER: _prepare_weather,
    KIND_TEXT: _prepare_text,
    KIND_ANIMATION: _prepare_animation,
    KIND_CLOCK: _prepare_clock,
    KIND_FESTIVE: _prepare_festive,
    KIND_WEATHER_LIVE: _prepare_weather_live,
    KIND_FORECAST_LIVE: _prepare_forecast_live,
    KIND_CALENDAR: _prepare_calendar,
    KIND_NOW_PLAYING: _prepare_now_playing,
}


async def async_prepare(hass: HomeAssistant, kind: str, data: dict[str, Any]) -> Prepared:
    """Fetch whatever the content needs (file, URL, entity state, forecast) and return its renderer."""
    return await PREPARE[kind](hass, data)
