# homelab-dashboard

A start page for the home lab. It has:
- a network map and a panel for each box, grouped by VLAN, with a live up/down dot on every admin page and app
- a **Setup** screen to enter IPs, ports and apps, saved for every device
- phone alerts (ntfy) when something goes down or comes back, plus a watchdog in case the whole house goes offline (healthchecks.io)
- an internet speed test (Ookla) with the latest result above the Internet globe; click it to test now
- the version number at the bottom, and a banner when a newer version is on GitHub

The image is `ghcr.io/41ants/homelab-dashboard:latest` and runs on x86 (Unraid, Proxmox) and ARM (Orange Pi).

## Install or switch over in Portainer (Orange Pi)

1. Go to **Stacks → homelab → Editor**. For a new install, use **Stacks → Add stack** → name `homelab` → **Web editor** instead.
2. Replace the contents with [`docker-compose.yml`](docker-compose.yml).
3. Click **Update the stack** (or **Deploy the stack**), with **Re-pull image** turned on.
4. Open `http://<orange-pi-ip>:8090`. The version appears at the bottom of the page.

Your setup is kept: the stack mounts `/opt/homelab-dashboard/site` as `/data`, which is where `config.json` has been all along. On a brand-new folder, the dashboard starts from the example layout.

Alerts are optional and go under **Environment variables** on the stack. `NTFY_URL` (for example `https://ntfy.sh/<long-random-topic>`) turns on phone alerts. `HC_URL` (a healthchecks.io ping URL) turns on the "whole house is offline" watchdog.

## Updating

When the page shows **Update available**:

1. In Portainer, go to **Stacks → homelab**.
2. Click **Update the stack** and turn on **Re-pull image and redeploy**.
3. Reload the dashboard. The version at the bottom should show the new number.

The dashboard checks GitHub every 6 hours. **Check for updates** at the bottom of the page checks right away. With `NTFY_URL` set, you also get a quiet phone notification when an update appears.

## Making a new version

1. Change the code.
2. Raise the number in [`VERSION`](VERSION) (`1.0.0` → `1.0.1` for a fix, `1.1.0` for a feature) and add a line to [`CHANGELOG.md`](CHANGELOG.md).
3. Push to `main`.
4. Wait for the green check in the **Actions** tab (about 2 minutes). Then update from Portainer as above.

Every push to `main` rebuilds `:latest`. The update banner only appears when `VERSION` goes up, so small changes without a version bump install the next time you update anyway.

## One-time GitHub setting

After the first build, open the repo's **Packages** → `homelab-dashboard` → **Package settings** and set **Change visibility → Public**. That lets Portainer pull the image without a login. The image contains only this code, never your setup.

## Speed test

The dashboard runs Ookla's Speedtest CLI from the box it's on, every 6 hours and whenever you click the speed line above the Internet globe. The first test downloads Ookla's tool (about 1 MB) into the data folder, and by running it you accept Ookla's license for personal use. Results are kept in `speedtests.json` next to `config.json`. Change how often it tests, the slow-download alert and the test server under **Setup → Internet speed test**. Settings made there override the environment variables below. **Download CSV** (in Setup, or at the bottom of the page) exports the full history. The test measures that box's own connection, so a 1 Gb port caps results near 940 Mbit/s.

### Running the speed test on a faster box

If the dashboard's box has a slow network port or CPU, run the speed test on another machine and keep the dashboard where it is:

1. On the faster box, add a stack in its Portainer:

   ```yaml
   services:
     speedtest-runner:
       image: ghcr.io/41ants/homelab-dashboard:latest
       container_name: speedtest-runner
       ports:
         - "8089:8089"
       environment:
         MODE: speedtest-runner
         PORT: "8089"
         RUNNER_TOKEN: "pick-a-long-random-string"
       restart: unless-stopped
   ```

2. On the dashboard's stack, add the environment variable `SPEEDTEST_RUNNER_TOKEN` with the same string and update the stack.
3. In **Setup → Internet speed test → Run tests on**, enter the runner's address (e.g. `192.168.1.20:8089`) and Save.

Tests (scheduled and clicked) now run on that box. Results, history and the CSV stay on the dashboard. Update the runner the same way as the dashboard (re-pull the image).

## Hardware stats

Each box can show a line like **CPU 3% · RAM 3.1 / 15.6 GB · 40°C · Disk 4% · Up 3 d** under its name. In Setup, set **Hardware stats** per box:

- **This box**: the machine the dashboard runs on. It reads its own CPU, memory, temperature sensors and disk directly. Nothing to set up.
- **Proxmox API**: a Proxmox host. Shows CPU, memory, root disk, uptime and how many VMs and containers are running (Proxmox doesn't share temperatures through its API). It needs a read-only API token:
  1. In Proxmox, go to **Datacenter → Permissions → API Tokens → Add**. Pick user `root@pam`, set Token ID `dashboard`, and leave **Privilege Separation** ticked. Copy the secret it shows (shown only once).
  2. Go to **Datacenter → Permissions → Add → API Token Permission**. Set path `/`, token `root@pam!dashboard`, role **PVEAuditor** (read-only).
  3. On the dashboard's stack, add `PROXMOX_TOKEN` = `root@pam!dashboard=<the secret>` and update the stack.

  **Temperature (optional):** the Proxmox API has no CPU temperature, but a stats agent (or the speed test runner) running on the Proxmox host does — a container in an LXC shares the host's sensors. Set `PROXMOX_TEMP_AGENT` = `<host:port>` (for example the runner's `192.168.1.50:8089`) on the dashboard's stack, using the same `AGENT_TOKEN`, and the Proxmox card shows temperature too. If no temperature appears, that container can't see the host sensor.

- **Stats agent**: any other Linux box with Docker (a spare PC, Unraid…). Run the small agent container on it; the dashboard reads it at the box's IP on port 8089:

  ```yaml
  services:
    homelab-agent:
      image: ghcr.io/41ants/homelab-dashboard:latest
      container_name: homelab-agent
      network_mode: host
      volumes:
        - /:/hostfs:ro            # disk usage of the box (on Unraid use /mnt/user:/hostfs:ro for the array)
      environment:
        MODE: agent
        PORT: "8089"
        AGENT_TOKEN: "same-long-random-string-as-the-dashboard"
      restart: unless-stopped
  ```

  Set the same string as `AGENT_TOKEN` (or the existing `SPEEDTEST_RUNNER_TOKEN`) on the dashboard's stack. The agent can also be the speed test runner.
- **SNMP (pfSense)**: in pfSense go to **Services → SNMP**. Enable it, set a **Read Community String** (put the same value in `SNMP_COMMUNITY` on the dashboard's stack; the default is `public`), under **Modules** tick **Host Resources**, bind it to the LAN interface, and save. Shows CPU, memory, disk and uptime.

  **Temperature (optional):** pfSense's built-in SNMP can't report temperature. To add it, install the **NET-SNMP** package (**System → Package Manager**), then under **Services → NET-SNMP** enable it with the same community, bound to the LAN interface (the built-in SNMP service and NET-SNMP both use port 161, so run only one). In the pfSense shell create `/root/gettemps.sh`:

  ```sh
  #!/bin/sh
  /sbin/sysctl dev.cpu | /usr/bin/awk '/temperature/ {print $2}' | sed 's/[CF]//g'
  ```

  `chmod +x /root/gettemps.sh`, then in **Services → NET-SNMP → Host Information** add an **Extended Command** named `temp` with program `/root/gettemps.sh`. The dashboard reads it automatically (set `SNMP_TEMP_EXTEND` if you name the command something other than `temp`).

Reading these takes a fraction of a millisecond every 15–30 seconds. Values past a limit turn red and send a phone alert (with `NTFY_URL` set).

## qBittorrent stats

Any app named qBittorrent (or with `"widget": "qbittorrent"` in the JSON) shows live download and upload speed and torrent counts under its name, refreshed every 10 seconds. The dashboard needs to read qBittorrent's Web UI API. Pick one of:

- **No password (recommended):** in qBittorrent, open **Settings → Web UI → Authentication**, tick **Bypass authentication for clients in whitelisted IP subnets**, and add the dashboard box's IP (for example `192.168.1.10/32`).
- **Username and password:** set `QBIT_USERNAME` and `QBIT_PASSWORD` on the dashboard's stack.

If stats can't be read, the row says so, and hovering shows why.

## Navidrome now playing

A box named **Navidrome** (or any box with `"widget": "navidrome"` in the JSON) shows a **Now playing** cell under its Admin panel, refreshed every 10 seconds: how many people are listening, and each track's album art, title, artist (and who's listening, when more than one). It reads Navidrome's Subsonic `getNowPlaying` API, so it needs a Navidrome login: set `NAVIDROME_USER` and `NAVIDROME_PASSWORD` on the dashboard's stack (a regular, non-admin Navidrome user is fine). The password is never sent in the clear — the dashboard uses Subsonic's salted-token scheme, and album art is proxied through the dashboard so the browser never sees the login. When no one is listening it shows *Nobody listening*.

## Setup tips

- **IP (if different)** on an app is only for apps with their own address (a VM, for example). Leave it blank otherwise.
- **Types:** `https` and `http` load the page, `ping` is for devices with no web page (thermostat, camera), `tcp port` tests a non-web port.
- **VLANs:** the box running this needs a pfSense rule allowing it to reach your other VLAN subnets, or things there show as down.
- Saving Setup only works from inside the home network, never through a Cloudflare tunnel.

## Settings (environment variables)

| Variable | Default | What it does |
|---|---|---|
| `PORT` | 8088 | Port for the page (the Orange Pi uses 8090) |
| `INTERVAL` | 60 | Seconds between checks |
| `FAILS` | 2 | Failed checks in a row before an alert |
| `TIMEOUT` | 5 | Seconds to wait for each check |
| `NTFY_URL`, `NTFY_TOKEN` | – | Phone alerts |
| `HC_URL` | – | healthchecks.io watchdog |
| `DASH_URL` | – | Link opened when you tap an alert |
| `SPEEDTEST_EVERY_HOURS` | 6 | Hours between automatic speed tests; `0` = only when you click |
| `SPEEDTEST_ALERT_BELOW` | – | Phone alert when download is below this many Mbit/s (for example `500`) |
| `SPEEDTEST` | 1 | Set to `0` to turn the speed test off |
| `QBIT_USERNAME`, `QBIT_PASSWORD` | – | qBittorrent Web UI login, if you don't use the subnet bypass |
| `NAVIDROME_USER`, `NAVIDROME_PASSWORD` | – | Navidrome login for the now-playing widget |
| `AGENT_TOKEN` | – | Shared token for stats agents and speed test runners (dashboard and agent side) |
| `SNMP_COMMUNITY` | public | pfSense SNMP read community |
| `SNMP_TEMP_EXTEND` | temp | NET-SNMP extend command name for pfSense CPU temperature (blank = off) |
| `PROXMOX_TOKEN` | – | Read-only Proxmox API token, `USER@REALM!TOKENID=SECRET` |
| `PROXMOX_TEMP_AGENT` | – | `host:port` of an agent/runner on the Proxmox host, to show its CPU temperature |
| `HW_TEMP_ALERT`, `HW_DISK_ALERT`, `HW_MEM_ALERT` | 80, 90, 95 | Hardware alert limits (°C, % full, % used) |
| `UPDATE_CHECK` | 1 | Set to `0` to stop checking GitHub for updates |
| `ALLOW_REMOTE_SETUP` | – | Set to `1` to allow saving Setup through a tunnel (not recommended) |
