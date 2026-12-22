"""Car generation like the Android app, cabin temperature only for TCU033, and the registry cleanup of its sensor."""
import pytest

from custom_components.ha_opencarwings import DOMAIN, cleanup, vehicle
from homeassistant.helpers import entity_registry as er_stub


@pytest.mark.parametrize("vin,tcu,code,expected", [
    ("SJNFAAZE0U1", "TCU032", 3, "LEAF AZE0 (2016-17)"),
    ("SJNFAAZE0U1", "TCU033", None, "LEAF ZE1"),
    ("SJNFAAZE0U1", None, 92, "LEAF AZE0"),
    ("SJNFAAZE0U1", None, 146, "LEAF AZE0"),
    ("SJNFAAZE0U1", None, 3, "LEAF ZE0"),
    ("SJNFAAZE0U1", "06.42", None, "LEAF AZE0"),
    ("VZK1234", None, 92, "e-NV200"),
    ("VZK1234", "TCU033", None, "e-NV200 40 kWh (2018+)"),
    ("VSK1234", None, None, "LEAF ZE0"),  # only VZK counts, as in the app
    (None, None, None, "LEAF ZE0"),
])
def test_generation_follows_the_app(vin, tcu, code, expected):
    assert vehicle.car_generation(vin, tcu, code) == expected


def test_cabin_temperature_support():
    assert vehicle.cabin_temp_supported("TCU033") is True
    assert vehicle.cabin_temp_supported("TCU032") is False
    assert vehicle.cabin_temp_supported("06.42") is False
    assert vehicle.cabin_temp_supported(None) is None
    assert vehicle.cabin_temp_supported("") is None


@pytest.mark.parametrize("value,ok", [(21.5, True), (0, True), (-40, False), (87.5, False), (None, False)])
def test_cabin_temperature_sentinels(value, ok):
    assert vehicle.cabin_temp_valid(value) is ok


def test_cleanup_removes_only_cabin_sensor_of_unsupported_cars():
    er_stub.reset()
    er_stub.add("sensor.leaf_cabin_temperature", "e1", unique_id="ha_opencarwings_cabin_temp_V1")
    er_stub.add("sensor.ze1_cabin_temperature", "e1", unique_id="ha_opencarwings_cabin_temp_V2")
    er_stub.add("sensor.leaf_vin", "e1", unique_id="ha_opencarwings_vin_V1")
    removed = cleanup.remove_unsupported_cabin_sensors(er_stub.REGISTRY, ["V1"])
    assert removed == ["sensor.leaf_cabin_temperature"]
    assert sorted(e.entity_id for e in er_stub.REGISTRY.entities) == ["sensor.leaf_vin", "sensor.ze1_cabin_temperature"]


def test_cleanup_with_unknown_tcu_touches_nothing():
    er_stub.reset()
    er_stub.add("sensor.leaf_cabin_temperature", "e1", unique_id="ha_opencarwings_cabin_temp_V1")
    assert cleanup.remove_unsupported_cabin_sensors(er_stub.REGISTRY, []) == []
    assert len(er_stub.REGISTRY.entities) == 1
