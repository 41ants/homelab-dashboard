# Changelog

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
