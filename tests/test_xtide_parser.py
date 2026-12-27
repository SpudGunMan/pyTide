import math
from datetime import datetime

from app.config import TideClockConfig, parse_coordinate
from app.tide_model import TideModel, TideReading
from app.render import (
    _build_day_rows,
    _build_tide_profile_series,
    _current_minute_level,
    _daylight_summary,
    _get_forecast_cards,
    _monthly_tide_summary,
    _resolve_tide_angle,
    _walkability_banner_text,
    _walkability_status,
)
from app.xtide import TideEvent, fetch_minute_levels, parse_station_coordinates, parse_tide_output, summarize_weekly_tides


SAMPLE_OUTPUT = """
2026-10-29 04:15 AM High Tide 5.82
2026-10-29 10:55 AM Low Tide 1.14
2026-10-29 05:06 PM High Tide 6.08
2026-10-29 11:48 PM Low Tide 0.62
"""


def test_parse_tide_output_extracts_events():
    forecast = parse_tide_output(SAMPLE_OUTPUT, station="Test Station")
    assert forecast.station == "Test Station"
    assert len(forecast.events) == 4
    assert forecast.events[0].event_type == "High"
    assert forecast.events[0].height == 5.82
    assert forecast.events[1].event_type == "Low"
    assert forecast.events[1].height == 1.14


def test_parse_tide_output_extracts_sunrise_and_sunset():
    forecast = parse_tide_output(
        """
        2026-10-29 06:18 AM Sunrise
        2026-10-29 04:15 AM High Tide 5.82
        2026-10-29 10:55 AM Low Tide 1.14
        2026-10-29 05:06 PM High Tide 6.08
        2026-10-29 11:48 PM Low Tide 0.62
        2026-10-29 06:40 PM Sunset
        2026-10-29 07:14 PM Moonrise
        2026-10-30 02:17 AM Moonset
        """,
        station="Test Station",
    )

    event_types = {event.event_type for event in forecast.events}
    assert "Sunrise" in event_types
    assert "Sunset" in event_types
    assert "Moonrise" in event_types
    assert "Moonset" in event_types
    assert len(forecast.events) == 8


def test_parse_tide_output_matches_xtide_output_with_timezone_and_moon_events():
    forecast = parse_tide_output(
        """
        2026-10-29 12:44 PM Moonset
        2026-10-29 02:36 PM PDT 7.37 feet Low Tide
        2026-10-29 05:55 PM PDT Sunset
        2026-10-29 07:02 PM PDT 9.78 feet High Tide
        2026-10-29 08:16 PM PDT Moonrise
        2026-10-30 02:44 AM PDT -2.57 feet Low Tide
        """,
        station="Test Station",
    )
    event_types = {event.event_type for event in forecast.events}
    assert "Moonset" in event_types
    assert "Moonrise" in event_types
    assert "Low" in event_types
    assert "High" in event_types
    assert "Sunset" in event_types
    assert len(forecast.events) == 6


def test_parse_tide_output_matches_openwater_metric_format():
    forecast = parse_tide_output(
        """
        2026-10-31 11:09 AM PDT 3.20 meters High Tide
        2026-10-31 02:19 PM PDT Moonset
        2026-10-31 05:05 PM PDT 2.31 meters Low Tide
        2026-10-31 05:51 PM PDT Sunset
        2026-11-01 03:35 AM PST -0.31 meters Low Tide
        2026-11-01 11:17 AM PST 3.17 meters High Tide
        """,
        station="La Conner, WA, United States",
    )

    assert len(forecast.events) == 6
    high_events = [event for event in forecast.events if event.event_type == "High"]
    low_events = [event for event in forecast.events if event.event_type == "Low"]
    assert high_events[0].height == 3.20
    assert high_events[0].height_unit == "m"
    assert low_events[0].height == 2.31
    assert low_events[1].height == -0.31
    assert low_events[1].height_unit == "m"


def test_future_filter_keeps_only_upcoming_events():
    now = datetime(2026, 10, 29, 12, 0)
    events = [
        TideReading(datetime(2026, 10, 28, 5, 0), "Low", 1.2),
        TideReading(datetime(2026, 10, 29, 12, 30), "High", 5.9),
        TideReading(datetime(2026, 10, 29, 18, 15), "Low", 1.1),
        TideReading(datetime(2026, 10, 30, 6, 0), "Sunrise", None),
    ]
    future = [event for event in sorted(events, key=lambda item: item.timestamp) if event.timestamp >= now]
    assert len(future) == 3
    assert future[0].timestamp.date() == now.date()
    assert future[-1].timestamp.date() != datetime(2026, 10, 28, 5, 0).date()


def test_default_location_is_not_palo_alto():
    cfg = TideClockConfig()
    assert cfg.station != "Palo Alto Yacht Harbor, San Francisco Bay, California"
    assert cfg.latitude is None
    assert cfg.longitude is None


def test_config_defaults_are_valid():
    cfg = TideClockConfig()
    assert cfg.station
    assert cfg.xtide_path
    assert cfg.harmonics_url
    assert cfg.tide_height_unit == "ft"
    assert cfg.refresh_seconds == 21600
    assert cfg.harmonics_refresh_hours > 0
    assert cfg.latitude is None or -90 <= cfg.latitude <= 90
    assert cfg.longitude is None or -180 <= cfg.longitude <= 180


def test_parse_coordinate_handles_cardinal_directions():
    assert parse_coordinate("48.4N", "latitude") == 48.4
    assert parse_coordinate("48.4S", "latitude") == -48.4
    assert parse_coordinate("122.6W", "longitude") == -122.6
    assert parse_coordinate("73.1E", "longitude") == 73.1
    assert TideClockConfig.from_args(["--latitude", "48.4N", "--longitude", "122.6W"]).latitude == 48.4
    assert TideClockConfig.from_args(["--latitude", "48.4N", "--longitude", "122.6W"]).longitude == -122.6


def test_config_accepts_harmonics_url_and_unit_aliases():
    cfg = TideClockConfig.from_args(
        [
            "--harmonics-url",
            "https://api.github.com/repos/openwatersio/slackwater-database/releases/latest",
            "--tide-height-unit",
            "f",
        ]
    )
    assert cfg.harmonics_url.endswith("/releases/latest")
    assert cfg.tide_height_unit == "ft"


def test_config_accepts_walkable_max_height():
    cfg = TideClockConfig.from_args(["--walkable-max-height", "6.4"])
    assert cfg.walkable_max_height == 6.4


def test_config_accepts_kayakable_min_height():
    cfg = TideClockConfig.from_args(["--kayakable-min-height", "4.0"])
    assert cfg.kayakable_min_height == 4.0


def test_xtide_station_output_parses_lat_lon():
    sample = '''
La Conner, Swinomish Channel, Washington
48.3917° N, 122.4970° W
'''
    assert parse_station_coordinates(sample) == (48.3917, -122.497)


def test_noaa_forecast_parser_extracts_current_conditions():
    payload = {
        "properties": {
            "forecast": "https://api.weather.gov/gridpoints/OKX/38,35/forecast",
            "periods": [
                {
                    "name": "This Afternoon",
                    "temperature": 68,
                    "temperatureUnit": "F",
                    "windSpeed": "8 mph",
                    "shortForecast": "Sunny",
                    "startTime": "2026-10-29T15:00:00-07:00",
                    "endTime": "2026-10-29T18:00:00-07:00",
                },
                {
                    "name": "Tonight",
                    "temperature": 58,
                    "temperatureUnit": "F",
                    "windSpeed": "6 mph",
                    "shortForecast": "Clear",
                    "startTime": "2026-10-29T18:00:00-07:00",
                    "endTime": "2026-10-30T06:00:00-07:00",
                },
            ],
        }
    }

    from app.weather import parse_weather_payload

    weather = parse_weather_payload(payload)
    assert weather.current_temp == 68
    assert weather.wind_speed == "8 mph"
    assert weather.short_forecast == "Sunny"
    assert weather.summary.startswith("Sunny")
    assert "This Afternoon" in weather.today_summary

    night_payload = {
        "properties": {
            "forecast": "https://api.weather.gov/gridpoints/OKX/38,35/forecast",
            "periods": [
                {
                    "name": "This Afternoon",
                    "temperature": 68,
                    "temperatureUnit": "F",
                    "windSpeed": "8 mph",
                    "shortForecast": "Sunny",
                    "startTime": "2026-10-29T15:00:00-07:00",
                    "endTime": "2026-10-29T18:00:00-07:00",
                },
                {
                    "name": "Tonight",
                    "temperature": 58,
                    "temperatureUnit": "F",
                    "windSpeed": "6 mph",
                    "shortForecast": "Clear",
                    "startTime": "2026-10-29T18:00:00-07:00",
                    "endTime": "2026-10-30T06:00:00-07:00",
                },
            ],
        }
    }

    import app.weather as weather_module
    original_now = weather_module.datetime
    weather_module.datetime = datetime
    try:
        now = datetime.now().astimezone()
        if now.hour >= 18:
            night_weather = weather_module.parse_weather_payload(night_payload)
            assert night_weather.current_temp == 58
            assert "Tonight" in night_weather.today_summary
        else:
            weather = weather_module.parse_weather_payload(payload)
            assert weather.current_temp == 68
    finally:
        weather_module.datetime = original_now


def test_forecast_cards_use_the_current_day_and_state():
    now = datetime(2026, 10, 29, 9, 0)
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 10, 29, 5, 0), "Low", 2.2),
            TideReading(datetime(2026, 10, 29, 11, 0), "High", 4.8),
            TideReading(datetime(2026, 10, 29, 17, 0), "Low", 1.2),
            TideReading(datetime(2026, 10, 29, 23, 0), "High", 5.8),
            TideReading(datetime(2026, 10, 30, 5, 30), "Low", 1.1),
            TideReading(datetime(2026, 10, 30, 11, 30), "High", 6.0),
        ],
    )

    cards = _get_forecast_cards(model, now)
    assert cards[0][0] == "THURSDAY"
    assert cards[0][1] == "HIGH: 5.8 ft\nLOW: 1.2 ft"
    assert model.current_state(now) == "Rising"


def test_walkability_banner_promotes_remaining_time():
    header, detail = _walkability_banner_text(
        "WALKABLE NOW",
        "Now -0.8 ft <= 8.3 ft. About 6h 25m remaining.",
    )

    assert header == "WALKABLE NOW   •   About 6h 25m remaining"
    assert detail == "Now -0.8 ft <= 8.3 ft."


def test_bottom_summary_only_shows_the_next_two_days():
    now = datetime(2026, 10, 29, 9, 0)
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 10, 29, 6, 0), "Sunrise", None),
            TideReading(datetime(2026, 10, 29, 12, 0), "High", 5.8),
            TideReading(datetime(2026, 10, 30, 6, 30), "Sunrise", None),
            TideReading(datetime(2026, 10, 30, 1, 0), "High", 6.1),
            TideReading(datetime(2026, 10, 30, 7, 0), "Low", 2.0),
            TideReading(datetime(2026, 10, 30, 13, 0), "High", 7.2),
            TideReading(datetime(2026, 10, 30, 20, 0), "Low", 0.4),
            TideReading(datetime(2026, 10, 31, 6, 45), "Sunrise", None),
            TideReading(datetime(2026, 10, 31, 12, 5), "High", 6.4),
            TideReading(datetime(2026, 11, 1, 7, 0), "Sunrise", None),
            TideReading(datetime(2026, 11, 1, 12, 10), "High", 6.8),
        ],
    )

    rows = _build_day_rows(model, now, days=2, start_offset=1)
    assert len(rows) == 2
    assert rows[0][0] == "10/30"
    assert rows[0][3] == "01:00 PM"
    assert rows[0][4] == "08:00 PM"
    assert rows[1][0] == "10/31"


def test_fetch_forecast_keeps_late_day_events_within_day_window(tmp_path):
    now = datetime(2026, 10, 29, 12, 0)
    xtide_path = tmp_path / "xtide"
    xtide_path.write_text("#!/bin/sh\ntrue\n")
    output = "\n".join(
        [
            "2026-10-29 12:30 PM High Tide 7.2",
            "2026-10-30 06:20 AM Sunrise",
            "2026-10-30 05:30 PM Sunset",
            "2026-10-30 08:00 PM High Tide 8.4",
            "2026-10-31 07:15 AM Low Tide 1.1",
            "2026-10-31 06:40 PM Sunset",
            "2026-11-01 01:10 AM Low Tide 0.8",
        ]
    )

    import app.xtide as xtide_module

    original_now = xtide_module.datetime
    xtide_module.datetime = type("FixedDateTime", (datetime,), {"now": staticmethod(lambda: now)})
    try:
        import subprocess

        def fake_run(*args, **kwargs):
            assert "-u" in args[0]
            assert "ft" in args[0]
            assert "-b" in args[0]
            assert "-e" in args[0]
            assert "-pi" in args[0]
            return subprocess.CompletedProcess(args[0], 0, stdout=output, stderr="")

        original_run = xtide_module.subprocess.run
        xtide_module.subprocess.run = fake_run
        try:
            forecast = xtide_module.fetch_forecast(str(xtide_path), "Test Station", days=2)
        finally:
            xtide_module.subprocess.run = original_run
    finally:
        xtide_module.datetime = original_now

    dates = {event.timestamp.date() for event in forecast.events}
    assert max(dates) == datetime(2026, 10, 31).date()
    assert min(dates) == datetime(2026, 10, 29).date()
    assert any(event.event_type == "Sunset" for event in forecast.events)


def test_fetch_minute_levels_parses_medium_output(tmp_path):
    xtide_path = tmp_path / "xtide"
    xtide_path.write_text("#!/bin/sh\ntrue\n")
    output = "\n".join(
        [
            "2026-12-20 07:37 AM PST 2.172467",
            "2026-12-20 07:38 AM PST 2.134287",
            "2026-12-20 07:39 AM PST 2.238991",
        ]
    )

    import app.xtide as xtide_module

    original_run = xtide_module.subprocess.run
    original_now = xtide_module.datetime
    xtide_module.datetime = type(
        "FixedDateTime",
        (datetime,),
        {"now": staticmethod(lambda: datetime(2026, 12, 20, 7, 37))},
    )
    try:
        import subprocess

        def fake_run(*args, **kwargs):
            assert args[0][args[0].index("-m") + 1] == "m"
            assert args[0][args[0].index("-s") + 1] == "00:01"
            assert args[0][args[0].index("-b") + 1] == "2026-12-20 07:37"
            return subprocess.CompletedProcess(args[0], 0, stdout=output, stderr="")

        xtide_module.subprocess.run = fake_run
        levels = fetch_minute_levels(str(xtide_path), "Test Station", days=1, output_unit="ft")
    finally:
        xtide_module.subprocess.run = original_run
        xtide_module.datetime = original_now

    assert [level.height for level in levels] == [2.172467, 2.134287, 2.238991]
    assert [level.timestamp.minute for level in levels] == [37, 38, 39]


def test_current_minute_level_advances_each_minute():
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 12, 20, 7, 37), "Minute", 2.134287, "ft"),
            TideReading(datetime(2026, 12, 20, 7, 38), "Minute", 2.238991, "ft"),
            TideReading(datetime(2026, 12, 20, 7, 30), "High", 2.4, "ft"),
        ],
    )

    assert _current_minute_level(model, datetime(2026, 12, 20, 7, 37, 59)).level == 2.134287
    assert _current_minute_level(model, datetime(2026, 12, 20, 7, 38)).level == 2.238991


def test_minute_readings_do_not_change_tide_state():
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 12, 20, 7, 0), "Low", 1.0, "ft"),
            TideReading(datetime(2026, 12, 20, 7, 30), "Minute", 1.4, "ft"),
            TideReading(datetime(2026, 12, 20, 8, 0), "High", 2.5, "ft"),
        ],
    )

    assert model.current_state(datetime(2026, 12, 20, 7, 45)) == "Rising"
    assert model.next_high_low(datetime(2026, 12, 20, 7, 45)).event_type == "High"


def test_summarize_weekly_tides_finds_extrema_and_daily_rows():
    start = datetime(2026, 10, 29, 12, 0)
    events = [
        TideEvent(datetime(2026, 10, 29, 1, 0), "High", 4.0, "ft"),
        TideEvent(datetime(2026, 10, 29, 7, 0), "Low", 1.0, "ft"),
        TideEvent(datetime(2026, 10, 30, 2, 0), "High", 5.2, "ft"),
        TideEvent(datetime(2026, 10, 30, 8, 0), "Low", -0.5, "ft"),
        TideEvent(datetime(2026, 11, 2, 3, 0), "High", 6.8, "ft"),
        TideEvent(datetime(2026, 11, 2, 9, 0), "Low", -1.2, "ft"),
    ]

    summary = summarize_weekly_tides(events, start_time=start, days=7)
    assert summary.highest is not None
    assert summary.lowest is not None
    assert summary.highest.height == 6.8
    assert summary.lowest.height == -1.2
    assert len(summary.daily_high_low) == 7
    assert summary.daily_high_low[0][0] == datetime(2026, 10, 29).date()


def test_monthly_summary_uses_full_month_ahead_window():
    now = datetime(2026, 10, 29, 12, 0)
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 10, 30, 8, 0), "High", 5.2, "ft"),
            TideReading(datetime(2026, 11, 12, 9, 0), "Low", -1.3, "ft"),
            TideReading(datetime(2026, 11, 24, 10, 0), "High", 8.9, "ft"),
            TideReading(datetime(2026, 11, 30, 8, 0), "High", 10.0, "ft"),
        ],
    )

    summary = _monthly_tide_summary(model, now)

    assert summary is not None
    assert summary.highest is not None
    assert summary.highest.height == 8.9
    assert summary.highest.timestamp == datetime(2026, 11, 24, 10, 0)
    assert summary.lowest is not None
    assert summary.lowest.timestamp == datetime(2026, 11, 12, 9, 0)


def test_daylight_summary_reports_remaining_and_total():
    now = datetime(2026, 10, 29, 12, 0)
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 10, 29, 7, 0), "Sunrise", None),
            TideReading(datetime(2026, 10, 29, 17, 0), "Sunset", None),
        ],
    )
    text = _daylight_summary(model, now)
    assert "Daylight remaining 5h" in text
    assert "Total 10h" in text


def test_walkability_status_reports_walkable_now_and_remaining():
    now = datetime(2026, 10, 29, 12, 0)
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 10, 29, 8, 0), "Low", 1.0, "ft"),
            TideReading(datetime(2026, 10, 29, 16, 0), "High", 10.0, "ft"),
            TideReading(datetime(2026, 10, 29, 22, 0), "Low", 0.8, "ft"),
        ],
    )
    walkable, title, detail = _walkability_status(
        model,
        now,
        walkable_threshold=8.3,
        kayakable_minimum=4.0,
        unit="ft",
    )
    assert walkable is True
    assert title == "WALKABLE NOW"
    assert "remaining" in detail.lower()


def test_walkability_status_reports_kayakable_when_tide_is_above_walk_threshold():
    now = datetime(2026, 10, 29, 18, 0)
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 10, 29, 8, 0), "Low", 1.0, "ft"),
            TideReading(datetime(2026, 10, 29, 16, 0), "High", 10.0, "ft"),
            TideReading(datetime(2026, 10, 29, 22, 0), "Low", 0.8, "ft"),
        ],
    )
    walkable, title, detail = _walkability_status(
        model,
        now,
        walkable_threshold=8.3,
        kayakable_minimum=4.0,
        unit="ft",
    )
    assert walkable is False
    assert title == "KAYAKABLE NOW"
    assert "kayakable" in detail.lower()


def test_walkability_status_reports_low_tide_when_below_kayakable_minimum():
    now = datetime(2026, 10, 29, 9, 0)
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 10, 29, 8, 0), "Low", 1.0, "ft"),
            TideReading(datetime(2026, 10, 29, 16, 0), "High", 10.0, "ft"),
            TideReading(datetime(2026, 10, 29, 22, 0), "Low", 0.8, "ft"),
        ],
    )
    walkable, title, detail = _walkability_status(
        model,
        now,
        walkable_threshold=8.3,
        kayakable_minimum=4.0,
        unit="ft",
    )
    assert walkable is False
    assert title == "LOW TIDE"
    assert "kayakable again" in detail.lower()


def test_tide_angle_does_not_snap_to_low_before_low_time_when_previous_extrema_missing():
    now = datetime(2026, 10, 29, 13, 0)
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 10, 29, 14, 36), "Low", -2.6),
            TideReading(datetime(2026, 10, 29, 19, 2), "High", 9.8),
        ],
    )

    angle = _resolve_tide_angle(model, now)
    assert angle is not None
    assert 0.0 < angle < (math.pi / 2)


def test_tide_profile_does_not_snap_to_upcoming_high_when_previous_extrema_missing():
    now = datetime(2026, 10, 29, 13, 0)
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 10, 29, 14, 36), "High", 9.8),
            TideReading(datetime(2026, 10, 29, 19, 2), "Low", -2.6),
        ],
    )

    series = _build_tide_profile_series(model, now, hours=1, samples=4)
    assert series
    first_level = series[0][1]
    assert -2.6 < first_level < 9.8


def test_tide_angle_tracks_countdown_scale_for_short_ebb_window():
    now = datetime(2026, 11, 16, 16, 46)
    model = TideModel(
        station="Test Station",
        readings=[
            TideReading(datetime(2026, 11, 16, 15, 13), "High", 6.7),
            TideReading(datetime(2026, 11, 16, 18, 19), "Low", 6.5),
            TideReading(datetime(2026, 11, 16, 21, 26), "High", 9.8),
        ],
    )

    angle = _resolve_tide_angle(model, now)
    assert angle is not None
    # About 93 minutes to low should render near the "1-2 hours" section, not at midpoint.
    assert 0.6 < angle < 1.2
