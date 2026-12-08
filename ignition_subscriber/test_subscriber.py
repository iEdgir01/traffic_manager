"""Unit tests for the MQTT connection settings (no network, no Discord)."""
import sys
import types

import pytest

# The subscriber imports the Discord notifier at module load; tests only need the MQTT side.
sys.modules.setdefault("discord_bot.discord_notify", types.SimpleNamespace(post_traffic_alerts_async=None))

from ignition_subscriber import subscriber as sub  # noqa: E402

BASE = {"MQTT_BROKER": "broker.example", "MQTT_PORT": "8883", "MQTT_TOPIC": "vehicle.ignition"}


class FakeClient:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *a, **k: self.calls.append((name, a, k))

    def names(self):
        return [c[0] for c in self.calls]


def test_settings_defaults_tls_on():
    s = sub.mqtt_settings(BASE)
    assert s == {"broker": "broker.example", "port": 8883, "topic": "vehicle.ignition",
                 "username": None, "password": None, "tls": True}


def test_tls_off():
    c = FakeClient()
    sub.configure_client(c, sub.mqtt_settings({**BASE, "MQTT_PORT": "1883", "MQTT_TLS": "0"}))
    assert "tls_set" not in c.names()


def test_auth_set_when_username():
    c = FakeClient()
    sub.configure_client(c, sub.mqtt_settings({**BASE, "MQTT_USERNAME": "optiplex", "MQTT_PASSWORD": "pw"}))
    assert ("username_pw_set", ("optiplex", "pw"), {}) in c.calls
    assert "tls_set" in c.names()
    assert ("reconnect_delay_set", (), {"min_delay": 1, "max_delay": 60}) in c.calls


def test_no_auth_when_no_username():
    c = FakeClient()
    sub.configure_client(c, sub.mqtt_settings(BASE))
    assert "username_pw_set" not in c.names()


def test_missing_config_raises():
    with pytest.raises(ValueError):
        sub.mqtt_settings({"MQTT_PORT": "8883"})


def test_on_connect_rc5_message():
    assert sub.describe_rc(5) == "not authorised (check MQTT_USERNAME/MQTT_PASSWORD)"
    assert sub.describe_rc(0) == "connected"


def test_start_uses_async_connect(monkeypatch):
    for k, v in {**BASE, "MQTT_USERNAME": "optiplex", "MQTT_PASSWORD": "pw"}.items():
        monkeypatch.setenv(k, v)
    m = sub.IgnitionMonitor()
    fake = FakeClient()
    m.client = fake
    monkeypatch.setattr(sub.threading, "Thread", lambda **k: types.SimpleNamespace(start=lambda: None))
    m.start()
    names = fake.names()
    assert names.index("connect_async") < names.index("loop_forever")
    assert ("loop_forever", (), {"retry_first_connection": True}) in fake.calls
    assert "connect" not in names  # a blocking connect crashes the container when the broker is down
