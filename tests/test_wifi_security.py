"""Regression coverage for personal Wi-Fi security policy and backend wiring."""

import asyncio
import builtins
import dataclasses
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(REPO_ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

if not hasattr(builtins, "_"):
    builtins._ = lambda text: text  # noqa: E731

from ks_includes.wifi_security import (  # noqa: E402
    PMF_OPTIONAL,
    PMF_REQUIRED,
    personal_security,
    supports_sae_transition,
)

MODERN_NM = "1.32.0"
OLD_NM = "1.31.99"
HEX_64 = "0123456789abcdef" * 4
HEX_64_MIXED = "aAbBcCdDeEfF0123" * 4
RAW_HEX_KEYS = (HEX_64, HEX_64_MIXED, "0" * 64, "F" * 64)
MODERN_VERSIONS = (
    MODERN_NM,
    "1.32",
    "1.32.0-distro",
    "1.32.beta",
    "1.52.1",
    "2.0",
    "10.0",
)
OLD_VERSIONS = (OLD_NM, "1.31.0", "0.99", None, "", "unknown", "1.32-suffix")
BAD_PASSWORDS = (
    "",
    None,
    "abcdefg\0",
    "\0abcdefgh",
    "abcdefgh\0",
    "a" * 7 + "\ud800",
)

GIO_ERROR = None
try:
    import gi

    gi.require_version("NM", "1.0")
    from gi.repository import NM, GLib

    from ks_includes import gio_nm
except (ImportError, ValueError) as exc:  # pragma: no cover - optional dependency
    GIO_ERROR = exc
else:
    import test_network_async as GIO_FIXTURES

SDBUS_ERROR = None
try:
    from ks_includes import sdbus_nm
except (ImportError, ValueError) as exc:  # pragma: no cover - optional dependency
    SDBUS_ERROR = exc

GIO_SKIP = pytest.mark.skipif(GIO_ERROR is not None, reason=f"GIO/NM unavailable: {GIO_ERROR!r}")


class _AwaitableValue:
    """Reusable awaitable for a fake sdbus NetworkManager property."""

    def __init__(self, value=None, error=None):
        self.value = value
        self.error = error

    def __await__(self):
        if self.error is not None:
            raise self.error
        return asyncio.sleep(0, result=self.value).__await__()


@pytest.mark.parametrize(
    "password, valid",
    [
        ("a", False),
        ("a" * 7, False),
        ("a" * 8, True),
        ("a" * 63, True),
        (HEX_64, True),
        ("g" * 64, False),
        ("a" * 65, False),
    ],
)
def test_pure_psk_byte_boundaries(password, valid):
    if valid:
        assert personal_security("WPA-PSK", password) == ("wpa-psk", None)
    else:
        with pytest.raises(ValueError):
            personal_security("WPA-PSK", password)


@pytest.mark.parametrize("version", [MODERN_NM, OLD_NM, None])
@pytest.mark.parametrize(
    "password, valid",
    [
        ("é" * 4, True),
        ("é" * 31 + "a", True),
        ("é" * 32, False),
        ("密" * 20 + "abc", True),
        ("密" * 20 + "abcd", False),
        ("密" * 21 + "ab", False),
    ],
)
def test_unicode_passphrase_byte_boundaries(version, password, valid):
    if valid:
        assert personal_security("WPA-PSK", password) == ("wpa-psk", None)
        expected = ("wpa-psk", PMF_OPTIONAL) if version == MODERN_NM else ("sae", PMF_REQUIRED)
    else:
        with pytest.raises(ValueError):
            personal_security("WPA-PSK", password)
        expected = ("sae", PMF_REQUIRED)
    assert personal_security("WPA-PSK WPA-SAE", password, version) == expected


@pytest.mark.parametrize("version", [MODERN_NM, OLD_NM, None])
@pytest.mark.parametrize("key", RAW_HEX_KEYS)
def test_raw_64_hex_key_policy(version, key):
    assert personal_security("WPA-PSK", key, version) == ("wpa-psk", None)
    assert personal_security("WPA-PSK WPA-SAE", key, version) == (
        "sae",
        PMF_REQUIRED,
    )
    assert personal_security("WPA-SAE", key, version) == ("sae", PMF_REQUIRED)


@pytest.mark.parametrize(
    "version, expected",
    [(version, ("wpa-psk", PMF_OPTIONAL)) for version in MODERN_VERSIONS]
    + [(version, ("sae", PMF_REQUIRED)) for version in OLD_VERSIONS],
)
def test_transition_passphrase_version_matrix(version, expected):
    assert personal_security("WPA-PSK WPA-SAE", "12345678", version) == expected
    assert personal_security("WPA-PSK WPA-SAE", "short", version) == (
        "sae",
        PMF_REQUIRED,
    )


@pytest.mark.parametrize("version", [MODERN_NM, OLD_NM, None, "unknown"])
def test_pure_psk_and_sae_ignore_version(version):
    assert personal_security("WPA-PSK", "12345678", version) == ("wpa-psk", None)
    assert personal_security("WPA-PSK", HEX_64, version) == ("wpa-psk", None)
    assert personal_security("WPA-SAE", "short", version) == ("sae", PMF_REQUIRED)
    assert personal_security("WPA-SAE", HEX_64, version) == ("sae", PMF_REQUIRED)


@pytest.mark.parametrize(
    "encryption, password, version, expected",
    [
        ("WPA-SAE WPA-PSK", "12345678", MODERN_NM, ("wpa-psk", PMF_OPTIONAL)),
        ("WPA-SAE WPA-PSK", "12345678", OLD_NM, ("sae", PMF_REQUIRED)),
        ("  WPA-PSK   WPA-SAE  ", "12345678", MODERN_NM, ("wpa-psk", PMF_OPTIONAL)),
        ("AES WPA-PSK WPA-SAE", "12345678", MODERN_NM, ("wpa-psk", PMF_OPTIONAL)),
        ("WPA-SAE AES WPA-PSK", HEX_64_MIXED, OLD_NM, ("sae", PMF_REQUIRED)),
        ("WPA-PSK WPA-PSK", "12345678", OLD_NM, ("wpa-psk", None)),
        ("WPA-SAE WPA-SAE", "short", MODERN_NM, ("sae", PMF_REQUIRED)),
        ("WPA-PSK WPA-SAE WPA-SAE", "12345678", OLD_NM, ("sae", PMF_REQUIRED)),
    ],
)
def test_token_order_duplicates_and_extra_tokens(encryption, password, version, expected):
    assert personal_security(encryption, password, version) == expected


@pytest.mark.parametrize("encryption", ("WPA-PSK", "WPA-SAE", "WPA-PSK WPA-SAE"))
@pytest.mark.parametrize("password", BAD_PASSWORDS)
def test_empty_nul_and_surrogate_passwords_rejected(encryption, password):
    with pytest.raises(ValueError):
        personal_security(encryption, password, MODERN_NM)


@pytest.mark.parametrize(
    "encryption, password",
    [
        ("WPA-PSK", "abc\x01defgh"),
        ("WPA-SAE", "abc\x01defgh"),
        ("WPA-PSK WPA-SAE", "abc\x01defgh"),
        ("WPA-PSK WPA-SAE", "abc\x7fdefgh"),
    ],
)
def test_control_characters_rejected_in_quoted_psk_range(encryption, password):
    with pytest.raises(ValueError):
        personal_security(encryption, password, MODERN_NM)


@pytest.mark.parametrize("encryption", ("WPA-SAE", "WPA-PSK WPA-SAE"))
@pytest.mark.parametrize("password", ("ab\ncd", "a" * 63 + "\x01"))
def test_control_characters_allowed_outside_quoted_psk_range(encryption, password):
    assert personal_security(encryption, password, MODERN_NM) == (
        "sae",
        PMF_REQUIRED,
    )


@pytest.mark.parametrize(
    "encryption",
    (
        "Open",
        "WEP",
        "802.1x",
        "WPA3-B192",
        "OWE",
        "OWE-TM",
        "wpa-psk",
        "WPA-PSK-extra",
        "WPA-SAE-extra",
        "AES",
        "",
        "   ",
    ),
)
def test_nonpersonal_or_unknown_security_rejected(encryption):
    with pytest.raises(ValueError):
        personal_security(encryption, "12345678", MODERN_NM)


@pytest.mark.parametrize("version", MODERN_VERSIONS)
def test_supports_sae_transition_accepts_modern_versions(version):
    assert supports_sae_transition(version)


@pytest.mark.parametrize(
    "version", OLD_VERSIONS + ("NetworkManager 1.32.0", " 1.32", "v1.32.0", "1", "1.x")
)
def test_supports_sae_transition_rejects_old_and_malformed_versions(version):
    assert not supports_sae_transition(version)


def test_pmf_wire_values():
    assert (PMF_OPTIONAL, PMF_REQUIRED) == (2, 3)


@pytest.fixture
def gio_case():
    case = GIO_FIXTURES.AsyncTests("start")
    case.setUp()
    case.client.get_version = lambda: MODERN_NM
    yield case
    case.tearDown()


def _network(ssid, security):
    return gio_nm.AccessPoint(ssid, "00:11:22:33:44:55", 80, "2.4", "1", security, True, False)


def _build(case, psk, security="WPA-PSK", *, hidden=False, explicit=None):
    case.manager.client = case.client
    case.manager.interface = case.device.interface
    case.manager.snapshot = gio_nm.NetworkSnapshot(
        networks=(_network("Network-8", security),), interface="wlan0"
    )
    return case.manager._build_connection(
        "Network-8",
        psk,
        None,
        "",
        None,
        hidden=hidden,
        security_type=explicit if hidden else None,
    )


def _assert_security(case, connection, psk, key_mgmt, pmf):
    serialized = connection.to_dbus(NM.ConnectionSerializationFlags.ALL)
    restored = NM.SimpleConnection.new_from_dbus(serialized)
    assert restored is not None
    for candidate in (connection, restored):
        security = candidate.get_setting_wireless_security()
        assert security is not None
        assert security.get_key_mgmt() == key_mgmt
        assert security.get_psk() == psk
        assert int(security.get_pmf()) == (0 if pmf is None else pmf)
        assert candidate.verify() and candidate.verify_secrets()
    data = serialized.unpack()["802-11-wireless-security"]
    assert data["key-mgmt"] == key_mgmt and data["psk"] == psk
    assert data.get("pmf") == pmf
    for constraint in ("proto", "pairwise", "group"):
        assert constraint not in data


def _install_security(profile, key_mgmt, pmf=None):
    security = NM.SettingWirelessSecurity.new()
    security.set_property(NM.SETTING_WIRELESS_SECURITY_KEY_MGMT, key_mgmt)
    security.set_property(NM.SETTING_WIRELESS_SECURITY_PSK, "oldpassword")
    if pmf is not None:
        security.set_property(NM.SETTING_WIRELESS_SECURITY_PMF, pmf)
    profile.add_setting(security)


def _advertise(case, ssid, security):
    case.manager.snapshot = dataclasses.replace(
        case.manager.snapshot, networks=(_network(ssid, security),)
    )


@GIO_SKIP
@pytest.mark.parametrize(
    "security, psk, version, key_mgmt, pmf",
    [
        ("WPA-PSK", "12345678", MODERN_NM, "wpa-psk", None),
        ("WPA-PSK", HEX_64_MIXED, MODERN_NM, "wpa-psk", None),
        ("WPA-PSK WPA-SAE", "12345678", MODERN_NM, "wpa-psk", PMF_OPTIONAL),
        ("WPA-PSK WPA-SAE", "é" * 4, MODERN_NM, "wpa-psk", PMF_OPTIONAL),
        ("WPA-PSK WPA-SAE", "é" * 32, MODERN_NM, "sae", PMF_REQUIRED),
        ("WPA-PSK WPA-SAE", HEX_64_MIXED, MODERN_NM, "sae", PMF_REQUIRED),
        ("WPA-PSK WPA-SAE", "12345678", OLD_NM, "sae", PMF_REQUIRED),
        ("WPA-PSK WPA-SAE", "12345678", None, "sae", PMF_REQUIRED),
        ("WPA-SAE", "short", None, "sae", PMF_REQUIRED),
    ],
)
def test_gio_connection_roundtrip(gio_case, security, psk, version, key_mgmt, pmf):
    gio_case.client.get_version = lambda version=version: version
    connection = _build(gio_case, psk, security)
    _assert_security(gio_case, connection, psk, key_mgmt, pmf)


@GIO_SKIP
def test_gio_version_error_retains_sae(gio_case):
    def fail_version():
        raise RuntimeError("version unavailable")

    gio_case.client.get_version = fail_version
    connection = _build(gio_case, "12345678", "WPA-PSK WPA-SAE")
    _assert_security(gio_case, connection, "12345678", "sae", PMF_REQUIRED)


@GIO_SKIP
@pytest.mark.parametrize(
    "explicit, psk, key_mgmt, pmf",
    [
        ("WPA-PSK", HEX_64_MIXED, "wpa-psk", None),
        ("WPA-SAE", "short", "sae", PMF_REQUIRED),
        ("WPA-SAE", HEX_64_MIXED, "sae", PMF_REQUIRED),
    ],
)
def test_gio_hidden_explicit_security(gio_case, explicit, psk, key_mgmt, pmf):
    connection = _build(gio_case, psk, "Open", hidden=True, explicit=explicit)
    _assert_security(gio_case, connection, psk, key_mgmt, pmf)


@GIO_SKIP
def test_gio_hidden_psk_rejects_short_password(gio_case):
    with pytest.raises(ValueError):
        _build(gio_case, "short", "Open", hidden=True, explicit="WPA-PSK")


@GIO_SKIP
@pytest.mark.parametrize(
    "advertised, psk, key_mgmt",
    [("Open", "", None), ("OWE", "", "owe"), ("WEP", "legacykey", "none")],
)
def test_gio_nonpersonal_security_unchanged(gio_case, advertised, psk, key_mgmt):
    connection = _build(gio_case, psk, advertised)
    assert connection.verify()
    security = connection.get_setting_wireless_security()
    if key_mgmt is None:
        assert security is None
    else:
        assert security.get_key_mgmt() == key_mgmt
        assert security.get_psk() is None
        assert int(security.get_pmf()) == 0


@GIO_SKIP
def test_gio_saved_profile_does_not_migrate(gio_case):
    gio_case.start()
    profile = gio_case.profiles[1]
    _install_security(profile, "sae", PMF_REQUIRED)
    _advertise(gio_case, "Network-1", "WPA-SAE")
    assert gio_case.manager.connect("Network-1")
    assert profile.updates == [] and profile.deletions == 0
    assert gio_case.client.calls == ["activate"]
    connection, device, _callback = gio_case.client.activate_callbacks.pop(0)
    assert connection is profile and device is gio_case.device
    security = profile.get_setting_wireless_security()
    assert (security.get_key_mgmt(), security.get_psk(), int(security.get_pmf())) == (
        "sae",
        "oldpassword",
        PMF_REQUIRED,
    )


@GIO_SKIP
@pytest.mark.parametrize(
    "security, psk, key_mgmt, pmf",
    [
        ("WPA-PSK", "newpassword", "wpa-psk", None),
        ("WPA-PSK WPA-SAE", "newpassword", "wpa-psk", PMF_OPTIONAL),
        ("WPA-SAE", "short", "sae", PMF_REQUIRED),
    ],
)
def test_gio_credentials_update_replaces_pmf(gio_case, security, psk, key_mgmt, pmf):
    gio_case.start()
    profile = gio_case.profiles[1]
    _install_security(profile, "sae", PMF_REQUIRED)
    _advertise(gio_case, "Network-1", security)
    assert gio_case.manager.connect("Network-1", psk=psk)
    settings, update_done = profile.updates.pop(0)
    security_data = settings.unpack()["802-11-wireless-security"]
    assert security_data["key-mgmt"] == key_mgmt and security_data["psk"] == psk
    assert security_data.get("pmf") == pmf
    for constraint in ("proto", "pairwise", "group"):
        assert constraint not in security_data
    update_done(profile, None)
    connection, _device, _callback = gio_case.client.activate_callbacks.pop(0)
    assert connection is profile and profile.deletions == 0


@GIO_SKIP
@pytest.mark.parametrize("psk, key_mgmt", [("12345678", "wpa-psk"), ("short", "sae")])
def test_gio_failed_activation_does_not_retry(gio_case, psk, key_mgmt):
    gio_case.start()
    _advertise(gio_case, "Network-8", "WPA-PSK WPA-SAE")
    assert gio_case.manager.connect("Network-8", psk=psk)
    assert gio_case.client.calls == ["add-and-activate"]
    connection, _device, callback = gio_case.client.activate_callbacks.pop(0)
    assert connection.get_setting_wireless_security().get_key_mgmt() == key_mgmt
    active = GIO_FIXTURES.FakeActiveConnection()
    callback(gio_case.client, active)
    active.state = int(NM.ActiveConnectionState.DEACTIVATED)
    gio_case.drain()
    assert gio_case.client.calls == ["add-and-activate"]
    assert gio_case.manager.connecting_ssid is None
    assert [(result.operation, result.success) for result in gio_case.results] == [
        ("connect", False)
    ]


def _sdbus_client(security_type, version=MODERN_NM, *, known=False, error=None, missing=False):
    obj = sdbus_nm.SdbusNm.__new__(sdbus_nm.SdbusNm)
    obj.get_security_type = mock.AsyncMock(return_value=security_type)
    obj.is_known = mock.AsyncMock(return_value=known)
    obj.delete_network = mock.AsyncMock()
    obj._wifi_interface = mock.AsyncMock(return_value="wlan0")
    obj.settings = SimpleNamespace(add_connection=mock.AsyncMock(return_value="/profile/1"))
    obj._unverified_connection = None
    obj.nm = (
        SimpleNamespace() if missing else SimpleNamespace(version=_AwaitableValue(version, error))
    )
    return obj


def _add_network(obj, psk, **kwargs):
    return asyncio.run(obj.add_network("Test", psk, **kwargs))


def _security(key_mgmt, psk, pmf=None):
    result = {"key-mgmt": ("s", key_mgmt), "psk": ("s", psk)}
    if pmf is not None:
        result["pmf"] = ("i", pmf)
    return result


SDBUS_SKIP = pytest.mark.skipif(
    SDBUS_ERROR is not None, reason=f"sdbus backend unavailable: {SDBUS_ERROR!r}"
)


@SDBUS_SKIP
@pytest.mark.parametrize(
    "security_type, psk, version, key_mgmt, pmf",
    [
        ("WPA-PSK", "12345678", MODERN_NM, "wpa-psk", None),
        ("WPA-PSK", HEX_64_MIXED, OLD_NM, "wpa-psk", None),
        ("WPA-PSK WPA-SAE", "12345678", MODERN_NM, "wpa-psk", PMF_OPTIONAL),
        ("WPA-PSK WPA-SAE", "12345678", OLD_NM, "sae", PMF_REQUIRED),
        ("WPA-PSK WPA-SAE", HEX_64_MIXED, OLD_NM, "sae", PMF_REQUIRED),
        ("WPA-SAE WPA-PSK", "12345678", MODERN_NM, "wpa-psk", PMF_OPTIONAL),
        ("WPA-PSK WPA-SAE", "short", MODERN_NM, "sae", PMF_REQUIRED),
        ("WPA-PSK WPA-SAE", "é" * 4, MODERN_NM, "wpa-psk", PMF_OPTIONAL),
        ("WPA-PSK WPA-SAE", "é" * 32, MODERN_NM, "sae", PMF_REQUIRED),
        ("WPA-SAE", "short", MODERN_NM, "sae", PMF_REQUIRED),
    ],
)
def test_sdbus_personal_dictionary(security_type, psk, version, key_mgmt, pmf):
    obj = _sdbus_client(security_type, version)
    assert _add_network(obj, psk) == {"status": "success"}
    properties = obj.settings.add_connection.await_args.args[0]
    security = properties["802-11-wireless-security"]
    assert security == _security(key_mgmt, psk, pmf)
    if pmf is not None:
        assert security["pmf"][0] == "i" and type(security["pmf"][1]) is int
    for constraint in ("proto", "pairwise", "group"):
        assert constraint not in security


@SDBUS_SKIP
@pytest.mark.parametrize("psk, key_mgmt", [("12345678", "wpa-psk"), ("short", "sae")])
def test_sdbus_failed_add_does_not_retry(psk, key_mgmt):
    obj = _sdbus_client("WPA-PSK WPA-SAE")
    obj.settings.add_connection.side_effect = RuntimeError("Unable to save connection")
    result = _add_network(obj, psk)
    assert result["error"] == "unknown"
    obj.settings.add_connection.assert_awaited_once()
    properties = obj.settings.add_connection.await_args.args[0]
    assert properties["802-11-wireless-security"]["key-mgmt"] == ("s", key_mgmt)
    assert obj._unverified_connection is None


@SDBUS_SKIP
@pytest.mark.parametrize(
    "security_type, password",
    [
        ("WPA-PSK", "short"),
        ("WPA-PSK", ""),
        ("WPA-PSK", None),
        ("WPA-PSK", "g" * 64),
        ("WPA-PSK", "a" * 65),
        ("WPA-PSK", "abcdefg\0"),
        ("WPA-PSK", "a" * 7 + "\ud800"),
        ("WPA-PSK", "abc\x01defgh"),
        ("WPA-SAE", ""),
        ("WPA-SAE", "abc\0defgh"),
        ("WPA-PSK WPA-SAE", "abc\x01defgh"),
        ("WPA-SAE WPA-PSK", "\0abcdefgh"),
    ],
)
def test_sdbus_invalid_credentials_do_not_delete(security_type, password):
    obj = _sdbus_client(security_type, known=True)
    result = _add_network(obj, password)
    assert result["error"] == "psk_invalid" and result["message"]
    obj.is_known.assert_not_awaited()
    obj.delete_network.assert_not_awaited()
    obj.settings.add_connection.assert_not_awaited()
    assert obj._unverified_connection is None


@SDBUS_SKIP
@pytest.mark.parametrize(
    "kwargs",
    [
        {"missing": True},
        {"version": None},
        {"error": RuntimeError("version unavailable")},
        {"version": OLD_NM},
    ],
    ids=["missing", "none", "error", "old"],
)
def test_sdbus_unknown_version_retains_sae(kwargs):
    obj = _sdbus_client("WPA-PSK WPA-SAE", **kwargs)
    assert _add_network(obj, "12345678") == {"status": "success"}
    properties = obj.settings.add_connection.await_args.args[0]
    assert properties["802-11-wireless-security"] == _security("sae", "12345678", PMF_REQUIRED)


@SDBUS_SKIP
@pytest.mark.parametrize(
    "advertised, key_mgmt",
    [
        ("Open", "none"),
        ("OWE", "owe"),
        ("WEP", "none"),
        ("802.1x", "wpa-eap"),
        ("WPA3-B192", "wpa-eap-suite-b-192"),
    ],
)
def test_sdbus_nonpersonal_security_unchanged(advertised, key_mgmt):
    obj = _sdbus_client(advertised)
    assert _add_network(obj, "short", eap_method="peap", identity="user") == {"status": "success"}
    properties = obj.settings.add_connection.await_args.args[0]
    security = properties["802-11-wireless-security"]
    assert security["key-mgmt"] == ("s", key_mgmt)
    assert "pmf" not in security


@GIO_SKIP
@SDBUS_SKIP
@pytest.mark.parametrize(
    "security_type, psk, version, key_mgmt, pmf",
    [
        ("WPA-PSK WPA-SAE", "12345678", MODERN_NM, "wpa-psk", PMF_OPTIONAL),
        ("WPA-PSK WPA-SAE", HEX_64_MIXED, MODERN_NM, "sae", PMF_REQUIRED),
        ("WPA-SAE", "short", None, "sae", PMF_REQUIRED),
    ],
)
def test_sdbus_properties_roundtrip_through_libnm(security_type, psk, version, key_mgmt, pmf):
    obj = _sdbus_client(security_type, version)
    assert _add_network(obj, psk) == {"status": "success"}
    properties = obj.settings.add_connection.await_args.args[0]
    settings = {
        name: {
            key: GLib.Variant(signature, list(value) if signature == "ay" else value)
            for key, (signature, value) in setting.items()
        }
        for name, setting in properties.items()
    }
    connection = NM.SimpleConnection.new_from_dbus(GLib.Variant("a{sa{sv}}", settings))
    assert connection is not None
    assert connection.verify() and connection.verify_secrets()
    security = connection.get_setting_wireless_security()
    assert security.get_key_mgmt() == key_mgmt
    assert security.get_psk() == psk
    assert int(security.get_pmf()) == (0 if pmf is None else pmf)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
