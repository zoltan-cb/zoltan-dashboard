#!/usr/bin/env python3
"""Zoltan Dashboard API — serves static files + JSON endpoints on port 7777."""

import json
import os
import subprocess
import time
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

CHROMECAST_DIR = Path(__file__).parent

# Simple in-memory cache: {key: (timestamp, data)}
_cache = {}

def cache_get(key, max_age_s):
    if key in _cache:
        ts, data = _cache[key]
        if time.time() - ts < max_age_s:
            return data
    return None

def cache_set(key, data):
    _cache[key] = (time.time(), data)

def run_cmd(cmd, default=""):
    try:
        return subprocess.check_output(cmd, shell=True, stderr=subprocess.DEVNULL, timeout=5).decode().strip()
    except Exception:
        return default

def fetch_url(url, timeout=10):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ZoltanDashboard/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None

def fetch_rss(url, timeout=10):
    """Fetch and parse RSS feed, return list of (title, link, pubDate_str, parsed_datetime_or_None)."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ZoltanDashboard/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        root = ET.fromstring(raw)
        items = []
        # Handle both RSS and Atom
        ns = {'atom': 'http://www.w3.org/2005/Atom'}
        for item in root.iter('item'):
            title = item.findtext('title', '').strip()
            link = item.findtext('link', '').strip()
            pub = item.findtext('pubDate', '').strip()
            dt = None
            if pub:
                try:
                    dt = parsedate_to_datetime(pub)
                except Exception:
                    pass
            if title:
                items.append({"title": title, "link": link, "pubDate": pub, "dt": dt})
        # Atom fallback
        if not items:
            for entry in root.iter('{http://www.w3.org/2005/Atom}entry'):
                title = ''
                t_el = entry.find('{http://www.w3.org/2005/Atom}title')
                if t_el is not None:
                    title = (t_el.text or '').strip()
                link = ''
                l_el = entry.find('{http://www.w3.org/2005/Atom}link')
                if l_el is not None:
                    link = l_el.get('href', '')
                pub = ''
                p_el = entry.find('{http://www.w3.org/2005/Atom}updated') or entry.find('{http://www.w3.org/2005/Atom}published')
                if p_el is not None:
                    pub = (p_el.text or '').strip()
                if title:
                    items.append({"title": title, "link": link, "pubDate": pub, "dt": None})
        return items
    except Exception:
        return []

def get_headlines():
    cached = cache_get("headlines", 900)
    if cached is not None:
        return cached

    feeds = [
        ("BBC", "http://feeds.bbci.co.uk/news/rss.xml"),
        ("FT", "https://www.ft.com/rss/home/uk"),
        ("Reuters", "https://www.reutersagency.com/feed/"),
    ]
    all_items = []
    for source, url in feeds:
        items = fetch_rss(url)
        for it in items[:5]:
            all_items.append({
                "source": source,
                "title": it["title"],
                "link": it["link"],
                "dt": it["dt"],
            })

    # Sort by datetime if available, newest first
    with_dt = [i for i in all_items if i["dt"]]
    without_dt = [i for i in all_items if not i["dt"]]
    with_dt.sort(key=lambda x: x["dt"], reverse=True)
    combined = with_dt + without_dt

    # Take top 5, strip dt (not JSON serializable)
    result = []
    for item in combined[:5]:
        result.append({"source": item["source"], "title": item["title"], "link": item["link"]})

    cache_set("headlines", result)
    return result

def get_substacks():
    cached = cache_get("substacks", 1800)
    if cached is not None:
        return cached

    feeds = [
        ("Sam Kriss", "https://samkriss.substack.com/feed"),
        ("Scott Alexander", "https://www.astralcodexten.com/feed"),
        ("Noah Smith", "https://www.noahpinion.blog/feed"),
        ("Numb at the Lodge", "https://numbatthelodge.substack.com/feed"),
        ("Serious Trouble", "https://serioustrouble.substack.com/feed"),
    ]
    result = []
    for author, url in feeds:
        items = fetch_rss(url)
        if items:
            it = items[0]
            date_str = it["pubDate"] or ""
            # Try to format nicely
            if it["dt"]:
                try:
                    date_str = it["dt"].strftime("%d %b %Y")
                except Exception:
                    pass
            result.append({
                "title": it["title"],
                "author": author,
                "date": date_str,
                "link": it["link"],
            })

    cache_set("substacks", result)
    return result

def get_nowplaying():
    cached = cache_get("nowplaying", 15)
    if cached is not None:
        return cached

    try:
        raw = subprocess.check_output(
            [os.path.expanduser("~/bin/spotify-api"), "GET", "/v1/me/player/currently-playing"],
            stderr=subprocess.DEVNULL, timeout=10
        ).decode().strip()
        if not raw:
            result = {"playing": False}
        else:
            data = json.loads(raw)
            item = data.get("item")
            if not item:
                result = {"playing": False}
            else:
                artists = ", ".join(a["name"] for a in item.get("artists", []))
                album = item.get("album", {})
                art_url = ""
                images = album.get("images", [])
                if images:
                    art_url = images[0].get("url", "")
                result = {
                    "playing": True,
                    "track": item.get("name", ""),
                    "artist": artists,
                    "album": album.get("name", ""),
                    "progress_ms": data.get("progress_ms", 0),
                    "duration_ms": item.get("duration_ms", 0),
                    "art_url": art_url,
                }
    except Exception:
        result = {"playing": False}

    cache_set("nowplaying", result)
    return result

def get_uptime():
    """System uptime info for the Petri replacement card."""
    cached = cache_get("uptime_info", 60)
    if cached is not None:
        return cached

    last_restart = run_cmd("journalctl -u openclaw --no-pager -n 50 2>/dev/null | grep 'Started openclaw' | tail -1 | awk '{print $1, $2, $3}'")
    session_count = run_cmd("ls ~/.openclaw/logs/ 2>/dev/null | wc -l")
    uptime = run_cmd("uptime -p")
    load = run_cmd("cat /proc/loadavg | awk '{print $1, $2, $3}'")

    result = {
        "last_restart": last_restart or "unknown",
        "uptime": uptime or "unknown",
        "load": load or "unknown",
        "log_files": session_count or "0",
    }
    cache_set("uptime_info", result)
    return result

def get_system():
    try:
        temp_raw = run_cmd("cat /sys/class/thermal/thermal_zone0/temp")
        cpu_temp = round(int(temp_raw) / 1000, 1) if temp_raw else None
    except:
        cpu_temp = None

    fan_rpm = run_cmd("cat /sys/class/hwmon/hwmon*/fan1_input 2>/dev/null | head -1")
    fan_state = run_cmd("cat /sys/class/thermal/cooling_device0/cur_state")

    freq_raw = run_cmd("vcgencmd measure_clock arm")
    cpu_freq = None
    if "=" in str(freq_raw):
        try:
            cpu_freq = round(int(freq_raw.split("=")[1]) / 1_000_000_000, 2)
        except:
            pass

    mem_raw = run_cmd("free -m")
    mem_used = mem_total = None
    for line in mem_raw.splitlines():
        if line.startswith("Mem:"):
            parts = line.split()
            mem_total = int(parts[1])
            mem_used = int(parts[2])
            break

    model = run_cmd("grep -oP 'model=\\K[^ ]+' ~/.openclaw/logs/gateway.log | tail -1")
    if not model:
        model = run_cmd("grep 'agent model' ~/.openclaw/logs/gateway.log | tail -1 | grep -oP 'model[=: ]+\\K\\S+'")

    uptime = run_cmd("uptime -p")

    return {
        "cpu_temp": cpu_temp,
        "fan_rpm": fan_rpm or None,
        "fan_state": fan_state or None,
        "cpu_freq_ghz": cpu_freq,
        "mem_used_mb": mem_used,
        "mem_total_mb": mem_total,
        "model": model or "unknown",
        "uptime": uptime or "unknown",
    }

def get_transport():
    lines = {
        "360": "https://api.tfl.gov.uk/Line/360/Status",
        "452": "https://api.tfl.gov.uk/Line/452/Status",
        "piccadilly": "https://api.tfl.gov.uk/Line/piccadilly/Status",
        "district": "https://api.tfl.gov.uk/Line/district/Status",
        "circle": "https://api.tfl.gov.uk/Line/circle/Status",
    }
    result = {}
    for name, url in lines.items():
        data = fetch_url(url)
        if data and len(data) > 0:
            status = data[0].get("lineStatuses", [{}])[0]
            desc = status.get("statusSeverityDescription", "Unknown")
            reason = status.get("reason", "")
            result[name] = {"status": desc, "reason": reason}
        else:
            result[name] = {"status": "...", "reason": ""}
    return result

def get_todo():
    """Parse GTD files into structured sections for the dashboard."""
    todo_dir = CHROMECAST_DIR.parent / "todo"
    cached = cache_get("todo", 300)
    if cached is not None:
        return cached

    def read_file(name):
        p = todo_dir / name
        if not p.exists():
            return []
        lines = []
        for line in p.read_text().splitlines():
            line = line.strip()
            if line.startswith("- [ ] **"):
                # Extract title and rest
                title = line.split("**")[1] if "**" in line else line
                rest = line.split("**", 2)[-1].lstrip(" —-").strip() if line.count("**") >= 2 else ""
                lines.append({"title": title, "detail": rest, "done": False})
            elif line.startswith("### "):
                heading = line[4:].strip()
                lines.append({"heading": heading})
        return lines

    def read_projects():
        p = todo_dir / "projects.md"
        if not p.exists():
            return []
        projects = []
        current = None
        for line in p.read_text().splitlines():
            line = line.strip()
            if line.startswith("### "):
                if current:
                    projects.append(current)
                name = line[4:].strip()
                done = "✅" in name
                current = {"name": name.replace(" ✅", ""), "done": done, "status": "", "next": ""}
            elif current and line.startswith("- **Status:**"):
                current["status"] = line.split(":**", 1)[-1].strip()
            elif current and line.startswith("- **Next action:**"):
                current["next"] = line.split(":**", 1)[-1].strip()
        if current:
            projects.append(current)
        return projects

    projects = read_projects()
    next_actions = read_file("next-actions.md")
    waiting = read_file("waiting-for.md")
    someday = read_file("someday-maybe.md")

    # Categorise projects
    active = [p for p in projects if not p["done"] and "Active" in p.get("status", "")]
    waiting_proj = [p for p in projects if not p["done"] and ("Wait" in p.get("status", "") or "On hold" in p.get("status", "") or "On Hold" in p.get("status", "") or "Parked" in p.get("status", "") or "Backlog" in p.get("status", "") or "Block" in p.get("status", ""))]

    result = {
        "active": [{"name": p["name"], "next": p["next"], "status": p["status"]} for p in active],
        "waiting": [{"name": p["name"], "status": p["status"]} for p in waiting_proj],
        "next_actions": [item for item in next_actions if "title" in item],
        "waiting_on": [item for item in waiting if "title" in item and not item.get("done")],
        "someday": [item for item in someday if "title" in item and not item.get("done")],
    }
    cache_set("todo", result)
    return result

def get_petri():
    conf_path = CHROMECAST_DIR.parent / "tidbyt" / "petri" / "today.conf"
    if not conf_path.exists():
        return None
    result = {}
    try:
        text = conf_path.read_text()
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            val = val.strip().strip('"').strip("'")
            # Strip inner quotes from COLORS value
            if key.strip() == "COLORS":
                val = val.replace('"', '').replace("'", "")
            result[key.strip()] = val
    except Exception:
        return None
    return result

def get_weather():
    data = fetch_url("https://wttr.in/London?format=j1")
    if not data:
        return None
    cur = data.get("current_condition", [{}])[0]
    return {
        "temp_c": cur.get("temp_C"),
        "feels_like_c": cur.get("FeelsLikeC"),
        "desc": cur.get("weatherDesc", [{}])[0].get("value", ""),
        "wind_mph": cur.get("windspeedMiles"),
        "wind_dir": cur.get("winddir16Point"),
        "humidity": cur.get("humidity"),
        "precip_mm": cur.get("precipMM"),
    }


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(CHROMECAST_DIR), **kwargs)

    def do_GET(self):
        if self.path == "/api/system":
            self._json_response(get_system())
        elif self.path == "/api/transport":
            self._json_response(get_transport())
        elif self.path == "/api/weather":
            self._json_response(get_weather())
        elif self.path == "/api/headlines":
            self._json_response(get_headlines())
        elif self.path == "/api/substacks":
            self._json_response(get_substacks())
        elif self.path == "/api/nowplaying":
            self._json_response(get_nowplaying())
        elif self.path == "/api/uptime":
            self._json_response(get_uptime())
        elif self.path == "/api/petri":
            self._json_response(get_petri())
        elif self.path == "/api/todo":
            self._json_response(get_todo())
        else:
            super().do_GET()

    def _json_response(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    server = HTTPServer(("0.0.0.0", 7777), DashboardHandler)
    print("Dashboard API serving on http://0.0.0.0:7777/")
    server.serve_forever()
