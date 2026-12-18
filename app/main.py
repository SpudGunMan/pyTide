from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pygame

from app.config import TideClockConfig
from app.harmonics_updater import refresh_harmonics_if_needed
from app.render import init_display, render_stub
from app.weather import fetch_weather
from app.xtide import fetch_forecast, fetch_hourly_levels, get_station_coordinates
from app.tide_model import TideModel, TideReading


def _latest_tcd_info(harmonics_dir: str) -> tuple[Path, float] | None:
    root = Path(harmonics_dir)
    if not root.exists():
        return None
    candidates = [path for path in root.iterdir() if path.is_file() and path.suffix.lower() == ".tcd"]
    if not candidates:
        return None
    newest = max(candidates, key=lambda item: item.stat().st_mtime)
    return newest, newest.stat().st_mtime


def _normalize_height_unit(value: str | None) -> str:
    unit = (value or "ft").strip().lower()
    if unit in {"meter", "meters"}:
        return "m"
    if unit in {"foot", "feet", "f"}:
        return "ft"
    return unit if unit in {"m", "ft"} else "ft"


def _convert_height_unit(value: float | None, from_unit: str, to_unit: str) -> float | None:
    if value is None:
        return None
    if from_unit == to_unit:
        return float(value)
    if from_unit == "m" and to_unit == "ft":
        return float(value) * 3.28084
    if from_unit == "ft" and to_unit == "m":
        return float(value) * 0.3048
    return float(value)


def _build_model(config: TideClockConfig) -> TideModel:
    try:
        target_unit = _normalize_height_unit(config.tide_height_unit)
        forecast = fetch_forecast(config.xtide_path, config.station, days=32, output_unit=target_unit)
        readings = [
            TideReading(
                timestamp=event.timestamp,
                event_type=event.event_type,
                level=_convert_height_unit(event.height, _normalize_height_unit(event.height_unit), target_unit),
                level_unit=target_unit,
                raw=event.raw,
            )
            for event in forecast.events
        ]
        try:
            hourly_events = fetch_hourly_levels(
                config.xtide_path,
                config.station,
                days=33,
                output_unit=target_unit,
            )
            readings.extend(
                TideReading(
                    timestamp=event.timestamp,
                    event_type=event.event_type,
                    level=_convert_height_unit(
                        event.height,
                        _normalize_height_unit(event.height_unit),
                        target_unit,
                    ),
                    level_unit=target_unit,
                    raw=event.raw,
                )
                for event in hourly_events
            )
        except Exception as exc:
            print(f"Hourly tide levels unavailable: {exc}", file=sys.stderr)
        return TideModel(
            station=config.station,
            readings=sorted(readings, key=lambda reading: reading.timestamp),
            updated_at=datetime.now(),
        )
    except Exception:
        return TideModel(station=config.station, readings=[], updated_at=datetime.now())


def _resolve_weather_coordinates(config: TideClockConfig) -> tuple[float, float] | None:
    if config.latitude is not None and config.longitude is not None:
        return float(config.latitude), float(config.longitude)
    if config.station and config.station != "LOCAL STATION":
        coords = get_station_coordinates(config.xtide_path, config.station)
        if coords is not None:
            config.latitude, config.longitude = coords
            return coords
    return None


def _build_weather(config: TideClockConfig):
    if not config.weather_enabled:
        return None
    coords = _resolve_weather_coordinates(config)
    if coords is None:
        print(
            "Weather is disabled because no latitude/longitude were supplied. "
            "Use --latitude and --longitude for your region, or choose an XTide station "
            "that includes coordinates, for example: --latitude 48.3917 --longitude -122.4970",
            file=sys.stderr,
        )
        return None
    try:
        return fetch_weather(coords[0], coords[1])
    except Exception:
        return None


def _refresh_harmonics(config: TideClockConfig) -> None:
    before = _latest_tcd_info(config.harmonics_dir)
    try:
        refreshed_path = refresh_harmonics_if_needed(
            harmonics_dir=config.harmonics_dir,
            remote_url=config.harmonics_url,
            backup_path=config.last_good_harmonics_path(),
            max_age_hours=config.harmonics_refresh_hours,
        )
        after = _latest_tcd_info(config.harmonics_dir)
        now = datetime.now().timestamp()
        if before is None and after is not None:
            print(f"Harmonics check: installed {after[0].name}", file=sys.stderr)
            return
        if before is not None and after is not None and before[0] == after[0] and abs(before[1] - after[1]) < 1e-6:
            age_hours = max(0.0, (now - after[1]) / 3600.0)
            #print(f"Harmonics check: current ({after[0].name}, age {age_hours:.1f}h, threshold {config.harmonics_refresh_hours}h)",file=sys.stderr,)
            return
        if after is not None:
            print(f"Harmonics check: refreshed to {after[0].name}", file=sys.stderr)
            return
        print(f"Harmonics check: refreshed {Path(refreshed_path).name}", file=sys.stderr)
    except Exception as exc:
        print(f"Harmonics refresh skipped: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    config = TideClockConfig.from_args(argv)
    if config.station == "LOCAL STATION":
        print(
            "No station was configured. Pass --station with your XTide station name, "
            "for example: --station 'La Conner, Washington'",
            file=sys.stderr,
        )

    try:
        _refresh_harmonics(config)
        screen = init_display(config.width, config.height, fullscreen=config.fullscreen)
        pygame.mouse.set_visible(False)  # Hide cursor since mouse is not used
        clock = pygame.time.Clock()
        tide_model = _build_model(config)
        weather = _build_weather(config)
        last_weather_fetch = datetime.now()
        last_harmonics_check = datetime.now()
        last_tide_refresh = datetime.now()
        show_weekly_overlay = False
        overlay_dismiss_at: datetime | None = None
        last_overlay_toggle_ms = -1000
        overlay_toggle_debounce_ms = 250
        overlay_hold_seconds = 30
        running = True

        while running:
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                elif event.type == pygame.KEYDOWN:
                    if event.key in (pygame.K_ESCAPE, pygame.K_q):
                        running = False
                    elif event.key == pygame.K_f:
                        config.fullscreen = not config.fullscreen
                        pygame.display.set_mode((0, 0), pygame.FULLSCREEN if config.fullscreen else 0)
                elif event.type in (pygame.MOUSEBUTTONDOWN, pygame.FINGERDOWN):
                    now_ms = pygame.time.get_ticks()
                    if (now_ms - last_overlay_toggle_ms) >= overlay_toggle_debounce_ms:
                        show_weekly_overlay = not show_weekly_overlay
                        overlay_dismiss_at = (
                            datetime.now() + timedelta(seconds=overlay_hold_seconds)
                            if show_weekly_overlay
                            else None
                        )
                        last_overlay_toggle_ms = now_ms

            now = datetime.now()
            if show_weekly_overlay and overlay_dismiss_at is not None and now >= overlay_dismiss_at:
                show_weekly_overlay = False
                overlay_dismiss_at = None

            if not tide_model.readings or (now - last_tide_refresh).total_seconds() >= config.refresh_seconds:
                try:
                    tide_model = _build_model(config)
                    last_tide_refresh = now
                except Exception:
                    pass

            if config.weather_enabled and (now - last_weather_fetch).total_seconds() >= config.weather_refresh_seconds:
                weather = _build_weather(config)
                last_weather_fetch = now

            if (now - last_harmonics_check).total_seconds() >= max(3600, config.refresh_seconds):
                _refresh_harmonics(config)
                last_harmonics_check = now

            render_stub(
                screen,
                config,
                now=now,
                station=config.station,
                forecast=tide_model,
                weather=weather,
                show_weekly_overlay=show_weekly_overlay,
            )
            clock.tick(10)

        pygame.quit()
        return 0
    except RuntimeError as exc:
        print(f"pyTide startup failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
