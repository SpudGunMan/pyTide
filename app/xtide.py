from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class TideEvent:
    timestamp: datetime
    event_type: str
    height: float | None = None
    height_unit: str | None = None
    raw: str = ""


@dataclass(frozen=True)
class TideForecast:
    station: str
    events: list[TideEvent]
    source: str = "xtide"


@dataclass(frozen=True)
class WeeklyTideSummary:
    highest: TideEvent | None
    lowest: TideEvent | None
    daily_high_low: list[tuple[datetime.date, TideEvent | None, TideEvent | None]]


def _normalize_event_type(raw: str) -> str:
    value = (raw or "").strip().lower().replace("_", " ")
    if "high" in value:
        return "High"
    if "low" in value:
        return "Low"
    if "sunrise" in value:
        return "Sunrise"
    if "sunset" in value:
        return "Sunset"
    if "moonrise" in value or "moon rise" in value:
        return "Moonrise"
    if "moonset" in value or "moon set" in value:
        return "Moonset"
    return raw.strip() or "Unknown"


def parse_station_coordinates(text: str) -> tuple[float, float] | None:
    if not text:
        return None
    for line in text.splitlines():
        match = re.search(
            r"(?P<lat>\d+(?:\.\d+)?)\s*°\s*(?P<lat_dir>[NS])\s*,\s*"
            r"(?P<lon>\d+(?:\.\d+)?)\s*°\s*(?P<lon_dir>[EW])",
            line,
            flags=re.IGNORECASE,
        )
        if not match:
            continue
        lat = float(match.group("lat"))
        lon = float(match.group("lon"))
        if match.group("lat_dir").upper() == "S":
            lat *= -1
        if match.group("lon_dir").upper() == "W":
            lon *= -1
        return lat, lon
    return None


def get_station_coordinates(xtide_path: str, station: str) -> tuple[float, float] | None:
    if not station or not Path(xtide_path).exists():
        return None
    try:
        result = subprocess.run(
            [xtide_path, "-l", station],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return parse_station_coordinates(result.stdout)


def parse_tide_output(text: str, station: str = "") -> TideForecast:
    events: list[TideEvent] = []
    event_pattern = re.compile(
        r"\b(High\s+Tide|Low\s+Tide|Sunrise|Sunset|Moon(?:\s+)?Rise|Moon(?:\s+)?Set|First\s+Quarter|Last\s+Quarter|Full\s+Moon|New\s+Moon)\b",
        flags=re.IGNORECASE,
    )
    height_pattern = re.compile(
        r"^(?P<height>[-+]?\d+(?:\.\d+)?)\s*(?P<unit>feet|foot|ft|meters|meter|m)?$",
        flags=re.IGNORECASE,
    )

    def _normalize_height_unit(unit_text: str | None) -> str | None:
        if unit_text is None:
            return None
        unit = unit_text.strip().lower()
        if unit in {"feet", "foot", "ft"}:
            return "ft"
        if unit in {"meters", "meter", "m"}:
            return "m"
        return None

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = re.search(
            r"^(?P<date>\d{4}-\d{2}-\d{2})\s+"
            r"(?P<time>\d{1,2}:\d{2}\s*(?:AM|PM)?)"
            r"\s+(?P<tail>.+)$",
            stripped,
            flags=re.IGNORECASE,
        )
        if not match:
            continue

        tail = (match.group("tail") or "").strip()
        timezone_match = re.match(r"^(?P<tz>[A-Z]{3,5})\s+(?P<rest>.+)$", tail)
        if timezone_match is not None:
            tail = timezone_match.group("rest").strip()

        event_match = event_pattern.search(tail)
        if event_match is None:
            continue

        dt_text = f"{match.group('date')} {match.group('time')}"
        try:
            dt = datetime.strptime(dt_text, "%Y-%m-%d %I:%M %p")
        except ValueError:
            try:
                dt = datetime.strptime(dt_text, "%Y-%m-%d %H:%M")
            except ValueError:
                continue

        event_type = _normalize_event_type(event_match.group(1))
        before = tail[:event_match.start()].strip()
        after = tail[event_match.end():].strip()
        height = None
        height_unit = None
        for segment in (before, after):
            if not segment:
                continue
            height_match = height_pattern.match(segment)
            if height_match is None:
                continue
            height = float(height_match.group("height"))
            height_unit = _normalize_height_unit(height_match.group("unit"))
            break

        events.append(TideEvent(timestamp=dt, event_type=event_type, height=height, height_unit=height_unit, raw=stripped))

    return TideForecast(station=station, events=events, source="xtide")


def get_station_list(xtide_path: str) -> list[str]:
    if not Path(xtide_path).exists():
        return []
    try:
        result = subprocess.run(
            [xtide_path, "-l"],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    stations = []
    for line in result.stdout.splitlines():
        if line.strip() and "No" not in line and "Available" not in line:
            stations.append(line.strip())
    return stations


def fetch_forecast(xtide_path: str, station: str, days: int = 7, output_unit: str = "ft") -> TideForecast:
    if not Path(xtide_path).exists():
        raise FileNotFoundError(f"XTide executable not found at {xtide_path}")

    unit = (output_unit or "ft").strip().lower()
    if unit in {"meter", "meters"}:
        unit = "m"
    elif unit in {"foot", "feet", "f"}:
        unit = "ft"
    if unit not in {"m", "ft"}:
        unit = "ft"

    request_days = max(7, int(days or 7))
    now = datetime.now()
    request_start = now - timedelta(hours=18)
    request_end = now + timedelta(days=request_days + 1)
    command = [
        xtide_path,
        "-l",
        station,
        "-u",
        unit,
        "-b",
        request_start.strftime("%Y-%m-%d %H:%M"),
        "-e",
        request_end.strftime("%Y-%m-%d %H:%M"),
        "-pi",
        str(request_days + 1),
    ]
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"XTide command failed: {exc}") from exc

    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "XTide returned a non-zero exit status")

    forecast = parse_tide_output(result.stdout, station=station)
    if not days:
        return TideForecast(station=station, events=forecast.events, source="xtide")

    start = now - timedelta(hours=18)
    cutoff = now + timedelta(days=days)
    future_events = [
        event for event in sorted(forecast.events, key=lambda item: item.timestamp)
        if start <= event.timestamp < cutoff
    ]
    return TideForecast(station=station, events=future_events, source="xtide")


def fetch_minute_levels(
    xtide_path: str,
    station: str,
    days: int = 2,
    output_unit: str = "ft",
) -> list[TideEvent]:
    if not Path(xtide_path).exists():
        raise FileNotFoundError(f"XTide executable not found at {xtide_path}")

    unit = (output_unit or "ft").strip().lower()
    if unit in {"meter", "meters"}:
        unit = "m"
    elif unit in {"foot", "feet", "f"}:
        unit = "ft"
    if unit not in {"m", "ft"}:
        unit = "ft"

    start = datetime.now().replace(second=0, microsecond=0)
    end = start + timedelta(days=max(1, int(days)))
    command = [
        xtide_path,
        "-l",
        station,
        "-m",
        "m",
        "-u",
        unit,
        "-s",
        "00:01",
        "-b",
        start.strftime("%Y-%m-%d %H:%M"),
        "-e",
        end.strftime("%Y-%m-%d %H:%M"),
    ]
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"XTide minute command failed: {exc}") from exc

    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "XTide minute command returned a non-zero exit status")

    pattern = re.compile(
        r"^(?P<date>\d{4}-\d{2}-\d{2})\s+"
        r"(?P<time>\d{1,2}:\d{2}\s+(?:AM|PM))\s+"
        r"(?:[A-Z]{3,5}\s+)?"
        r"(?P<height>[-+]?\d+(?:\.\d+)?)\s*"
        r"(feet|foot|ft|meters|meter|m)?$",
        flags=re.IGNORECASE,
    )
    events = []
    for line in result.stdout.splitlines():
        match = pattern.match(line.strip())
        if match is None:
            continue
        try:
            timestamp = datetime.strptime(
                f"{match.group('date')} {match.group('time')}",
                "%Y-%m-%d %I:%M %p",
            )
        except ValueError:
            continue
        events.append(
            TideEvent(
                timestamp=timestamp,
                event_type="Minute",
                height=float(match.group("height")),
                height_unit=unit,
                raw=line.strip(),
            )
        )
    return events


def summarize_weekly_tides(
    events: Iterable[TideEvent],
    *,
    start_time: datetime | None = None,
    days: int = 7,
) -> WeeklyTideSummary:
    anchor = start_time or datetime.now()
    start = anchor.replace(hour=0, minute=0, second=0, microsecond=0)
    window_end = start + timedelta(days=max(1, int(days)))
    tide_events = [
        event
        for event in sorted(events, key=lambda item: item.timestamp)
        if start <= event.timestamp < window_end
        and event.height is not None
        and event.event_type in {"High", "Low"}
    ]

    highs = [event for event in tide_events if event.event_type == "High"]
    lows = [event for event in tide_events if event.event_type == "Low"]
    highest = max(highs, key=lambda event: float(event.height)) if highs else None
    lowest = min(lows, key=lambda event: float(event.height)) if lows else None

    by_day: dict[datetime.date, list[TideEvent]] = {}
    for event in tide_events:
        by_day.setdefault(event.timestamp.date(), []).append(event)

    daily_high_low: list[tuple[datetime.date, TideEvent | None, TideEvent | None]] = []
    for day_offset in range(max(1, int(days))):
        day = (start + timedelta(days=day_offset)).date()
        day_events = by_day.get(day, [])
        day_highs = [event for event in day_events if event.event_type == "High"]
        day_lows = [event for event in day_events if event.event_type == "Low"]
        day_high = max(day_highs, key=lambda event: float(event.height)) if day_highs else None
        day_low = min(day_lows, key=lambda event: float(event.height)) if day_lows else None
        daily_high_low.append((day, day_high, day_low))

    return WeeklyTideSummary(highest=highest, lowest=lowest, daily_high_low=daily_high_low)
