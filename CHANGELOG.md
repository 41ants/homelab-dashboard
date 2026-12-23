# Changelog

## 1.6.10

- Now-playing cell moved below the app list, and made a single compact cell (art, title, artist, and a Now playing tag) for one listener; multiple listeners get a labelled list.

## 1.6.9

- Navidrome now-playing is now its own cell under the Admin panel, with album art, title and artist for each listener. Album art is proxied through the dashboard so the browser never sees your Navidrome login.

## 1.6.8

- Navidrome now-playing: the Navidrome card shows how many people are listening and what's playing, under its Admin panel. Set NAVIDROME_USER and NAVIDROME_PASSWORD (see README).

## 1.6.7

- Proxmox CPU temperature, pulled from a stats agent/runner on the Proxmox host (set `PROXMOX_TEMP_AGENT`). The Proxmox API itself has no temperature.

## 1.6.6

- pfSense CPU temperature, when the NET-SNMP package is set up with a `temp` extend command (see README). The built-in pfSense SNMP still can't do temperature.

## 1.6.5

- Removed the GitHub repo link from the footer. Version and update check stay.

## 1.6.4

- Smaller stats font and tighter spacing so the hardware line (CPU, RAM, disk, etc.) stays on one line, even on the Proxmox card.

## 1.6.3

- Disk shows its size as well as how full it is (for example, Disk 29% of 33 TB). Hover for the amount used.

## 1.6.2

- More space between the network map and the cards.
- Cards in a row line up: the Admin panels sit level even when one box's stats wrap to two lines.
- Shorter stats line (RAM 13.6/15.5 GB, VMs 4/5) so it fits on one line more often.

## 1.6.1
- pfSense SNMP: RAM and disk now show. FreeBSD names its root filesystem `/, type: zfs, …`, and the reader now understands that, with the UCD module as a fallback

## 1.6.0
- Hardware stats for every server: **Stats agent** (same image, `MODE=agent`) for other Linux boxes like a spare PC or Unraid, and **SNMP** for pfSense (built-in service, no packages)
- PC temperature sensors (Intel coretemp, AMD k10temp) alongside ARM thermal zones
- Calmer page: refreshes change only the numbers and dots that changed, with no full rebuild, flicker or lost hover; "Checking…" no longer flashes on background checks
- Update check uses GitHub's API, so **Check for updates** sees a new release immediately

## 1.5.0
- Hardware stats on box cards: CPU, RAM, hottest temperature, disk and uptime; for Proxmox also VMs and containers running
- Pick per box in Setup: **This box** (where the dashboard runs, read directly) or **Proxmox API** (read-only token in `PROXMOX_TOKEN`)
- Values past a limit turn red and send a phone alert, plus a note when they recover (`HW_TEMP_ALERT` 80 °C, `HW_DISK_ALERT` 90 %, `HW_MEM_ALERT` 95 %)

## 1.4.0
- qBittorrent rows show live stats every 10 seconds: download/upload speed, torrents downloading, seeding and sharing right now (any app named qBittorrent, or `"widget": "qbittorrent"`)
- Setup: drag the ⋮⋮ handle to reorder apps within a box, or whole boxes (mouse, touch, or arrow keys)
- Compact top: one-line header, shorter headline when several boxes are down, tighter map, layout note moved to the footer

## 1.3.1
- A failed speed test now shows on the speed line ("Last speed test failed") with the reason on hover, instead of quietly showing the previous result

## 1.3.0
- Speed test runner: run the same image with `MODE=speedtest-runner` on a faster box; set **Setup → Internet speed test → Run tests on** to its address. The dashboard stays where it is and keeps the history.
- Runner is token-protected (`RUNNER_TOKEN` on the runner, `SPEEDTEST_RUNNER_TOKEN` on the dashboard) and only answers callers inside the home network
- CSV export gains a `tested_from` column; the speed line's tooltip shows where the test ran

## 1.2.0
- Speed test settings in Setup: how often, slow-download alert, and test server (pick from nearby Ookla servers or Automatic)
- Download speed test history as CSV (Setup and the page footer), with local date, download, upload, ping, jitter, packet loss, server, ISP and result link
- Local time zone in logs and exports

## 1.1.0
- Built-in internet speed test (Ookla Speedtest CLI, downloaded on first use)
- Latest download, upload and ping shown in small text above the Internet globe on the map (under the headline on phones); hover for server and time, click to test now
- Runs every 6 hours by default (`SPEEDTEST_EVERY_HOURS`, 0 = only when clicked); results kept in `speedtests.json`
- Optional phone alert when download drops below `SPEEDTEST_ALERT_BELOW` Mbit/s

## 1.0.1
- Open dashboards pick up Setup changes made in another window or device (within 30 seconds, or right away when you switch back to the tab)
- Saving Setup from an out-of-date window is refused instead of overwriting newer changes
- Opening Setup always loads the latest saved version first

## 1.0.0
- Dashboard with network map, panels per box, VLAN grouping and live up/down status
- Setup screen: boxes, IPs, apps, ports and check types, saved on the server
- Monitor: web, ping and TCP checks, ntfy phone alerts, healthchecks.io watchdog
- Links don't trip pfSense's HTTP_REFERER check
- Version shown on the page, with a banner when a newer version is on GitHub
