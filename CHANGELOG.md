# Changelog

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
