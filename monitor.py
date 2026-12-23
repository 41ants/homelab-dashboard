#!/usr/bin/env python3
"""Homelab monitor: serves the dashboard page and its setup screen, checks
every address in config.json, writes status.json for the dashboard, pushes
phone alerts through ntfy when something goes down or comes back, and pings
healthchecks.io so you hear about it if the whole house (or this monitor)
goes offline.

A check can be a web address (http/https), ping://<ip> for devices with no
web page, or tcp://<ip>:<port>.

Standard library only. Settings come from environment variables:
  CONFIG        path to config.json            (default /site/config.json)
  STATUS        path to write status.json      (default: next to config.json)
  INTERVAL      seconds between rounds         (default 60)
  TIMEOUT       seconds per check              (default 5)
  FAILS         failed rounds before alerting  (default 2)
  NTFY_URL      e.g. https://ntfy.sh/my-secret-topic   (optional)
  NTFY_TOKEN    access token if your topic needs one   (optional)
  HC_URL        e.g. https://hc-ping.com/<uuid>        (optional)
  DASH_URL      link opened when you tap an alert      (optional)
  PORT          port for the dashboard page            (default 8088, 0 = off)
  ALLOW_REMOTE_SETUP=1  allow setup saves through the tunnel (default: home only)
  DATA          folder for config.json + status.json   (image default /data)
  UPDATE_CHECK=0        turn off the GitHub "update available" check
"""
import csv, hashlib, http.server, io, ipaddress, json, os, re, ssl, socket, subprocess, threading, time, urllib.parse, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

E = os.environ.get
DATA = E("DATA", "")                    # set in the image: /data holds config.json + status.json
CONFIG = E("CONFIG", os.path.join(DATA, "config.json") if DATA else "/site/config.json")
INTERVAL = int(E("INTERVAL", "60"))
TIMEOUT = float(E("TIMEOUT", "5"))
FAILS = max(1, int(E("FAILS", "2")))
NTFY_URL, NTFY_TOKEN = E("NTFY_URL", ""), E("NTFY_TOKEN", "")
HC_URL, DASH_URL = E("HC_URL", ""), E("DASH_URL", "")
PORT = int(E("PORT", "8088"))          # 0 turns the built-in web server off
SITE = E("SITE", os.path.dirname(os.path.abspath(CONFIG)))
ALLOW_REMOTE_SETUP = E("ALLOW_REMOTE_SETUP", "") == "1"
STATUS = E("STATUS", os.path.join(os.path.dirname(os.path.abspath(CONFIG)), "status.json"))
APP_VERSION = E("APP_VERSION", "dev")   # baked into the image at build time
APP_REPO = E("APP_REPO", "")            # owner/name on GitHub, for the update check
UPDATE_CHECK = E("UPDATE_CHECK", "1") != "0" and bool(APP_REPO)
UPDATE_EVERY = 6 * 3600

# Home lab boxes use self-signed certificates; reaching them is what counts.
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # a redirect is an answer: the service is up


OPENER = urllib.request.build_opener(urllib.request.HTTPSHandler(context=CTX), NoRedirect)


def log(msg):
    print(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def probe(url):
    if url.startswith("ping://"):
        return ping(url[7:].strip("/"))
    if url.startswith("tcp://"):
        return tcp(url[6:].strip("/"))
    t = time.monotonic()
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "homelab-monitor"})
    try:
        with OPENER.open(req, timeout=TIMEOUT) as r:
            r.read(256)
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code  # 401/403/404/3xx still means something answered
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as e:
        reason = getattr(e, "reason", e)
        return {"up": False, "error": str(reason)[:120]}
    ms = round((time.monotonic() - t) * 1000)
    if code >= 500:
        return {"up": False, "ms": ms, "code": code, "error": f"HTTP {code}"}
    return {"up": True, "ms": ms, "code": code}


def ping(host):
    """ICMP ping, for devices with no web page (thermostats, cameras)."""
    t = time.monotonic()
    try:
        r = subprocess.run(["ping", "-c", "1", "-W", str(max(1, int(TIMEOUT))), host],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=TIMEOUT + 2)
    except Exception as e:
        return {"up": False, "error": f"ping failed: {e}"[:120]}
    if r.returncode == 0:
        return {"up": True, "ms": round((time.monotonic() - t) * 1000)}
    return {"up": False, "error": "no ping reply"}


def tcp(hostport):
    """Open a TCP connection, for non-web ports (e.g. tcp://192.168.1.1:53)."""
    host, _, port = hostport.rpartition(":")
    t = time.monotonic()
    try:
        with socket.create_connection((host, int(port)), timeout=TIMEOUT):
            pass
        return {"up": True, "ms": round((time.monotonic() - t) * 1000)}
    except Exception as e:
        return {"up": False, "error": str(e)[:120]}


def targets(cfg):
    """{url: label} for every machine admin page and service."""
    out = {}
    for m in cfg.get("machines", []):
        u = m.get("check") or m.get("admin")
        if u:
            out.setdefault(u, f"{m.get('name', '?')} admin")
        for s in m.get("services", []):
            u = s.get("check") or s.get("u")
            if u:
                out.setdefault(u, f"{s.get('n', '?')} on {m.get('name', '?')}")
    return out


def post(url, body=b"", headers=None):
    try:
        req = urllib.request.Request(url, data=body, headers=headers or {}, method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read()
        return True
    except Exception as e:  # never let alerting crash the loop
        log(f"could not reach {url.split('/')[2] if '//' in url else url}: {e}")
        return False


def notify(title, body, down):
    log(f"ALERT {title}: {body}")
    if not NTFY_URL:
        return
    h = {"Title": title, "Priority": "high" if down else "default",
         "Tags": "red_circle" if down else "green_circle"}
    if NTFY_TOKEN:
        h["Authorization"] = f"Bearer {NTFY_TOKEN}"
    if DASH_URL:
        h["Click"] = DASH_URL
    post(NTFY_URL, body.encode(), h)


def write_status(results, labels):
    data = {"checked": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "interval": INTERVAL,
            "results": {u: {**r, "label": labels.get(u, u)} for u, r in results.items()}}
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, STATUS)


def main():
    log(f"monitor starting: every {INTERVAL}s, alert after {FAILS} failed round(s); "
        f"ntfy {'on' if NTFY_URL else 'off'}, healthchecks {'on' if HC_URL else 'off'}")
    streak, alerted = {}, set()
    first = True
    while True:
        start = time.monotonic()
        try:
            with open(CONFIG) as f:
                labels = targets(json.load(f))
        except Exception as e:
            log(f"cannot read {CONFIG}: {e}")
            labels = {}
        urls = list(labels)
        with ThreadPoolExecutor(max_workers=16) as ex:
            results = dict(zip(urls, ex.map(probe, urls)))

        went_down, came_up = [], []
        for u, r in results.items():
            if r["up"]:
                streak[u] = 0
                if u in alerted:
                    alerted.discard(u)
                    came_up.append(labels[u])
            else:
                streak[u] = streak.get(u, 0) + 1
                if streak[u] >= FAILS and u not in alerted:
                    alerted.add(u)
                    went_down.append(f"{labels[u]} ({r.get('error', 'no answer')})")
        for u in list(alerted):  # removed from config
            if u not in results:
                alerted.discard(u)

        if went_down:
            n = len(went_down)
            notify(f"{n} service{'s' if n > 1 else ''} down" if n > 1 else f"{went_down[0].split(' (')[0]} is down",
                   "\n".join(went_down), True)
        if came_up and not first:
            n = len(came_up)
            notify(f"{n} services back up" if n > 1 else f"{came_up[0]} is back up", "\n".join(came_up), False)

        try:
            write_status(results, labels)
        except Exception as e:
            log(f"cannot write {STATUS}: {e}")

        if HC_URL:
            down = sum(1 for r in results.values() if not r["up"])
            post(HC_URL, f"{len(results) - down} up, {down} down".encode())

        up = sum(1 for r in results.values() if r["up"])
        log(f"{up}/{len(results)} up")
        first = False
        WAKE.wait(max(1, INTERVAL - (time.monotonic() - start)))
        WAKE.clear()


# ---------------- web server: the dashboard page + setup saves ----------------

WAKE = threading.Event()  # set after a setup save so the next round runs now
MAX_BODY = 512 * 1024
CONFIG_LOCK = threading.Lock()


def config_rev():
    """Changes every time config.json is written: a fingerprint of its contents."""
    try:
        with open(CONFIG, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()[:16]
    except FileNotFoundError:
        return "none"


def from_home(handler):
    """Setup saves are accepted only from inside the house (any private IP,
    VLANs included), never through the Cloudflare tunnel or another proxy."""
    if ALLOW_REMOTE_SETUP:
        return True
    h = handler.headers
    if h.get("Cf-Connecting-Ip") or h.get("X-Forwarded-For") or h.get("Forwarded"):
        return False
    try:
        ip = ipaddress.ip_address(handler.client_address[0])
        return ip.is_private or ip.is_loopback
    except ValueError:
        return False


def valid_config(d):
    if not isinstance(d, dict) or not isinstance(d.get("machines"), list):
        return "needs a list called machines"
    for m in d["machines"]:
        if not isinstance(m, dict) or not str(m.get("name", "")).strip():
            return "every box needs a name"
        if not isinstance(m.get("services", []), list):
            return f"{m.get('name')}: services must be a list"
        for k in ("admin",):
            if not isinstance(m.get(k, ""), str):
                return f"{m.get('name')}: {k} must be text"
    return None


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=SITE, **k)

    def log_message(self, fmt, *args):
        pass  # keep the container log to monitor lines

    def end_headers(self):
        pth = self.path.split("?")[0]
        if pth != "/api/cover" and (pth.endswith((".json", ".html", "/")) or pth.startswith("/api/")):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def reply(self, code, body, ctype="text/plain; charset=utf-8", headers=None):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def send_file(self, path, headers=None):
        try:
            with open(path, "rb") as f:
                return self.reply(200, f.read(), "application/json", headers)
        except FileNotFoundError:
            return self.reply(404, "not found")

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/api/config", "/config.json"):
            with CONFIG_LOCK:
                return self.send_file(CONFIG, {"X-Config-Rev": config_rev()})
        if p == "/status.json":
            return self.send_file(STATUS)
        if p == "/api/version":
            if "refresh" in self.path:
                check_update(force=True)
            return self.reply(200, json.dumps(version_info()), "application/json")
        if p == "/api/hw":
            return self.reply(200, json.dumps({"stats": HW, "limits": {"temp": HW_TEMP_ALERT, "disk": HW_DISK_ALERT,
                              "mem": HW_MEM_ALERT}, "proxmoxToken": bool(PROXMOX_TOKEN)}), "application/json")
        if p == "/api/widgets":
            return self.reply(200, json.dumps(WIDGETS), "application/json")
        if p == "/api/speedtest":
            return self.reply(200, json.dumps(speed_info()), "application/json")
        if p == "/api/speedtest.csv":
            name = f"speedtests-{datetime.now().strftime('%Y-%m-%d')}.csv"
            return self.reply(200, speed_csv(), "text/csv; charset=utf-8",
                              {"Content-Disposition": f'attachment; filename="{name}"'})
        if p == "/api/speedtest/servers":
            sv = speed_servers()
            return self.reply(200, json.dumps({"servers": sv["list"], "error": sv["error"]}), "application/json")
        if p == "/api/cover":
            qs = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            base, cid = (qs.get("box") or [""])[0], (qs.get("id") or [""])[0]
            if base not in navidrome_bases() or not cid:
                return self.reply(404, "not found")
            try:
                got = navidrome_cover(base, cid)
            except Exception:
                got = None
            if not got:
                return self.reply(404, "not found")
            img, ctype = got
            return self.reply(200, img, ctype, {"Cache-Control": "public, max-age=3600"})
        if p.endswith((".tmp", "config.example.json", "speedtests.json")) or p.startswith("/bin/"):
            return self.reply(404, "not found")
        return super().do_GET()

    def do_PUT(self):
        if self.path.split("?")[0] != "/api/config":
            return self.reply(404, "not found")
        if not from_home(self):
            return self.reply(403, "Setup can only be saved from inside your home network.")
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            return self.reply(413, "layout is empty or too large")
        try:
            d = json.loads(self.rfile.read(n))
        except Exception:
            return self.reply(400, "that isn't valid JSON")
        bad = valid_config(d)
        if bad:
            return self.reply(400, bad)
        with CONFIG_LOCK:
            # Refuse a save made from an out-of-date copy, so it can't wipe newer changes
            # made in another window or on another device.
            base = self.headers.get("If-Match")
            if base and base != config_rev():
                return self.reply(409, "Setup was changed in another window or device since you opened it. "
                                       "Cancel, reopen Setup to load the latest, and make your change again.",
                                  headers={"X-Config-Rev": config_rev()})
            tmp = CONFIG + ".tmp"
            with open(tmp, "w") as f:
                json.dump(d, f, indent=2)
                f.write("\n")
            os.replace(tmp, CONFIG)
            rev = config_rev()
        log(f"setup saved from {self.client_address[0]}: {len(d['machines'])} boxes")
        WAKE.set()
        return self.reply(200, "saved", headers={"X-Config-Rev": rev})

    def do_POST(self):
        if self.path.split("?")[0] == "/api/speedtest/run":
            if not from_home(self):
                return self.reply(403, "Speed tests can only be started from inside your home network.")
            started = start_speedtest("button")
            return self.reply(202 if started else 409, json.dumps(speed_info()), "application/json")
        return self.do_PUT()


# ---------------- update check: is there a newer version on GitHub? ----------------

UPD = {"latest": None, "checked": None, "error": None, "told": None}
UPD_LOCK = threading.Lock()


def vtuple(v):
    try:
        return tuple(int(x) for x in str(v).strip().lstrip("v").split("."))
    except ValueError:
        return ()


def check_update(force=False):
    if not UPDATE_CHECK:
        return
    with UPD_LOCK:
        last = UPD["checked"]
        if not force and last and time.time() - last < UPDATE_EVERY:
            return
        if force and last and time.time() - last < 30:
            return  # someone just checked
        # GitHub's API isn't cached the way raw.githubusercontent.com is (up to 5 minutes), so a
        # "Check for updates" click sees a new release right away. Fall back to the raw file.
        urls = [E("UPDATE_URL")] if E("UPDATE_URL") else [
            (f"https://api.github.com/repos/{APP_REPO}/contents/VERSION?ref=main", {"Accept": "application/vnd.github.raw"}),
            (f"https://raw.githubusercontent.com/{APP_REPO}/main/VERSION?t={int(time.time())}", {})]
        try:
            latest, err = None, None
            for item in urls:
                url, extra = item if isinstance(item, tuple) else (item, {})
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "homelab-dashboard", "Cache-Control": "no-cache", **extra})
                    with urllib.request.urlopen(req, timeout=10) as r:
                        latest = r.read(64).decode().strip()
                    break
                except Exception as e:
                    err = e
            if latest is None:
                raise err
            if not vtuple(latest):
                raise ValueError(f"unexpected VERSION contents: {latest!r}")
            UPD.update(latest=latest, error=None)
        except Exception as e:
            UPD["error"] = str(e)[:160]
            log(f"update check failed: {UPD['error']}")
        UPD["checked"] = time.time()
        newer = UPD["latest"] and vtuple(UPD["latest"]) > vtuple(APP_VERSION)
        if newer and UPD["told"] != UPD["latest"]:
            UPD["told"] = UPD["latest"]
            log(f"update available: {APP_VERSION} -> {UPD['latest']}")
            if NTFY_URL:
                h = {"Title": f"Dashboard update {UPD['latest']} available", "Priority": "low", "Tags": "package"}
                if NTFY_TOKEN:
                    h["Authorization"] = f"Bearer {NTFY_TOKEN}"
                post(NTFY_URL, b"In Portainer: Stacks > homelab > Update the stack, with Re-pull image turned on.", h)


def version_info():
    latest = UPD["latest"]
    return {"current": APP_VERSION, "latest": latest, "repo": APP_REPO,
            "update": bool(latest and vtuple(latest) > vtuple(APP_VERSION)),
            "checked": datetime.fromtimestamp(UPD["checked"], timezone.utc).isoformat(timespec="seconds") if UPD["checked"] else None,
            "error": UPD["error"], "enabled": UPDATE_CHECK}


def update_loop():
    while True:
        check_update()
        time.sleep(600)


# ---------------- speed test (Ookla Speedtest CLI) ----------------

SPEED_FILE = os.path.join(os.path.dirname(os.path.abspath(CONFIG)), "speedtests.json")
SPEED_BIN = E("SPEEDTEST_BIN", os.path.join(os.path.dirname(os.path.abspath(CONFIG)), "bin", "speedtest"))
SPEED_EVERY = float(E("SPEEDTEST_EVERY_HOURS") or 6)     # 0 = only when you click
SPEED_MIN_DOWN = float(E("SPEEDTEST_ALERT_BELOW") or 0)   # Mbit/s; 0 = no slow-speed alert
SPEED_VER = "1.2.0"


def speed_settings():
    """Speed test settings from Setup (config.json), falling back to the environment variables."""
    try:
        with open(CONFIG) as f:
            st = json.load(f).get("speedtest") or {}
    except (FileNotFoundError, ValueError, AttributeError):
        st = {}
    def num(v, d):
        try:
            return max(0.0, float(v))
        except (TypeError, ValueError):
            return d
    sid = str(st.get("serverId") or "").strip()
    runner = str(st.get("runner") or E("SPEEDTEST_RUNNER") or "").strip().rstrip("/")
    if runner and not runner.startswith(("http://", "https://")):
        runner = "http://" + runner
    return {"every": num(st.get("everyHours"), SPEED_EVERY), "alert": num(st.get("alertBelow"), SPEED_MIN_DOWN),
            "server": sid if sid.isdigit() else "", "runner": runner}


RUNNER_KEY = E("SPEEDTEST_RUNNER_TOKEN") or E("AGENT_TOKEN", "")   # dashboard side: token for runners/agents
RUNNER_TOKEN = E("RUNNER_TOKEN") or E("AGENT_TOKEN", "")           # runner/agent side: token callers must send


def runner_call(base, path, body=None, timeout=300):
    """Ask the remote speed test runner to do something; returns parsed JSON or raises."""
    h = {"User-Agent": "homelab-dashboard", "Content-Type": "application/json"}
    if RUNNER_KEY:
        h["Authorization"] = f"Bearer {RUNNER_KEY}"
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers=h, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")[:200]
        try:
            msg = json.loads(msg).get("error", msg)
        except ValueError:
            pass
        raise RuntimeError(f"runner said {e.code}: {msg}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"can't reach {base} ({e.reason})")
SPEED = {"running": False, "error": None, "started": None}
SPEED_LOCK = threading.Lock()


def speed_history():
    try:
        with open(SPEED_FILE) as f:
            h = json.load(f)
        return h if isinstance(h, list) else []
    except (FileNotFoundError, ValueError):
        return []


def speed_info():
    h = speed_history()
    last = h[-1] if h else None
    nxt = None
    cfg = speed_settings()
    if cfg["every"] > 0:
        base = last["time"] if last else None
        try:
            t = datetime.fromisoformat(base).timestamp() + cfg["every"] * 3600 if base else time.time()
            nxt = datetime.fromtimestamp(max(t, time.time()), timezone.utc).isoformat(timespec="seconds")
        except ValueError:
            pass
    return {"latest": last, "history": h[-48:], "running": SPEED["running"], "error": SPEED["error"],
            "everyHours": cfg["every"], "alertBelow": cfg["alert"], "serverId": cfg["server"],
            "count": len(h), "next": nxt, "alertsOn": bool(NTFY_URL), "runner": cfg["runner"],
            "runnerToken": bool(RUNNER_KEY)}


def ensure_speed_bin():
    """Download Ookla's Speedtest CLI on first use (a single static binary)."""
    if os.path.exists(SPEED_BIN):
        return
    import platform, tarfile, io
    arch = {"aarch64": "aarch64", "arm64": "aarch64", "x86_64": "x86_64", "amd64": "x86_64",
            "armv7l": "armhf", "armv6l": "armel", "i686": "i386"}.get(platform.machine())
    if not arch:
        raise RuntimeError(f"no Speedtest CLI for this CPU ({platform.machine()})")
    url = E("SPEEDTEST_URL") or f"https://install.speedtest.net/app/cli/ookla-speedtest-{SPEED_VER}-linux-{arch}.tgz"
    log(f"downloading Speedtest CLI: {url}")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "homelab-dashboard"}), timeout=60) as r:
        blob = r.read()
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as t:
        m = t.getmember("speedtest")
        data = t.extractfile(m).read()
    os.makedirs(os.path.dirname(SPEED_BIN), exist_ok=True)
    tmp = SPEED_BIN + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o755)
    os.replace(tmp, SPEED_BIN)


def ookla_test(server=""):
    """Run one Ookla test on this machine and return the result."""
    ensure_speed_bin()
    cmd = [SPEED_BIN, "--accept-license", "--accept-gdpr", "-f", "json", "-p", "no"]
    if server:
        cmd += ["-s", server]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    out = next((l for l in p.stdout.splitlines() if '"type":"result"' in l.replace(" ", "")), "")
    if not out:
        raise RuntimeError((p.stderr or p.stdout or f"exit {p.returncode}").strip().splitlines()[-1][:200])
    d = json.loads(out)
    mbps = lambda k: round(d[k]["bandwidth"] * 8 / 1e6, 2)
    srv = d.get("server", {})
    return {"down": mbps("download"), "up": mbps("upload"),
            "ping": round(d.get("ping", {}).get("latency", 0), 1),
            "jitter": round(d.get("ping", {}).get("jitter", 0), 1),
            "loss": d.get("packetLoss"), "isp": d.get("isp"),
            "server": " ".join(x for x in (srv.get("name"), srv.get("location")) if x),
            "url": d.get("result", {}).get("url")}


def ookla_servers():
    ensure_speed_bin()
    p = subprocess.run([SPEED_BIN, "--accept-license", "--accept-gdpr", "-L", "-f", "json"],
                       capture_output=True, text=True, timeout=60)
    line = next((l for l in p.stdout.splitlines() if l.strip().startswith("{")), "")
    d = json.loads(line) if line else {}
    lst = [{"id": str(x.get("id")), "name": x.get("name"), "location": x.get("location"),
            "country": x.get("country")} for x in d.get("servers", [])]
    if not lst:
        raise RuntimeError(p.stderr.strip()[:200] or "no servers found")
    return lst


def run_speedtest(why):
    try:
        cfg = speed_settings()
        where = urllib.parse.urlsplit(cfg["runner"]).hostname if cfg["runner"] else None
        log(f"speed test starting ({why}{', server ' + cfg['server'] if cfg['server'] else ''}"
            f"{', on ' + where if where else ''})")
        if cfg["runner"]:
            res = runner_call(cfg["runner"], "/api/runner/speedtest", {"server": cfg["server"]})
            if "down" not in res:
                raise RuntimeError(res.get("error") or "the runner returned no result")
        else:
            res = ookla_test(cfg["server"])
        res = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), **{k: res.get(k) for k in
               ("down", "up", "ping", "jitter", "loss", "isp", "server", "url")}, "why": why, "from": where or "local"}
        h = speed_history()[-999:] + [res]
        tmp = SPEED_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(h, f)
        os.replace(tmp, SPEED_FILE)
        SPEED["error"] = None
        log(f"speed test: down {res['down']} Mbit/s, up {res['up']} Mbit/s, ping {res['ping']} ms ({res['server']})")
        if cfg["alert"] and res["down"] < cfg["alert"]:
            notify("Internet is slow", f"Download {res['down']:.0f} Mbit/s (alert below {cfg['alert']:.0f}), "
                                       f"upload {res['up']:.0f} Mbit/s, ping {res['ping']:.0f} ms", True)
    except Exception as e:
        SPEED["error"] = str(e)[:200]
        log(f"speed test failed: {SPEED['error']}")
    finally:
        SPEED["running"] = False


SERVERS = {"at": 0, "list": [], "error": None}


def speed_servers():
    """Nearby Ookla servers, for the Setup dropdown (cached for an hour)."""
    if time.time() - SERVERS["at"] < 3600 and SERVERS["list"]:
        return SERVERS
    runner = speed_settings()["runner"]
    if SERVERS.get("runner") != runner:
        SERVERS.update(at=0, list=[], runner=runner)
    try:
        if runner:
            SERVERS["list"] = runner_call(runner, "/api/runner/servers", timeout=90).get("servers", [])
        else:
            SERVERS["list"] = ookla_servers()
        SERVERS.update(at=time.time(), error=None)
    except Exception as e:
        SERVERS.update(list=[], error=str(e)[:200])
    return SERVERS


def speed_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date_local", "time_utc", "download_mbps", "upload_mbps", "ping_ms", "jitter_ms",
                "packet_loss_pct", "server", "isp", "result_url", "started_by", "tested_from"])
    for r in speed_history():
        try:
            local = datetime.fromisoformat(r["time"]).astimezone().strftime("%Y-%m-%d %H:%M")
        except (KeyError, ValueError):
            local = ""
        w.writerow([local, r.get("time", ""), r.get("down", ""), r.get("up", ""), r.get("ping", ""), r.get("jitter", ""),
                    "" if r.get("loss") is None else r.get("loss"), r.get("server", ""), r.get("isp", ""),
                    r.get("url", ""), r.get("why", ""), r.get("from", "local")])
    return buf.getvalue()


def start_speedtest(why):
    with SPEED_LOCK:
        if SPEED["running"]:
            return False
        SPEED.update(running=True, started=time.time())
    threading.Thread(target=run_speedtest, args=(why,), daemon=True).start()
    return True


def speed_loop():
    time.sleep(120)  # let the container settle first
    while True:
        every = speed_settings()["every"]
        if every > 0:
            h = speed_history()
            try:
                last = datetime.fromisoformat(h[-1]["time"]).timestamp() if h else 0
            except (ValueError, KeyError):
                last = 0
            if time.time() - last >= every * 3600:
                start_speedtest("schedule")
        time.sleep(60)


def seed_config():
    """First run in a fresh /data folder: start from the example layout."""
    example = os.path.join(SITE, "config.example.json")
    if not os.path.exists(CONFIG) and os.path.exists(example):
        os.makedirs(os.path.dirname(os.path.abspath(CONFIG)), exist_ok=True)
        with open(example, "rb") as src, open(CONFIG, "wb") as dst:
            dst.write(src.read())
        log(f"no config yet: started {CONFIG} from the example layout")


# ---------------- app stats: live numbers for apps that have them (qBittorrent) ----------------

QBIT_USER, QBIT_PASS = E("QBIT_USERNAME", ""), E("QBIT_PASSWORD", "")
ND_USER, ND_PASS = E("NAVIDROME_USER", ""), E("NAVIDROME_PASSWORD", "")
WIDGETS = {}          # service URL -> latest stats
QBIT_COOKIES = {}     # base URL -> session cookie
DL_STATES = {"downloading", "forcedDL", "metaDL", "forcedMetaDL"}
STALLED_DL = {"stalledDL"}
UP_ACTIVE = {"uploading", "forcedUP"}
SEED_STATES = UP_ACTIVE | {"stalledUP", "queuedUP"}


def widget_targets():
    """Live-stats targets: qBittorrent apps, and Navidrome boxes/apps (now-playing on the admin link)."""
    out = {}
    try:
        with open(CONFIG) as f:
            cfg = json.load(f)
    except Exception:
        return out

    def kind_of(name, hint):
        name = (name or "").lower()
        return hint or ("qbittorrent" if "qbit" in name else "navidrome" if "navidrome" in name else None)

    for m in cfg.get("machines", []):
        a = m.get("admin") or ""
        if kind_of(m.get("name"), m.get("widget")) == "navidrome" and a.startswith(("http://", "https://")):
            out[a] = "navidrome"   # now-playing shows under the box's Admin panel
        for svc in m.get("services", []):
            u = svc.get("u") or ""
            kind = kind_of(svc.get("n"), svc.get("widget"))
            if kind in ("qbittorrent", "navidrome") and u.startswith(("http://", "https://")):
                out[u] = kind
    return out


class QbitAuth(Exception):
    pass


def qbit_request(base, path, data=None):
    h = {"Referer": base, "User-Agent": "homelab-dashboard"}
    if QBIT_COOKIES.get(base):
        h["Cookie"] = QBIT_COOKIES[base]
    req = urllib.request.Request(base + path, data=data, headers=h, method="POST" if data is not None else "GET")
    try:
        with OPENER.open(req, timeout=TIMEOUT) as r:
            return r.read(), r.headers
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise QbitAuth(e.code)
        raise


def qbit_login(base):
    if not (QBIT_USER and QBIT_PASS):
        raise RuntimeError("qBittorrent asked for a login. In qBittorrent: Settings > Web UI > Authentication, tick "
                           "'Bypass authentication for clients in whitelisted IP subnets' and add this box's IP, "
                           "or set QBIT_USERNAME and QBIT_PASSWORD on the dashboard's stack.")
    QBIT_COOKIES.pop(base, None)
    body = urllib.parse.urlencode({"username": QBIT_USER, "password": QBIT_PASS}).encode()
    try:
        txt, hdrs = qbit_request(base, "/api/v2/auth/login", body)
    except QbitAuth as e:
        raise RuntimeError("qBittorrent rejected the username/password" if str(e) == "401" else
                           "qBittorrent has temporarily banned this box after failed logins")
    if txt.strip().lower().startswith(b"fails"):
        raise RuntimeError("qBittorrent rejected the username/password")
    for c in hdrs.get_all("Set-Cookie") or []:
        name_val = c.split(";", 1)[0]
        if name_val.split("=", 1)[0] == "SID" or name_val.startswith("QBT_SID_"):
            QBIT_COOKIES[base] = name_val
            return
    raise RuntimeError("qBittorrent login gave no session cookie")


def qbit_get(base, path):
    try:
        return json.loads(qbit_request(base, path)[0])
    except QbitAuth:
        qbit_login(base)
        return json.loads(qbit_request(base, path)[0])


def qbit_stats(u):
    parts = urllib.parse.urlsplit(u)
    base = f"{parts.scheme}://{parts.netloc}"
    info = qbit_get(base, "/api/v2/transfer/info")
    torrents = qbit_get(base, "/api/v2/torrents/info")
    states = [t.get("state") for t in torrents if isinstance(t, dict)]
    return {"kind": "qbittorrent", "down": info.get("dl_info_speed", 0), "up": info.get("up_info_speed", 0),
            "downloading": sum(s in DL_STATES for s in states), "stalled": sum(s in STALLED_DL for s in states),
            "uploading": sum(s in UP_ACTIVE for s in states), "seeding": sum(s in SEED_STATES for s in states),
            "total": len(states), "status": info.get("connection_status"),
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def navidrome_stats(u):
    """Who's listening right now, via the Subsonic getNowPlaying API."""
    if not (ND_USER and ND_PASS):
        raise RuntimeError("Navidrome now-playing needs a login: set NAVIDROME_USER and NAVIDROME_PASSWORD on the "
                           "dashboard's stack (a regular Navidrome user is fine).")
    parts = urllib.parse.urlsplit(u)
    base = f"{parts.scheme}://{parts.netloc}"
    salt = os.urandom(6).hex()
    token = hashlib.md5((ND_PASS + salt).encode()).hexdigest()
    q = urllib.parse.urlencode({"u": ND_USER, "t": token, "s": salt, "v": "1.16.1",
                                "c": "homelab-dashboard", "f": "json"})
    req = urllib.request.Request(f"{base}/rest/getNowPlaying.view?{q}", headers={"User-Agent": "homelab-dashboard"})
    with OPENER.open(req, timeout=TIMEOUT) as r:
        resp = json.loads(r.read()).get("subsonic-response", {})
    if resp.get("status") != "ok":
        raise RuntimeError("Navidrome: " + ((resp.get("error") or {}).get("message") or "rejected the login"))
    entries = (resp.get("nowPlaying") or {}).get("entry") or []
    if isinstance(entries, dict):
        entries = [entries]
    now = [e for e in entries if (e.get("minutesAgo") or 0) <= 5]          # "currently" = last 5 minutes
    listeners = sorted({e.get("username") for e in now if e.get("username")})
    tracks = [{"title": e.get("title"), "artist": e.get("artist"), "album": e.get("album"),
               "user": e.get("username"), "cover": e.get("coverArt") or e.get("id")} for e in now]
    return {"kind": "navidrome", "users": len(listeners), "listeners": listeners, "tracks": tracks[:3],
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def navidrome_bases():
    """Base URLs (scheme://host:port) of configured Navidrome boxes, for the cover-art proxy."""
    bases = set()
    for u, kind in widget_targets().items():
        if kind == "navidrome":
            p = urllib.parse.urlsplit(u)
            bases.add(f"{p.scheme}://{p.netloc}")
    return bases


def navidrome_cover(base, cover_id, size=160):
    """Fetch one cover image from Navidrome, authenticated server-side. Returns (bytes, content-type)."""
    if not (ND_USER and ND_PASS):
        return None
    salt = os.urandom(6).hex()
    token = hashlib.md5((ND_PASS + salt).encode()).hexdigest()
    q = urllib.parse.urlencode({"u": ND_USER, "t": token, "s": salt, "v": "1.16.1",
                                "c": "homelab-dashboard", "id": cover_id, "size": size})
    req = urllib.request.Request(f"{base}/rest/getCoverArt.view?{q}", headers={"User-Agent": "homelab-dashboard"})
    with OPENER.open(req, timeout=TIMEOUT) as r:
        ctype = r.headers.get("Content-Type", "image/jpeg")
        if "json" in ctype:            # Navidrome returns a JSON error (not an image) on failure
            return None
        return r.read(), ctype


def widget_loop():
    while True:
        targets = widget_targets()
        for u in list(WIDGETS):
            if u not in targets:
                WIDGETS.pop(u, None)
        for u, kind in targets.items():
            try:
                WIDGETS[u] = navidrome_stats(u) if kind == "navidrome" else qbit_stats(u)
            except Exception as e:
                msg = str(e) if isinstance(e, RuntimeError) else f"can't read stats ({getattr(e, 'reason', e)})"
                if WIDGETS.get(u, {}).get("error") != msg[:300]:
                    log(f"{kind} stats for {u}: {msg[:300]}")
                WIDGETS[u] = {"kind": kind, "error": msg[:300]}
        time.sleep(10)


# ---------------- hardware stats: this box (local) and Proxmox (API) ----------------

PROXMOX_TOKEN = E("PROXMOX_TOKEN", "")      # USER@REALM!TOKENID=SECRET, e.g. root@pam!dashboard=xxxxxxxx-...
# The Proxmox API can't report CPU temperature. Point this at an agent/runner on the Proxmox host
# (host:port, e.g. the speed test runner's LXC) and its temperature is shown on the Proxmox card.
PROXMOX_TEMP_AGENT = E("PROXMOX_TEMP_AGENT", "")
HW_TEMP_ALERT = float(E("HW_TEMP_ALERT") or 80)
HW_DISK_ALERT = float(E("HW_DISK_ALERT") or 90)
HW_MEM_ALERT = float(E("HW_MEM_ALERT") or 95)
HW = {}                 # machine admin URL -> stats
HW_DISK_PATH = E("HW_DISK_PATH") or (("/hostfs" if os.path.isdir("/hostfs") else "/") if E("MODE") in ("agent", "speedtest-runner")
                                     else os.path.dirname(os.path.abspath(CONFIG)))
HW_ALERTS = set()       # (admin, what) currently alerting
_CPU_PREV = None
_PVE_NODE = {}


def read(path):
    with open(path) as f:
        return f.read()


def local_stats():
    global _CPU_PREV
    v = [int(x) for x in read("/proc/stat").splitlines()[0].split()[1:]]
    idle, total = v[3] + (v[4] if len(v) > 4 else 0), sum(v[:8])
    cpu = None
    if _CPU_PREV and total > _CPU_PREV[1]:
        cpu = round(100 * (1 - (idle - _CPU_PREV[0]) / (total - _CPU_PREV[1])), 1)
    _CPU_PREV = (idle, total)
    mem = {l.split(":")[0]: int(l.split()[1]) * 1024 for l in read("/proc/meminfo").splitlines() if l.split(":")[0] in ("MemTotal", "MemAvailable")}
    glob = __import__("glob").glob
    temps = []   # (sensor name, °C, is a CPU sensor)
    for z in sorted(glob("/sys/class/thermal/thermal_zone*")):
        try:
            t = read(z + "/type").strip()
            temps.append((t, int(read(z + "/temp")) / 1000, "cpu" in t or "core" in t or "soc" in t or "pkg" in t))
        except (OSError, ValueError):
            pass
    for h in sorted(glob("/sys/class/hwmon/hwmon*")):
        try:
            name = read(h + "/name").strip()
        except OSError:
            continue
        for ti in sorted(glob(h + "/temp*_input")):
            try:
                label = read(ti.replace("_input", "_label")).strip() if os.path.exists(ti.replace("_input", "_label")) else ""
                v = int(read(ti)) / 1000
            except (OSError, ValueError):
                continue
            if 0 < v < 150:
                temps.append((f"{name} {label}".strip(), v, name in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "acpitz")))
    cpu_t = [t for t in temps if t[2]]
    hot = max(cpu_t or temps, key=lambda t: t[1]) if temps else None
    fs = os.statvfs(HW_DISK_PATH)
    return {"cpu": cpu, "cores": os.cpu_count(), "load": float(read("/proc/loadavg").split()[0]),
            "memUsed": mem["MemTotal"] - mem.get("MemAvailable", 0), "memTotal": mem["MemTotal"],
            "temp": round(hot[1], 1) if hot else None, "tempSensor": hot[0] if hot else None,
            "diskUsed": (fs.f_blocks - fs.f_bfree) * fs.f_frsize, "diskTotal": fs.f_blocks * fs.f_frsize,
            "uptime": int(float(read("/proc/uptime").split()[0]))}


def pve_get(base, path):
    req = urllib.request.Request(base + "/api2/json" + path,
                                 headers={"Authorization": f"PVEAPIToken={PROXMOX_TOKEN}", "User-Agent": "homelab-dashboard"})
    try:
        with OPENER.open(req, timeout=TIMEOUT) as r:
            return json.loads(r.read())["data"]
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise RuntimeError("Proxmox rejected the API token: check PROXMOX_TOKEN (format USER@REALM!TOKENID=SECRET)")
        if e.code == 403:
            raise RuntimeError("the API token has no permission: in Proxmox, Datacenter > Permissions > Add > API Token "
                               "Permission, path /, role PVEAuditor")
        raise RuntimeError(f"Proxmox answered {e.code}")


def proxmox_stats(m):
    if not PROXMOX_TOKEN:
        raise RuntimeError("set PROXMOX_TOKEN on the dashboard's stack (a read-only Proxmox API token)")
    parts = urllib.parse.urlsplit(m.get("admin") or "")
    base = f"{parts.scheme}://{parts.netloc}"
    node = m.get("node") or _PVE_NODE.get(base)
    if not node:
        nodes = pve_get(base, "/nodes")
        node = _PVE_NODE[base] = (nodes[0] if nodes else {}).get("node")
        if not node:
            raise RuntimeError("Proxmox listed no nodes")
    st = pve_get(base, f"/nodes/{node}/status")
    guests = []
    for kind in ("lxc", "qemu"):
        try:
            guests += pve_get(base, f"/nodes/{node}/{kind}")
        except RuntimeError:
            pass
    mem, rootfs = st.get("memory", {}), st.get("rootfs", {})
    load = st.get("loadavg") or [0]
    out = {"cpu": round(float(st.get("cpu", 0)) * 100, 1), "cores": (st.get("cpuinfo") or {}).get("cpus"),
           "load": float(load[0]), "memUsed": mem.get("used"), "memTotal": mem.get("total"),
           "diskUsed": rootfs.get("used"), "diskTotal": rootfs.get("total"), "uptime": st.get("uptime"),
           "guestsRunning": sum(g.get("status") == "running" for g in guests), "guestsTotal": len(guests), "node": node}
    # The Proxmox API has no CPU temperature. If an agent/runner runs on the host (e.g. in an LXC,
    # which shares the host's sensors), pull the temperature from it and merge it in.
    if PROXMOX_TEMP_AGENT:
        try:
            a = agent_stats({"agent": PROXMOX_TEMP_AGENT})
            if a.get("temp") is not None:
                out["temp"], out["tempSensor"] = a["temp"], a.get("tempSensor")
        except Exception:
            pass
    return out


def box_host(m):
    return urllib.parse.urlsplit(m.get("admin") or "").hostname or ""


def agent_stats(m):
    base = (m.get("agent") or f"{box_host(m)}:8089").rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "http://" + base
    return runner_call(base, "/api/agent/stats", timeout=TIMEOUT + 5)


# ---- SNMP v2c (just enough to read HOST-RESOURCES-MIB from pfSense's built-in SNMP service) ----
SNMP_COMMUNITY = E("SNMP_COMMUNITY", "public")
SNMP_PORT = int(E("SNMP_PORT") or 161)
# pfSense's built-in SNMP (bsnmpd) can't report temperature. The NET-SNMP package can, via an
# "Extended Command" that runs a sysctl script. Set this to that command's name (default "temp")
# and the dashboard reads it from the NET-SNMP-EXTEND-MIB. Blank turns it off.
SNMP_TEMP_EXTEND = E("SNMP_TEMP_EXTEND", "temp")


def snmp_extend_temp(host):
    """CPU temperature from a NET-SNMP 'extend' command (NET-SNMP-EXTEND-MIB)."""
    name = SNMP_TEMP_EXTEND
    if not name:
        return None
    idx = ".".join([str(len(name))] + [str(b) for b in name.encode()])
    for base in ("1.3.6.1.4.1.8072.1.3.2.3.1.2." + idx,          # nsExtendOutputFull."name"
                 "1.3.6.1.4.1.8072.1.3.2.4.1.2." + idx + ".1"):  # nsExtendOutLine."name".1
        try:
            v = snmp_request(host, base)[1]
        except Exception:
            return None
        if isinstance(v, str):
            m = re.search(r"-?\d+(?:\.\d+)?", v)
            if m:
                t = float(m.group())
                if -40 <= t <= 150:
                    return round(t, 1)
    return None


def _ber_len(n):
    if n < 128:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag, val):
    return bytes([tag]) + _ber_len(len(val)) + val


def _ber_int(v):
    return _tlv(0x02, v.to_bytes(max(1, (v.bit_length() + 8) // 8), "big", signed=True))


def _ber_oid(oid):
    p = [int(x) for x in oid.strip(".").split(".")]
    out = bytes([40 * p[0] + p[1]])
    for n in p[2:]:
        chunk = [n & 0x7F]
        n >>= 7
        while n:
            chunk.insert(0, 0x80 | (n & 0x7F))
            n >>= 7
        out += bytes(chunk)
    return _tlv(0x06, out)


def _ber_read(buf, i):
    tag, i = buf[i], i + 1
    n = buf[i]; i += 1
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(buf[i:i + k], "big"); i += k
    return tag, buf[i:i + n], i + n


def _ber_items(buf):
    i, out = 0, []
    while i < len(buf):
        tag, val, i = _ber_read(buf, i)
        out.append((tag, val))
    return out


def _oid_str(b):
    p = [b[0] // 40, b[0] % 40]
    n = 0
    for x in b[1:]:
        n = (n << 7) | (x & 0x7F)
        if not x & 0x80:
            p.append(n); n = 0
    return ".".join(map(str, p))


def _snmp_value(tag, val):
    if tag == 0x02:
        return int.from_bytes(val, "big", signed=True)
    if tag in (0x41, 0x42, 0x43, 0x46):
        return int.from_bytes(val, "big")
    if tag == 0x04:
        return val.decode(errors="replace")
    if tag == 0x06:
        return _oid_str(val)
    return None   # NULL, noSuchObject, endOfMibView…


def snmp_request(host, oid, getnext=False):
    rid = int.from_bytes(os.urandom(3), "big")
    vb = _tlv(0x30, _tlv(0x30, _ber_oid(oid) + b"\x05\x00"))
    pdu = _tlv(0xA1 if getnext else 0xA0, _ber_int(rid) + _ber_int(0) + _ber_int(0) + vb)
    msg = _tlv(0x30, _ber_int(1) + _tlv(0x04, SNMP_COMMUNITY.encode()) + pdu)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
        sk.settimeout(min(TIMEOUT, 3))
        for _ in range(2):
            sk.sendto(msg, (host, SNMP_PORT))
            try:
                data = sk.recv(65535)
            except socket.timeout:
                continue
            (_, top), = _ber_items(data)[:1]
            parts = _ber_items(top)                     # version, community, PDU
            fields = _ber_items(parts[2][1])            # request-id, error-status, error-index, varbinds
            if fields[1][1] and int.from_bytes(fields[1][1], "big"):
                return None, None
            (_, vbind), = _ber_items(fields[3][1])[:1]
            (otag, oval), (vtag, vval) = _ber_items(vbind)[:2]
            if vtag in (0x80, 0x81, 0x82):
                return None, None
            return _oid_str(oval), _snmp_value(vtag, vval)
    raise RuntimeError(f"no SNMP answer from {host}: in pfSense, Services > SNMP: enable it, set the read community "
                       f"(SNMP_COMMUNITY on the stack, default 'public'), and tick the Host Resources module")


def snmp_walk(host, prefix, limit=400):
    out, oid = {}, prefix
    for _ in range(limit):
        o, v = snmp_request(host, oid, getnext=True)
        if not o or not o.startswith(prefix + "."):
            break
        out[o[len(prefix) + 1:]] = v
        oid = o
    return out


def snmp_stats(m):
    host = box_host(m)
    loads = [v for v in snmp_walk(host, "1.3.6.1.2.1.25.3.3.1.2").values() if isinstance(v, int)]
    st_tab = snmp_walk(host, "1.3.6.1.2.1.25.2.3.1")
    rows = {}
    for k, v in st_tab.items():
        col, _, idx = k.partition(".")
        rows.setdefault(idx, {})[col] = v
    size = lambda r, c: r[c] * r.get("4", 1) if r and isinstance(r.get(c), int) else None
    descr = lambda r: str(r.get("3") or "")
    # Memory: hrStorageRam. FreeBSD/pfSense lists several RAM-type rows; prefer the "Real Memory" one.
    rams = [r for r in rows.values() if r.get("2") == "1.3.6.1.2.1.25.2.1.2" and (size(r, "5") or 0) > 0]
    mem = next((r for r in rams if "real" in descr(r).lower() or "physical" in descr(r).lower()), None) or \
        (max(rams, key=lambda r: size(r, "5")) if rams else None)
    mem_used, mem_total = size(mem, "6"), size(mem, "5")
    # Root filesystem: "/" on Linux; FreeBSD (pfSense) writes "/, type: zfs, dev: pfSense/ROOT/default".
    root = next((r for r in rows.values() if descr(r) == "/" or descr(r).startswith(("/,", "/ "))), None)
    disk_used, disk_total = size(root, "6"), size(root, "5")
    # Fall back to the UCD module (also built into pfSense) for whatever is still missing.
    if not mem_total:
        kb = lambda o: (lambda v: v * 1024 if isinstance(v, int) else None)(snmp_request(host, o)[1])
        total, avail = kb("1.3.6.1.4.1.2021.4.5.0"), kb("1.3.6.1.4.1.2021.4.6.0")
        cached, buf = kb("1.3.6.1.4.1.2021.4.15.0") or 0, kb("1.3.6.1.4.1.2021.4.14.0") or 0
        if total:
            mem_total, mem_used = total, max(0, total - (avail or 0) - cached - buf)
    if not disk_total:
        paths = snmp_walk(host, "1.3.6.1.4.1.2021.9.1.2")
        idx = next((k for k, v in paths.items() if v == "/"), None)
        if idx:
            t, u = snmp_request(host, f"1.3.6.1.4.1.2021.9.1.6.{idx}")[1], snmp_request(host, f"1.3.6.1.4.1.2021.9.1.8.{idx}")[1]
            if isinstance(t, int) and t > 0:
                disk_total, disk_used = t * 1024, (u or 0) * 1024
    up = snmp_request(host, "1.3.6.1.2.1.25.1.1.0")[1] or snmp_request(host, "1.3.6.1.2.1.1.3.0")[1]
    if not loads and not rows:
        raise RuntimeError("SNMP answered but without Host Resources data: in pfSense, Services > SNMP, tick the "
                           "Host Resources module and save")
    temp = snmp_extend_temp(host)
    out = {"cpu": round(sum(loads) / len(loads), 1) if loads else None, "cores": len(loads) or None,
           "memUsed": mem_used, "memTotal": mem_total, "diskUsed": disk_used, "diskTotal": disk_total,
           "temp": temp, "tempSensor": "NET-SNMP extend" if temp is not None else None,
           "uptime": int(up / 100) if isinstance(up, int) else None}
    if not mem_total or not disk_total:
        out["note"] = "storage rows seen: " + "; ".join(f"{descr(r)[:40]} ({r.get('2', '?').rsplit('.', 1)[-1]})"
                                                        for r in list(rows.values())[:12])
    return out


def hw_check_alerts(m, st):
    pct = lambda a, b: 100 * a / b if a is not None and b else None
    checks = {"temp": (st.get("temp"), HW_TEMP_ALERT, "°C", f"Temperature {st.get('temp')}°C"),
              "disk": (pct(st.get("diskUsed"), st.get("diskTotal")), HW_DISK_ALERT, "%", "Disk {:.0f}% full"),
              "mem": (pct(st.get("memUsed"), st.get("memTotal")), HW_MEM_ALERT, "%", "Memory {:.0f}% used")}
    for what, (val, limit, unit, text) in checks.items():
        key = (m.get("admin"), what)
        if val is None:
            continue
        if val >= limit and key not in HW_ALERTS:
            HW_ALERTS.add(key)
            notify(f"{m.get('name')}: {what} high", text.format(val) + f" (limit {limit:.0f}{unit})", True)
        elif val < limit - 3 and key in HW_ALERTS:
            HW_ALERTS.discard(key)
            notify(f"{m.get('name')}: {what} back to normal", text.format(val), False)


def hw_loop():
    tick = 0
    while True:
        try:
            with open(CONFIG) as f:
                machines = json.load(f).get("machines", [])
        except Exception:
            machines = []
        wanted = {m.get("admin"): m for m in machines if m.get("stats") in ("local", "proxmox", "agent", "snmp") and m.get("admin")}
        for k in list(HW):
            if k not in wanted:
                HW.pop(k, None)
        for admin, m in wanted.items():
            if m["stats"] in ("proxmox", "snmp") and tick % 2:
                continue  # remote APIs every 30 s; this box and agents every 15 s
            try:
                st = {"local": local_stats, "proxmox": proxmox_stats, "agent": agent_stats, "snmp": snmp_stats}[m["stats"]](
                    *(() if m["stats"] == "local" else (m,)))
                st.update(kind=m["stats"], at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                if st.get("cpu") is None and admin in HW:
                    st["cpu"] = HW[admin].get("cpu")
                HW[admin] = st
                hw_check_alerts(m, st)
            except Exception as e:
                msg = str(e)[:300] if isinstance(e, RuntimeError) else f"can't read stats ({getattr(e, 'reason', e)})"[:300]
                if HW.get(admin, {}).get("error") != msg:
                    log(f"hardware stats for {m.get('name')}: {msg}")
                HW[admin] = {"kind": m["stats"], "error": msg}
        tick += 1
        time.sleep(15)


# ---------------- runner mode: only runs speed tests for a dashboard elsewhere ----------------

RUN_LOCK = threading.Lock()


class RunnerHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def reply(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def allowed(self):
        if not from_home(self):
            self.reply(403, {"error": "only callers inside the home network may use this runner"})
            return False
        if RUNNER_TOKEN and self.headers.get("Authorization", "") != f"Bearer {RUNNER_TOKEN}":
            self.reply(401, {"error": "wrong or missing token: the dashboard's SPEEDTEST_RUNNER_TOKEN (or AGENT_TOKEN) "
                                      "must match RUNNER_TOKEN (or AGENT_TOKEN) here"})
            return False
        return True

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/api/version", "/api/runner/health", "/"):
            return self.reply(200, {"mode": E("MODE"), "current": APP_VERSION, "busy": RUN_LOCK.locked(),
                                    "tokenRequired": bool(RUNNER_TOKEN)})
        if p == "/api/agent/stats":
            if not self.allowed():
                return
            try:
                return self.reply(200, local_stats())
            except Exception as e:
                return self.reply(500, {"error": f"agent couldn't read stats: {e}"[:200]})
        if p == "/api/runner/servers":
            if not self.allowed():
                return
            try:
                return self.reply(200, {"servers": ookla_servers()})
            except Exception as e:
                return self.reply(500, {"error": str(e)[:200]})
        return self.reply(404, {"error": "not found"})

    def do_POST(self):
        if self.path.split("?")[0] != "/api/runner/speedtest":
            return self.reply(404, {"error": "not found"})
        if not self.allowed():
            return
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n)) if 0 < n < 4096 else {}
        except ValueError:
            body = {}
        server = str(body.get("server") or "").strip()
        if not RUN_LOCK.acquire(blocking=False):
            return self.reply(409, {"error": "a speed test is already running on the runner"})
        try:
            log(f"runner: speed test for {self.client_address[0]}{' (server ' + server + ')' if server.isdigit() else ''}")
            res = ookla_test(server if server.isdigit() else "")
            log(f"runner: down {res['down']} Mbit/s, up {res['up']} Mbit/s, ping {res['ping']} ms")
            return self.reply(200, res)
        except Exception as e:
            log(f"runner: speed test failed: {e}")
            return self.reply(500, {"error": str(e)[:200]})
        finally:
            RUN_LOCK.release()


def serve_runner():
    srv = http.server.ThreadingHTTPServer(("", PORT), RunnerHandler)
    srv.daemon_threads = True
    log(f"{E('MODE')} listening on port {PORT}" + (" (token required)" if RUNNER_TOKEN else " (no token set)"))
    srv.serve_forever()


def serve():
    srv = http.server.ThreadingHTTPServer(("", PORT), Handler)
    srv.daemon_threads = True
    log(f"dashboard on http://0.0.0.0:{PORT} (serving {SITE})")
    srv.serve_forever()


if __name__ == "__main__" and E("MODE", "") in ("speedtest-runner", "agent"):
    log(f"homelab-dashboard {APP_VERSION} in {E('MODE')} mode (speed tests + hardware stats; disk = {HW_DISK_PATH})")
    os.makedirs(os.path.dirname(SPEED_BIN), exist_ok=True)
    serve_runner()
elif __name__ == "__main__":
    log(f"homelab-dashboard {APP_VERSION}" + (f" ({APP_REPO})" if APP_REPO else ""))
    seed_config()
    if PORT:
        threading.Thread(target=serve, daemon=True).start()
    if UPDATE_CHECK:
        threading.Thread(target=update_loop, daemon=True).start()
    if E("SPEEDTEST", "1") != "0":
        threading.Thread(target=speed_loop, daemon=True).start()
    threading.Thread(target=widget_loop, daemon=True).start()
    threading.Thread(target=hw_loop, daemon=True).start()
    main()
