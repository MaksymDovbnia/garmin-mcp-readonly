"""MCP server exposing a focused, read-mostly view of Garmin Connect data.

Design notes:
  * Responses are summarised, not forwarded wholesale. Garmin returns 100+ keys
    per activity; a few dozen of them answer real questions and the rest just
    burn context.
  * Every payload passes through `privacy.scrub`, which drops account
    identifiers and precise GPS unless a caller opts back in.
  * Dates accept "today"/"yesterday" as well as YYYY-MM-DD, because that is how
    people actually ask.
"""

from __future__ import annotations

import functools
import inspect
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from .client import connect
from .privacy import scrub

server = MCPServer(
    name="garmin",
    instructions=(
        "Read the user's own Garmin Connect training and health data through Garmin's "
        "official Personal API. Dates are YYYY-MM-DD, or the words 'today'/'yesterday'. "
        "Prefer the dedicated tools over call_readonly. Training Readiness and Training "
        "Status are not available in the Personal API."
    ),
)

# Every tool here only reads. Say so to the client (read_only_hint) and send each
# result once as text: with structured output on, typed returns are also emitted
# as structuredContent, which clients that forward both blocks pay for twice.
_register = server.tool(
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True),
    structured_output=False,
)


# Largest response sent to the model. A raw payload such as an activity's per-second
# chart data can run to megabytes, which floods the context and trips client limits.
MAX_RESPONSE_BYTES = 100_000


_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def _repair(value: Any) -> Any:
    """Make data from Garmin encodable: NaN/Infinity become null, lone surrogates become U+FFFD.

    Garmin's JSON is external input. A name with half an emoji or one non-finite metric
    must not fail a whole result. Types JSON cannot hold at all are left alone, so they
    still raise: that would be a bug here, not bad data.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return _LONE_SURROGATE.sub("\ufffd", value)
    if isinstance(value, dict):
        return {_repair(k): _repair(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_repair(v) for v in value]
    return value


def _dumps(value: Any) -> tuple[str, int]:
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return text, len(text.encode("utf-8"))


def _to_json(value: Any) -> str:
    """One compact JSON document; oversized results become a notice with a short preview.

    Bad data from Garmin is repaired (see ``_repair``); values JSON cannot represent at
    all raise, because they mean a bug in this code.
    """
    try:
        text, size = _dumps(value)
    except ValueError:  # NaN/Infinity, or a lone surrogate failing UTF-8 encoding
        text, size = _dumps(_repair(value))
    if size <= MAX_RESPONSE_BYTES:
        return text
    notice = {
        "truncated": True,
        "total_bytes": size,
        "limit_bytes": MAX_RESPONSE_BYTES,
        "hint": "Result too large. Ask for less: a shorter date range, one activity, or a dedicated tool.",
        "preview": text[:2000],
    }
    return json.dumps(notice, separators=(",", ":"), ensure_ascii=False)


def read_tool(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Register ``fn`` as a read-only tool that answers with ONE compact JSON text block.

    Handing a list or None to the SDK gives one block per element and no block at all
    for an empty result, which clients treat inconsistently; a single JSON string is
    unambiguous ("[]" and "null" included). ``fn`` itself is returned unchanged, so it
    stays directly callable from tests. Sync functions only: the wrapper is sync, so an
    ``async def`` would be serialised as a coroutine object instead of being awaited.
    """
    if inspect.iscoroutinefunction(fn):
        raise TypeError(f"read_tool wraps sync tools only; {fn.__name__} is async")

    @functools.wraps(fn)
    def as_json(*args: Any, **kwargs: Any) -> str:
        return _to_json(fn(*args, **kwargs))

    _register(as_json)
    return fn

# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _day(value: str | None) -> str:
    """Normalise a user-supplied day to YYYY-MM-DD."""
    if value is None or value.strip().lower() == "today":
        return date.today().isoformat()
    if value.strip().lower() == "yesterday":
        return (date.today() - timedelta(days=1)).isoformat()
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise ToolError(
            f"Could not read {value!r} as a date. Use YYYY-MM-DD, 'today' or 'yesterday'."
        ) from exc


# Longest span one tool call may cover. Ranged endpoints are capped per request
# (steps/stress 28 days, sleep/Body Battery 31) and are fetched in chunks, so this
# bounds how many requests one question can make.
MAX_RANGE_DAYS = 366


def _span(start_date: str, end_date: str | None) -> tuple[date, date]:
    start, end = date.fromisoformat(_day(start_date)), date.fromisoformat(_day(end_date))
    if end < start:
        raise ToolError(f"end_date {end} is before start_date {start}.")
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise ToolError(f"Ranges are limited to {MAX_RANGE_DAYS} days; ask for a shorter one.")
    return start, end


def _chunks(start: date, end: date, size: int) -> list[tuple[str, str]]:
    """Split an inclusive range into consecutive pieces of at most ``size`` days."""
    pieces = []
    while start <= end:
        stop = min(end, start + timedelta(days=size - 1))
        pieces.append((start.isoformat(), stop.isoformat()))
        start = stop + timedelta(days=1)
    return pieces


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _round(value: Any, digits: int = 2) -> Any:
    return round(value, digits) if isinstance(value, (int, float)) else value


def _first(raw: dict[str, Any], *keys: str) -> Any:
    """First value among ``keys`` that is present (Garmin names the same metric differently per endpoint)."""
    return next((raw[k] for k in keys if raw.get(k) is not None), None)


def _flatten_detail(raw: dict[str, Any]) -> dict[str, Any]:
    """Give a single-activity payload the flat shape the list endpoints return.

    ``get_activity`` nests the metrics under ``summaryDTO`` and the type under
    ``activityTypeDTO``; ``_summarise_activity`` reads them from the top level.
    """
    flat = {k: v for k, v in raw.items() if k != "summaryDTO"}
    flat.update(raw.get("summaryDTO") or {})
    if "activityType" not in flat and flat.get("activityTypeDTO"):
        flat["activityType"] = flat["activityTypeDTO"]
    return flat


def _summarise_activity(raw: dict[str, Any]) -> dict[str, Any]:
    """Reduce a Garmin activity record to the fields people ask about."""
    distance_m = raw.get("distance") or 0
    duration_s = raw.get("duration") or 0
    type_key = (raw.get("activityType") or {}).get("typeKey")

    out: dict[str, Any] = {
        "activity_id": raw.get("activityId"),
        "name": raw.get("activityName"),
        "type": type_key,
        "start_local": raw.get("startTimeLocal"),
        "distance_km": _round(distance_m / 1000, 2) if distance_m else None,
        "duration_min": _round(duration_s / 60, 1) if duration_s else None,
        "elapsed_min": _round((raw.get("elapsedDuration") or 0) / 60, 1) or None,
        "calories": raw.get("calories"),
        "avg_hr": raw.get("averageHR"),
        "max_hr": raw.get("maxHR"),
        "elevation_gain_m": _round(raw.get("elevationGain"), 1),
        "avg_power_w": _first(raw, "avgPower", "averagePower"),
        "normalized_power_w": _first(raw, "normPower", "normalizedPower"),
        "training_effect_aerobic": _first(raw, "aerobicTrainingEffect", "trainingEffect"),
        "training_effect_anaerobic": raw.get("anaerobicTrainingEffect"),
        "location": raw.get("locationName"),
        "training_load": _round(raw.get("activityTrainingLoad"), 1),
        "vo2max": raw.get("vO2MaxValue"),
        "body_battery_change": raw.get("differenceBodyBattery"),
    }
    zones = {
        f"z{n}": _round(raw[f"hrTimeInZone_{n}"] / 60, 1)
        for n in range(1, 6)
        if isinstance(raw.get(f"hrTimeInZone_{n}"), (int, float))
    }
    if zones:
        out["hr_zone_minutes"] = zones

    # Pace for foot sports, speed for everything else - whichever the athlete
    # would actually quote back to you.
    if distance_m and duration_s:
        if type_key and ("running" in type_key or "walking" in type_key or "hiking" in type_key):
            pace = duration_s / 60 / (distance_m / 1000)
            minutes, seconds = divmod(round(pace * 60), 60)
            out["pace_per_km"] = f"{minutes}:{seconds:02d}"
        else:
            out["speed_kmh"] = _round(distance_m / 1000 / (duration_s / 3600), 2)

    return {k: v for k, v in out.items() if v is not None}


# --------------------------------------------------------------------------
# tools
# --------------------------------------------------------------------------


@read_tool
def check_connection() -> dict[str, Any]:
    """Verify the Personal API key works. Returns unit system, time zone and token expiry."""
    garmin = connect()
    settings = scrub(garmin.get_user_profile_settings() or {})
    expires = garmin.get_token_expiry()
    return {
        "connected": True,
        "measurement_system": settings.get("measurementSystem"),
        "time_zone": settings.get("timeZone"),
        "access_token_valid_until": (
            datetime.fromtimestamp(expires, timezone.utc).isoformat(timespec="minutes")
            if expires
            else None
        ),
    }


@read_tool
def list_activities(
    limit: int = 10,
    start: int = 0,
    activity_type: str | None = None,
) -> list[dict[str, Any]]:
    """List recent activities, newest first.

    Args:
        limit: How many to return (1-50).
        start: Offset for paging back through history.
        activity_type: Optional filter, e.g. "running", "cycling", "swimming".
    """
    limit = max(1, min(limit, 50))
    raw = connect().get_activities(start=max(0, start), limit=limit, activity_type=activity_type)
    return [_summarise_activity(scrub(a)) for a in _as_list(raw)]


# Upper bound on activities one by-date call returns, fetched in pages of 100.
_MAX_ACTIVITIES_BY_DATE = 300


@read_tool
def list_activities_by_date(
    start_date: str,
    end_date: str | None = None,
    activity_type: str | None = None,
) -> list[dict[str, Any]]:
    """List activities in a date range (inclusive), newest first.

    Args:
        start_date: First day, YYYY-MM-DD.
        end_date: Last day. Defaults to today.
        activity_type: Optional filter, e.g. "running".
    """
    start, end = _span(start_date, end_date)
    garmin = connect()
    records: list[Any] = []
    while len(records) < _MAX_ACTIVITIES_BY_DATE:
        page = _as_list(
            garmin.get_activities(
                start=len(records),
                limit=100,
                start_date=start.isoformat(),
                end_date=end.isoformat(),
                activity_type=activity_type,
            )
        )
        records += page
        if len(page) < 100:
            break
    return [_summarise_activity(scrub(a)) for a in records[:_MAX_ACTIVITIES_BY_DATE]]


@read_tool
def get_activity(
    activity_id: int | str,
    include_splits: bool = False,
    include_location: bool = False,
) -> dict[str, Any]:
    """Get one activity in detail.

    Args:
        activity_id: From list_activities.
        include_splits: Add the per-split breakdown Garmin stores with the activity.
        include_location: Include GPS coordinates. Off by default.
    """
    activity_id = str(activity_id).strip()
    if not activity_id.isdecimal():
        raise ToolError(f"activity_id must be a number, as list_activities returns; got {activity_id!r}.")
    detail = scrub(connect().get_activity(activity_id) or {}, drop_location=not include_location)
    raw = _flatten_detail(detail)
    result: dict[str, Any] = {"summary": _summarise_activity(raw)}

    if include_location:
        # Indoor activities have no GPS; leave the keys out rather than send nulls.
        for key, source in (("start_latitude", "startLatitude"), ("start_longitude", "startLongitude")):
            if raw.get(source) is not None:
                result["summary"][key] = raw[source]
    if include_splits:
        result["splits"] = detail.get("splitSummaries") or []
    return result


@read_tool
def daily_summary(day: str | None = None) -> dict[str, Any]:
    """Headline health numbers for one day: steps, heart rate, stress, Body Battery, SpO2, sleep."""
    cdate = _day(day)
    stats = scrub(connect().get_user_summary(cdate) or {})
    return {
        "date": cdate,
        "steps": stats.get("totalSteps"),
        "step_goal": stats.get("dailyStepGoal"),
        "distance_km": _round((stats.get("totalDistanceMeters") or 0) / 1000, 2),
        "floors_climbed": _round(stats.get("floorsAscended"), 0),
        "calories_total": stats.get("totalKilocalories"),
        "calories_active": stats.get("activeKilocalories"),
        "resting_hr": stats.get("restingHeartRate"),
        "resting_hr_7d_avg": stats.get("lastSevenDaysAvgRestingHeartRate"),
        "min_hr": stats.get("minHeartRate"),
        "max_hr": stats.get("maxHeartRate"),
        "stress_avg": stats.get("averageStressLevel"),
        "stress_max": stats.get("maxStressLevel"),
        "body_battery_high": stats.get("bodyBatteryHighestValue"),
        "body_battery_low": stats.get("bodyBatteryLowestValue"),
        "body_battery_now": stats.get("bodyBatteryMostRecentValue"),
        "body_battery_at_wake": stats.get("bodyBatteryAtWakeTime"),
        "body_battery_charged": stats.get("bodyBatteryChargedValue"),
        "body_battery_drained": stats.get("bodyBatteryDrainedValue"),
        "spo2_avg": stats.get("averageSpo2"),
        "spo2_lowest": stats.get("lowestSpo2"),
        "respiration_waking_avg": stats.get("avgWakingRespirationValue"),
        "sleep_hours": _round((stats.get("sleepingSeconds") or 0) / 3600, 1),
        "intensity_minutes_moderate": stats.get("moderateIntensityMinutes"),
        "intensity_minutes_vigorous": stats.get("vigorousIntensityMinutes"),
    }


@read_tool
def get_sleep(day: str | None = None) -> dict[str, Any]:
    """Sleep breakdown for one night: score, stages, SpO2, respiration and sleep stress."""
    cdate = _day(day)
    data = scrub(connect().get_daily_sleep(cdate) or {})
    dto = data.get("dailySleepDTO") or data  # the Personal API returns the DTO itself
    overall = (dto.get("sleepScores") or {}).get("overall") or {}
    hours = lambda key: _round((dto.get(key) or 0) / 3600, 1)  # noqa: E731
    return {
        "date": cdate,
        "score": overall.get("value"),
        "quality": overall.get("qualifierKey"),
        "total_hours": hours("sleepTimeSeconds"),
        "deep_hours": hours("deepSleepSeconds"),
        "light_hours": hours("lightSleepSeconds"),
        "rem_hours": hours("remSleepSeconds"),
        "awake_hours": hours("awakeSleepSeconds"),
        "nap_hours": hours("napTimeSeconds"),
        "awake_count": dto.get("awakeCount"),
        "avg_hr": dto.get("avgHeartRate"),
        "avg_stress": dto.get("avgSleepStress"),
        "avg_spo2": _first(dto, "averageSpO2Value") or data.get("avgSleepSpO2"),
        "avg_respiration": _first(dto, "averageRespirationValue") or data.get("avgRespirationValue"),
        "feedback": dto.get("sleepScoreFeedback"),
    }


@read_tool
def get_hrv(day: str | None = None) -> dict[str, Any]:
    """Overnight heart-rate variability summary and baseline status."""
    cdate = _day(day)
    data = scrub(connect().get_daily_hrv(cdate) or {})
    summary = data.get("hrvSummary") or {}
    return {
        "date": cdate,
        "last_night_avg_ms": summary.get("lastNightAvg"),
        "last_night_5min_high_ms": summary.get("lastNight5MinHigh"),
        "weekly_avg_ms": summary.get("weeklyAvg"),
        "status": summary.get("status"),
        "baseline": summary.get("baseline"),
    }


def _body_battery_levels(report: dict[str, Any]) -> list[float]:
    """The level column of a report's [timestamp, ..., level, ...] samples."""
    descriptors = report.get("bodyBatteryValueDescriptorDTOList") or []
    index = next(
        (
            d.get("bodyBatteryValueDescriptorIndex")
            for d in descriptors
            if "level" in str(d.get("bodyBatteryValueDescriptorKey", "")).lower()
        ),
        None,
    )
    if not isinstance(index, int):
        return []
    return [
        row[index]
        for row in report.get("bodyBatteryValuesArray") or []
        if isinstance(row, list) and len(row) > index and isinstance(row[index], (int, float))
    ]


@read_tool
def get_body_battery(start_date: str | None = None, end_date: str | None = None) -> list[dict[str, Any]]:
    """Body Battery per day: charged, drained, highest, lowest, latest and Garmin's feedback.

    Args:
        start_date: First day. Defaults to today.
        end_date: Last day. Defaults to today.
    """
    start, end = _span(start_date or "today", end_date)
    garmin = connect()
    out = []
    for lo, hi in _chunks(start, end, 31):
        for report in _as_list(scrub(garmin.get_daily_body_battery(lo, hi))):
            levels = _body_battery_levels(report)
            feedback = report.get("endOfDayBodyBatteryDynamicFeedbackEvent") or {}
            day = {
                "date": report.get("date"),
                "charged": report.get("charged"),
                "drained": report.get("drained"),
                "highest": max(levels) if levels else None,
                "lowest": min(levels) if levels else None,
                "latest": levels[-1] if levels else None,
                "feedback": feedback.get("feedbackLongType") or feedback.get("feedbackShortType"),
            }
            out.append({k: v for k, v in day.items() if v is not None})
    return out


@read_tool
def get_stress(start_date: str | None = None, end_date: str | None = None) -> list[dict[str, Any]]:
    """Daily stress levels and durations over a date range.

    Args:
        start_date: First day. Defaults to today.
        end_date: Last day. Defaults to today.
    """
    start, end = _span(start_date or "today", end_date)
    garmin = connect()
    out = []
    for lo, hi in _chunks(start, end, 28):
        for item in _as_list(scrub(garmin.get_daily_stress(lo, hi))):
            out.append({"date": item.get("calendarDate"), **(item.get("values") or {})})
    return out


@read_tool
def get_heart_rate(day: str | None = None, include_samples: bool = False) -> dict[str, Any]:
    """Heart rate for one day: resting, min, max and the 7-day resting average.

    Args:
        day: The day. Defaults to today.
        include_samples: Add the day's [timestamp_ms, bpm] samples (large).
    """
    cdate = _day(day)
    data = scrub(connect().get_daily_heart_rate(cdate) or {})
    out: dict[str, Any] = {
        "date": cdate,
        "resting_hr": data.get("restingHeartRate"),
        "resting_hr_7d_avg": data.get("lastSevenDaysAvgRestingHeartRate"),
        "min_hr": data.get("minHeartRate"),
        "max_hr": data.get("maxHeartRate"),
    }
    if include_samples:
        out["samples"] = data.get("heartRateValues") or []
    return out


@read_tool
def get_spo2(day: str | None = None) -> dict[str, Any]:
    """Blood-oxygen (SpO2) summary for one day, including the overnight average."""
    cdate = _day(day)
    data = scrub(connect().get_daily_spo2(cdate) or {})
    return {
        "date": cdate,
        "average": data.get("averageSpO2"),
        "lowest": data.get("lowestSpO2"),
        "latest": data.get("latestSpO2"),
        "sleep_average": data.get("avgSleepSpO2"),
        "last_7_days_average": data.get("lastSevenDaysAvgSpO2"),
    }


@read_tool
def get_vo2_max(start_date: str, end_date: str | None = None) -> Any:
    """Daily VO2 max estimates over a date range."""
    start, end = _span(start_date, end_date)
    return scrub(connect().get_daily_vo2_max(start.isoformat(), end.isoformat()) or [])


@read_tool
def get_body_composition(start_date: str, end_date: str | None = None) -> dict[str, Any]:
    """Weight and body-composition measurements over a date range."""
    start, end = _span(start_date, end_date)
    return scrub(connect().get_weight_measurements(start.isoformat(), end.isoformat()) or {})


@read_tool
def get_steps_range(start_date: str, end_date: str | None = None) -> list[dict[str, Any]]:
    """Daily step totals across a date range, for trend questions."""
    start, end = _span(start_date, end_date)
    garmin = connect()
    out: list[Any] = []
    for lo, hi in _chunks(start, end, 28):
        out += _as_list(scrub(garmin.get_daily_steps(lo, hi)))
    return out


@read_tool
def call_readonly(method: str, params: dict[str, Any] | None = None) -> Any:
    """Escape hatch for Personal API reads without a dedicated tool.

    Only `get_*` methods of Garmin's official client are reachable, and that client only
    issues GET requests, so this cannot upload, modify or delete anything. Useful ones:
    get_daily_hydration(start_date, end_date), get_daily_food_logs(calendar_date),
    get_fitness_age(calendar_date), get_heart_rate_zones(), get_daily_sleep_summaries(
    start_date, end_date), get_daily_hrv_summaries(start_date, end_date),
    get_wellness_activity_summaries(start_date, end_date), get_activity_workouts(
    activity_id), get_activity_types(), get_effective_weight_goals(start_date, end_date),
    get_menstrual_cycle_summary(calendar_date). A result over 100 KB comes back as a
    short truncation notice: ask for less.

    Args:
        method: A method name from the list above.
        params: Keyword arguments for that method. Dates are YYYY-MM-DD.
    """
    if not method.startswith("get_"):
        raise ToolError(
            f"{method!r} is not readable through this tool: only get_* methods are allowed."
        )
    garmin = connect()
    func = getattr(garmin, method, None)
    if func is None or not callable(func):
        raise ToolError(f"No such Garmin method: {method!r}")
    return scrub(func(**(params or {})))


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
