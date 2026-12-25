# Phoniebox image — Setup & technical notes

This is the full technical documentation of the [phoniebox-image](README.md)
project: how the image is built, configured, and what happens on first boot.

## Layout

| Path | Purpose |
| --- | --- |
| `config/phoniebox-pi3.yaml` | Image build config (device `rpi3`, user credentials, packages incl. `network-manager` pkg) |
| `layer/phoniebox.yaml` | Custom mmdebstrap layer with Phoniebox base packages + network stack setup (NetworkManager only) |
| `hooks/customize90-phoniebox` | Build hook: clones the Phoniebox source into `/opt/Phoniebox` and enables the first-boot service |
| `rootfs-overlay/` | Files dropped into the image rootfs (first-boot service + scripts + preseed) |

## Login credentials

Set in `config/phoniebox-pi3.yaml` (`device.user1` / `device.user1pass`).
Default: user `phoniebox`, password `Phoniebox1!` — change before building!
The password must satisfy rpi-image-gen's policy (>=8 chars, lower+upper,
digit, special char from `@$!%*?&`).

## Pre-selecting the interactive installer options

The upstream `install-jukebox.sh` is interactive. Instead of piping
answers, `rootfs-overlay/usr/local/sbin/phoniebox-install-unattended`
sources the upstream installer routines directly and skips the three
interactive entry points (`welcome()`, `customize_options()`, `finish()`).
All option variables come from
`rootfs-overlay/etc/phoniebox-image/preseed.env` — edit that file to
change hotspot SSID/password, RFID reader, Samba, WebApp, kiosk mode, etc.

The RFID reader registration is non-interactive (it defaults to
`rc522_spi` / MFRC522 via SPI with standard wiring: CE0, IRQ=GPIO24,
RST=GPIO25). To change the default reader type, set
`RFID_READER_NAME=<module>` in `preseed.env` (e.g. for a different
hardware module), or register it later interactively over SSH:

```
cd ~/RPi-Jukebox-RFID && installation/components/setup_rfid_reader.sh
```

## Network stack

NetworkManager manages the **client** side (connecting to the home WiFi).
The **access point** is run by hostapd, see below.

The base image (`trixie-minbase`) ships `systemd-networkd` + `iwd` and the
`dnsmasq` package enables its own daemon — all three break the hotspot:

* `systemd-networkd` configures `wlan0` itself (`02-wlan0.network`) and
  needs `iwd` for WiFi.
* `iwd` takes the WiFi device over via netifd and blocks
  wpa_supplicant / NetworkManager.
* the standalone `dnsmasq` binds `0.0.0.0:53` and clashes with the
  dnsmasq instance NetworkManager starts for the hotspot
  (`ipv4.method shared` → `--listen-address=10.0.0.1`).

`layer/phoniebox.yaml` therefore enables `NetworkManager.service` and
disables `systemd-networkd`, `systemd-networkd.socket`, `iwd` and
`dnsmasq` at build time, removes `02-wlan0.network` and pins the WiFi
backend to `wpa_supplicant`
(`/etc/NetworkManager/conf.d/99-phoniebox-wifi.conf`).

The `network-manager` *layer* of rpi-image-gen cannot be used for this:
it provides the `network-activator` capability which is already provided
by `systemd-net-min` (required by `trixie-minbase`) → provider conflict
at build time. The package is installed instead and configured in the
custom layer.

## The access point: hostapd, not NetworkManager

NetworkManager can only create access points through its wpa_supplicant
backend, and that does **not** work with the brcmfmac driver of the
Raspberry Pi 3 (BCM43430/1):

```
nl80211: kernel reports: key setting validation failed
wlan0: Could not connect to kernel driver
wlan0: Failed to initialize AP interface
Error: Connection activation failed: 802.1X supplicant took too long to authenticate
```

hostapd drives the same hardware without problems, so the image runs the
access point with hostapd (`/usr/local/sbin/phoniebox-hotspot` +
`phoniebox-hotspot@.service`) and lets NetworkManager keep the client
side. While the access point is up, the radio is taken away from
NetworkManager (`nmcli device set wlan0 managed no`); stopping the
hotspot gives it back.

| Unit | Purpose |
| --- | --- |
| `phoniebox-hotspot@bootstrap.service` | The setup hotspot (`Phoniebox_Setup`) used while the Phoniebox is installed |
| `phoniebox-hotspot@autohotspot.service` | The fallback hotspot (`Phoniebox_Hotspot_phoniebox`) when the box has no internet |
| `phoniebox-autohotspot.timer` | Checks every 2 minutes whether the box has internet and starts/stops the fallback hotspot |

The upstream autohotspot (`ENABLE_AUTOHOTSPOT` in `preseed.env`) is
therefore **disabled** — it uses the broken NetworkManager access point.
The image brings its own hostapd based autohotspot instead, configured
with the same `AUTOHOTSPOT_*` values.

## First-boot flow

1. NetworkManager becomes the active (and only) network manager.
2. If the box is wired and gets internet within 30 s, the installation
   starts right away.
3. If the boot partition contains `phoniebox-wifi.conf`
   (`SSID=`, `PSK=`, optional `COUNTRY=`), the device joins that WiFi
   (up to 120 s).
4. Otherwise the temporary bootstrap hotspot is opened **immediately**
   (default SSID `Phoniebox_Setup`, password-free/open — set
   `BOOTSTRAP_PASSWORD` in the preseed to protect it) and stays up
   until the box has internet.
5. Once the device has internet, the Phoniebox installation runs
   unattended (20–60 min) and the box reboots.

To configure the home WiFi from the bootstrap hotspot, either use the
setup portal (`http://10.0.0.1/` — the phone/computer has to be
connected to the `Phoniebox_Setup` hotspot) or SSH in:

```
ssh phoniebox@10.0.0.1          # password from config/phoniebox-pi3.yaml
sudo phoniebox-wifi-setup "MyHomeSSID" "MyHomePassword" DE
```

Both close the hotspot first — the radio is handed back to
NetworkManager, which then connects to the home WiFi.

The setup portal is a **one time** thing: it serves port 80 while the
Phoniebox is being set up and is stopped when the installation starts, so
the Phoniebox web app (nginx) can take over port 80. If the portal finds
port 80 already taken it exits quietly instead of fighting nginx for the
port. The port can be changed with `PORTAL_PORT` in
`phoniebox-wifi-portal.service`.

Note: while the WiFi device is an access point it cannot scan for other
networks, so the list of nearby networks in the portal is often empty —
type the SSID manually.

After the box reboots it behaves like a normal Phoniebox, including the
autohotspot (`Phoniebox_Hotspot_phoniebox` / `PlayItLoud!`) whenever it
cannot reach a known WiFi (Web App: `http://phoniebox.local`).

## Building

```
cd ../rpi-image-gen
./rpi-image-gen build -S ../phoniebox-image -c ../phoniebox-image/config/phoniebox-pi3.yaml
```

### Disk space

`rpi-image-gen` keeps the chroot and the deploy directory of every build in
`<rpi-image-gen>/work`. A build needs roughly 9 GB (chroot ~1.6 GB, image
~6 GB, deploy ~1.2 GB), so on a small SD card the second build already
runs out of space and dies with

```
E: Sub-process env returned an error code (1)
... /tmp/apt-dpkg-install-XXXX/41-docker.io_..._arm64.deb
```

Free the space of the previous builds before building again (needs root,
the directories belong to the build user):

```
sudo ../phoniebox-image/scripts/clean-build-space.sh ../rpi-image-gen
```

## Logs on the device

* First boot: `/var/log/phoniebox-firstboot.log`
* Installer: `/home/phoniebox/INSTALL-*.log`

The first-boot log contains the output of every `nmcli` call — if the
`Phoniebox_Setup` hotspot does not show up, this is the place to look
(typical causes: `wlan0` is not managed by NetworkManager, the WiFi
device does not support AP mode, or the driver is still busy with a
previous network manager).

## Updating MeTube

MeTube runs as a Docker Compose stack (`/opt/phoniebox-metube/docker-compose.yml`,
started by `phoniebox-metube.service`). New images include the Docker CLI and
Compose v2 plugin (`docker compose`). To repair an older image and update MeTube
on a running box:

```
ssh phoniebox@<box>
cd /opt/phoniebox-metube
sudo apt update
sudo apt install docker.io docker-cli docker-compose
docker compose version
sudo docker compose pull
sudo docker compose up -d
```

These commands restore manual updates on an older image; they do not install
the updated automatic updater. That requires an image built with these changes.

`restart: unless-stopped` keeps the container coming back after reboots; the
downloaded library and MeTube config live outside the container
(`/home/phoniebox/RPi-Jukebox-RFID/shared/audiofolders` and
`/home/phoniebox/metube/config`), so pulling a new image loses nothing.

### Audio output: USB speaker, not the headphone jack

The speaker is a USB sound card and the Pi's built-in headphone jack
(bcm2835) is unused. Two things make USB the default output on a fresh
flash, without any manual command-line step:

1. **The headphone jack is disabled at build time** (`dtparam=audio=off`
   in `/boot/firmware/config.txt`, kept off by `DISABLE_ONBOARD_AUDIO=true`
   in `preseed.env`). No bcm2835 sink exists, so PipeWire/WirePlumber cannot
   elect it as the default.
2. **The Jukebox output mode is set to `usb` during first-boot installation.**
   `/usr/local/sbin/phoniebox-configure-usb-audio` detects any
   `alsa_output.usb-*` sink with `pulsectl`, sets it as the current default
   sink, and stores `pulse.audio_mode: usb` in
   `/home/phoniebox/RPi-Jukebox-RFID/shared/settings/jukebox.yaml` (via the
   official audio configuration routine `run_configure_audio.py`). On every
   start `jukebox-daemon` dynamically resolves the USB sink for that mode and
   calls `set_output(0)`, which sets the system default sink (used by MPD's
   `type "pulse"` output) to it — so swapping to a different USB speaker needs
   no re-configuration.

In the Web App under **Settings → Audio → Audio output method** you can switch
between **USB speaker**, **Built-in headphone jack**, **Bluetooth device** and
**Automatic**. Choosing the built-in jack re-enables onboard audio in
`/boot/firmware/config.txt` and requires a reboot; the Web App offers a
"Reboot now" button for that.

A WirePlumber `priority.session` rule is deliberately **not** used: it only
affects the initial election, while WirePlumber gives an already configured
default (`default.configured.audio.sink`) a +30000 priority bonus, so the
Jukebox daemon (or a manual `wpctl set-default`) would always override it.

To inspect the current routing on the box:

```
wpctl status          # sinks, the * marks the default
```

If you swap to a different USB speaker with a different sink name, re-run
`sudo -u phoniebox /usr/local/sbin/phoniebox-configure-usb-audio` (or the
Jukebox audio configuration tool
`~/RPi-Jukebox-RFID/installation/components/setup_configure_audio.sh` for
manual output selection).

### Automatic idle-time updates

`phoniebox-metube-update.timer` checks hourly with a randomized delay, including
after a missed run. A successful pull is attempted at most once per 24 hours;
busy or failed checks are retried on the next timer run. The update only happens
when both idle checks pass:

1. MPD is not playing anything (`mpc status` shows no `[playing]`), and
2. MeTube's Socket.IO queue contains no active, queued, or scheduled downloads.
   Items waiting for the user to press Start do not block updates.

The checks are repeated after pulling, before recreating a container whose image
changed. This reduces, but cannot eliminate, the chance of interrupting activity
started during the update. MPD being unavailable does not block the update;
an unavailable or unrecognized MeTube queue does. Successful checks are tracked
in `/var/lib/phoniebox-metube/last-successful-check`. Log output goes to the
journal tag `phoniebox-metube-autoupdate`:

```
journalctl -t phoniebox-metube-autoupdate
systemctl list-timers phoniebox-metube-update.timer
```
