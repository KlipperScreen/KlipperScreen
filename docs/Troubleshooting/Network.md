# Network

The network panel relies on Network-Manager for its operation.

!!! info "Note for Forks"
    The network panel's behavior and dependencies may differ. Please refer to your specific fork documentation or support resources for instructions tailored to your setup.

## Loss of Connection After Installing Network-Manager

If you lose network connection after installing Network-Manager, follow these steps to reconnect:

### Reconnect using KlipperScreen
- **Go to the network panel in KlipperScreen:**
  - Access the network panel in KlipperScreen and select your Wi-Fi network to reconnect.

!!! info "Alternative: using the console"

    - **Option 1: Switch to a local console with keyboard:**
        1. Use `Ctrl + Alt + F1` (or other function keys up to F6) to access a virtual terminal.
        2. Log in and run `nmtui` to manage Wi-Fi connections directly from the console.

    - **Option 2: Connect a LAN cable for SSH access:**
        1. Use SSH to remotely connect to your system.
        2. Run `nmtui` to manage your network connections.


## Wi-Fi networks not listed

The initial scan may take a while, first be patient before assuming it's an issue. and check with other tools like `nmtui`

## WPA2/WPA3 Personal networks

For a WPA2/WPA3 transition network, KlipperScreen uses NetworkManager's
`wpa-psk` profile with optional Protected Management Frames (PMF) on
NetworkManager 1.32 and later. This is **not WPA2-only**: NetworkManager and
the Wi-Fi supplicant negotiate SAE (WPA3) when supported by the access point,
client and password, while retaining PSK compatibility for older clients.
Optional PMF is explicitly set for these profiles rather than inheriting a
daemon default that might disable it.
Protocol and cipher lists are left unrestricted; KlipperScreen does not
implement an authentication-failure retry that switches to a weaker protocol.

WPA3-only networks use `sae` with required PMF and never fall back to PSK.
The same applies when explicitly adding a hidden WPA3 network, or when a
transition network's password cannot be represented as a WPA-PSK credential.
A 64-character password on a network advertising SAE is kept as a literal
SAE password, including when it consists entirely of hexadecimal digits.
On PSK-only networks, 64 hexadecimal digits still represent a raw PSK.
A raw PSK is not an SAE password: it cannot be used to negotiate WPA3, and
many NetworkManager versions cannot exclude SAE from a transition profile
containing such a key. Use the original passphrase for transition networks.

Before NetworkManager 1.32, `wpa-psk` cannot negotiate SAE. For transition
networks with a passphrase, KlipperScreen therefore retains explicit `sae`
rather than silently selecting WPA2. An unavailable or unrecognized daemon
version is handled the same way. These systems require WPA3 support to
connect this way; upgrading NetworkManager enables compatible negotiation.
NetworkManager before 1.22 can force PMF off even for SAE profiles; upgrade
these versions before relying on WPA3.

Existing saved profiles are not automatically migrated. If a previously saved
SAE-only profile cannot connect with an older client, recreate it after
upgrading. To check the **actually negotiated** protocol, inspect the
supplicant's status or the router's client information: a profile's
`key-mgmt` and the scan's advertised security do not prove which protocol is
in use. WPA3 also requires compatible driver, firmware and supplicant support.
Selection is delegated to NetworkManager/supplicant; KlipperScreen does not
reimplement Android's access-point selection or Transition Disable policy.

## Permission error
Usually permissions are set with the installer, try to update and then re-run the installer and reboot


???+ "Alternative workaround for network-manager not having permissions"

    ```sh
    mkdir -p /etc/NetworkManager/conf.d
    sudo nano /etc/NetworkManager/conf.d/any-user.conf
    ```

    in the editor paste this:

    ```ini
    [main]
    auth-polkit=false
    ```

    Then restart the service (or reboot):

    ```sh
    systemctl restart NetworkManager.service
    systemctl restart KlipperScreen.service
    ```
