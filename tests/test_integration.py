"""Tests for the integration's own setup helpers.

Like the digest tests these import the integration, so they need Home
Assistant available and are skipped when it is not.
"""

import datetime
import types
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("homeassistant", reason="Home Assistant is not installed")

from homeassistant.helpers.device_registry import DeviceEntryType
from ims_motinium import _get_config_value, service_device_info
from ims_motinium import weather_update_coordinator as coordinator_module
from ims_motinium.const import WIND_DIRECTIONS
from ims_motinium.weather import round_if_needed
from ims_motinium.weather_update_coordinator import WeatherUpdateCoordinator

ISRAEL = ZoneInfo("Asia/Jerusalem")


def _entry(data, options):
    return types.SimpleNamespace(data=data, options=options)


def test_setting_missing_from_options_falls_back_to_entry_data():
    """Saving only the digest page must not hide the city in the entry data."""
    entry = _entry({"city": 35, "mode": "daily"}, {"digest_threshold_pm10": 90})

    assert _get_config_value(entry, "city") == 35
    assert _get_config_value(entry, "mode", "hourly") == "daily"


def test_options_win_over_entry_data_and_default_is_last():
    entry = _entry({"city": 35, "update_interval": 60}, {"update_interval": 15})

    assert _get_config_value(entry, "update_interval", 60) == 15
    assert _get_config_value(entry, "language", "en") == "en"
    assert _get_config_value(entry, "images_path") is None


def test_an_entry_is_one_service_device_named_after_it():
    """All of an entry's entities share one device, and it is not hardware."""
    entry = _entry({"name": "Home"}, {})
    entry.entry_id = "abc123"

    device = service_device_info(entry)

    assert device["identifiers"] == {("ims_motinium", "abc123")}
    assert device["name"] == "Home"
    assert device["entry_type"] is DeviceEntryType.SERVICE


def test_entries_get_separate_devices_and_no_entry_gets_none():
    first, second = _entry({}, {}), _entry({}, {})
    first.entry_id, second.entry_id = "one", "two"

    assert (
        service_device_info(first)["identifiers"]
        != service_device_info(second)["identifiers"]
    )
    assert service_device_info(first)["name"] == "IMS Weather"
    assert service_device_info(None) is None


def test_missing_reading_stays_missing_instead_of_raising():
    assert round_if_needed(None, False) is None
    assert round_if_needed("30", False) == 30.0
    assert round_if_needed(21.456, False) == 21.46


def test_unknown_wind_direction_id_is_no_bearing():
    assert WIND_DIRECTIONS.get(8) == 158.0
    assert WIND_DIRECTIONS.get(99) is None


def _day(date, *hours):
    return types.SimpleNamespace(
        date=datetime.datetime.combine(date, datetime.time(), tzinfo=ISRAEL),
        hours=[types.SimpleNamespace(hour=hour) for hour in hours],
    )


def test_today_is_kept_whatever_zone_home_assistant_runs_in(monkeypatch):
    """Midnight is Israel's: the forecast dates are Israeli dates."""
    now = datetime.datetime(2026, 12, 11, 13, 20, tzinfo=ISRAEL)
    monkeypatch.setattr(
        coordinator_module, "dt_util", types.SimpleNamespace(now=lambda tz=None: now)
    )
    forecast = types.SimpleNamespace(
        days=[
            _day(datetime.date(2026, 12, 10), "22:00"),
            _day(datetime.date(2026, 12, 11), "12:00", "13:00", "14:00", "15:00"),
            _day(datetime.date(2026, 12, 12), "00:00"),
        ]
    )

    WeatherUpdateCoordinator._filter_future_forecast(forecast)

    assert [day.date.date() for day in forecast.days] == [
        datetime.date(2026, 12, 11),
        datetime.date(2026, 12, 12),
    ]
    assert [hour.hour for hour in forecast.days[0].hours] == ["14:00", "15:00"]


def test_an_update_is_given_time_for_every_request_it_can_make():
    """Eight requests at most: three documents and five lookup tables."""
    from ims_motinium.weatheril.utils import REQUEST_TIMEOUT

    assert coordinator_module.UPDATE_TIMEOUT >= 8 * REQUEST_TIMEOUT
