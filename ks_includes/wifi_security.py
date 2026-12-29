"""Personal Wi-Fi security settings shared by the NetworkManager backends."""

import re

# Stable values of the NetworkManager 802-11-wireless-security.pmf D-Bus property.
PMF_OPTIONAL = 2
PMF_REQUIRED = 3


def supports_sae_transition(version):
    """SAE was added to NetworkManager's wpa-psk profiles in version 1.32."""
    match = re.match(r"^(\d+)\.(\d+)(?:\.|$)", version or "")
    return bool(match and tuple(map(int, match.groups())) >= (1, 32))


def personal_security(encryption, password, nm_version=None):
    """Return (key-mgmt, pmf), preserving PSK compatibility without disabling SAE.

    NetworkManager >= 1.32 permits both PSK and SAE with ``wpa-psk``; the
    supplicant prefers SAE when the AP, driver and credentials support it.
    Older/unknown versions keep explicit ``sae`` rather than silently using PSK.
    An SAE-only password cannot be stored in a wpa-psk profile, so it must stay
    WPA3-only even when the AP also advertises PSK.
    """
    protocols = encryption.split()
    has_psk = "WPA-PSK" in protocols
    has_sae = "WPA-SAE" in protocols
    if not has_psk and not has_sae:
        raise ValueError(_("Unknown security type"))
    if not password or "\0" in password:
        raise ValueError(_("Invalid password"))

    # Match libnm's byte-length validation. With wpa-psk, 64 hex digits become
    # a binary PSK, leaving no passphrase for SAE on a transition AP. Keep
    # such input as a literal SAE password when SAE is advertised, as before.
    try:
        length = len(password.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise ValueError(_("Invalid password")) from error
    # NM sends 8..63-byte passwords as the supplicant's quoted psk option,
    # even for SAE. That option rejects C0 controls and DEL, unlike sae_password.
    if 8 <= length <= 63 and any(
        ord(character) < 32 or ord(character) == 127 for character in password
    ):
        raise ValueError(_("Invalid password"))
    raw_psk = length == 64 and all(character in "0123456789abcdefABCDEF" for character in password)
    valid_psk = 8 <= length <= 63 or raw_psk
    if has_sae and (
        not has_psk or not valid_psk or raw_psk or not supports_sae_transition(nm_version)
    ):
        return "sae", PMF_REQUIRED
    if not valid_psk:
        raise ValueError(_("Invalid password"))
    # Do not require PMF for PSK fallback on legacy clients. Explicitly enable
    # negotiation for transition APs, independently of a global PMF default.
    return "wpa-psk", PMF_OPTIONAL if has_sae else None
