#!/usr/bin/env python3
"""
HumanType anonymous usage stats: collector + dashboard. Runs on the NMX PC.

Two listeners, on purpose:

* 127.0.0.1:8792  POST /ht/api/stats   Caddy publishes this one path on nmx.net, so copies of
  HumanType anywhere can send their numbers. Nothing can be read back from it.
* 127.0.0.1:8794  GET  /  /api/summary  The dashboard. Caddy publishes it on :8793 to the home
  network and Tailscale only (firewall rule "HumanType Stats Dashboard" + Caddy's remote_ip check);
  it is never behind the tunnel.

What a copy sends, once its user has accepted the Terms (and not switched sharing off): the
Mac's account name, a random install ID made for this, app/macOS versions, Mac model, chip,
RAM, cores and keyboard layout, plus usage events - launches and session length, tour steps,
permission outcomes, update choices, errors, settings, feedback, and per-run numbers
(characters, letters, time, speed, how it started and stopped, pauses, waiting, lock time,
typos, timing accuracy, CPU, battery). Never any typed text, clipboard, or target app/site.

Stdlib only. Data: events.jsonl next to this file.
"""

import json
import os
import re
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
EVENTS = os.path.join(HERE, "events.jsonl")
DASHBOARD = os.path.join(HERE, "dashboard.html")
INGEST_ADDR = ("127.0.0.1", int(os.environ.get("HT_INGEST_PORT", 8792)))
# The dashboard listens on this machine only; Caddy serves it on :8793 to the home network and
# Tailscale (Windows blocks python.exe inbound here, and Caddy re-checks the visitor's address).
DASH_ADDR = (os.environ.get("HT_DASH_HOST", "127.0.0.1"), int(os.environ.get("HT_DASH_PORT", 8794)))
LOCK = threading.Lock()

KINDS = {"open", "launch", "session", "run", "feature", "tour_step", "perm", "update",
         "error", "settings", "feedback"}
MODES = {"normal", "clipboard", "practice"}
STARTS = {"button", "shortcut", "clipboard", "practice"}
FEATURES = {"self_destruct", "calibrate", "tour_done", "tour_skipped", "lock", "key_by_key",
            "type_clipboard", "snippet_saved", "stats_on", "stats_off", "first_run",
            "calibrate_opened", "settings_opened"}
# number fields per event: name -> (min, max)
NUMBERS = {"chars": (0, 10**7), "letters": (0, 10**7), "seconds": (0, 10**7), "wpm_set": (0, 1000),
           "wpm_real": (0, 3000), "typos": (0, 10**6), "keypresses": (0, 10**7),
           "lag_avg": (0, 5000), "lag_p95": (0, 5000), "on_time": (0, 100), "hour": (0, 23),
           "wday": (0, 6), "countdown": (0, 600), "pauses": (0, 10**5), "speed_changes": (0, 10**5),
           "held": (0, 10**6), "lock_s": (0, 10**6), "progress": (0, 100), "cpu": (0, 1600),
           "unmapped": (0, 10**6), "kbk_rate": (0, 5000), "thermal": (0, 3), "minutes": (0, 10**7),
           "snippets": (0, 10**5)}
FLAGS = {"finished", "key_by_key", "locked", "battery", "lowpower", "calibrated", "flatten", "auto_paste", "hook"}
# short text fields: name -> max length (cleaned to a safe character set)
LABELS = {"step": 20, "outcome": 30, "where": 20, "type": 40, "to": 12, "custom": 80}
CHOICES = {"action": {"shown", "now", "later", "auto"}, "rating": {"great", "okay", "bad"}}


def clean(value, limit, pattern=r"[^A-Za-z0-9 .,()_-]"):
    return re.sub(pattern, "", str(value or ""))[:limit]


def clean_name(value):
    # Letters from any language, spaces and a few name characters; nothing else.
    return re.sub(r"[^\w .'-]", "", str(value or ""), flags=re.UNICODE).strip()[:40]


def ingest(payload):
    install = str(payload.get("install") or "")
    events = payload.get("events")
    if not re.fullmatch(r"[0-9A-Fa-f-]{36}", install) or not isinstance(events, list) or not 0 < len(events) <= 300:
        return 400, {"error": "bad request"}
    device = {
        "install": install[:8],                       # enough to count Macs, not to follow anyone
        "app": clean(payload.get("app"), 12), "macos": clean(payload.get("macos"), 10),
        "model": re.sub(r"[^A-Za-z0-9,]", "", str(payload.get("model") or ""))[:16],
        "chip": clean(payload.get("chip"), 40), "layout": clean(payload.get("layout"), 24),
        "person": clean_name(payload.get("name")),
        "install_day": clean(payload.get("install_day"), 10, r"[^0-9-]"),
    }
    for name, hi in (("ram_gb", 1024), ("cores", 256)):
        v = payload.get(name)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            device[name] = int(min(max(v, 0), hi))
    received = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines = []
    for e in events:
        if not isinstance(e, dict) or e.get("kind") not in KINDS:
            continue
        row = dict(device, kind=e["kind"], received=received,
                   day=clean(e.get("day"), 10, r"[^0-9-]") or received[:10])
        if e["kind"] in ("run", "settings"):
            row["realism"] = clean(e.get("realism"), 12)
        if e["kind"] == "run":
            row["mode"] = e.get("mode") if e.get("mode") in MODES else "normal"
            if e.get("start") in STARTS:
                row["start"] = e["start"]
        if e["kind"] == "feature":
            if e.get("name") not in FEATURES:
                continue
            row["name"] = e["name"]
        if e["kind"] == "feedback":
            row["text"] = re.sub(r"[\x00-\x08\x0b-\x1f]", "", str(e.get("text") or ""))[:1000]
        for name, (lo, hi) in NUMBERS.items():
            v = e.get(name)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                row[name] = round(min(max(float(v), lo), hi), 2)
        for name in FLAGS:
            if isinstance(e.get(name), bool):
                row[name] = e[name]
        for name, limit in LABELS.items():
            if isinstance(e.get(name), str):
                row[name] = clean(e[name], limit)
        for name, allowed in CHOICES.items():
            if e.get(name) in allowed:
                row[name] = e[name]
        lines.append(json.dumps(row))
    with LOCK:
        with open(EVENTS, "a", encoding="utf-8") as fh:
            fh.write("".join(line + "\n" for line in lines))
    return 200, {"ok": True, "stored": len(lines)}


_cache = {"at": 0, "data": None}


def load_events():
    out = []
    with LOCK:
        if os.path.exists(EVENTS):
            with open(EVENTS, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
    return out


def avg(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return round(sum(values) / len(values), 1) if values else None


def median(values):
    values = sorted(v for v in values if isinstance(v, (int, float)))
    return values[len(values) // 2] if values else None


def by_mac(events):
    per = defaultdict(list)
    for e in events:
        per[e["install"]].append(e)
    return per


def mac_row(install, evts, today):
    """Everything about one Mac, for the table and its detail view."""
    last = evts[-1]
    named = [e.get("person") for e in evts if e.get("person")]
    runs = [e for e in evts if e["kind"] == "run" and e.get("mode") != "practice"]
    sessions = [e.get("seconds") for e in evts if e["kind"] == "session"]
    settings = [e for e in evts if e["kind"] == "settings"]
    perms = [e.get("outcome") for e in evts if e["kind"] == "perm"]
    install_day = next((e.get("install_day") for e in reversed(evts) if e.get("install_day")), None)
    try:
        age = (today - datetime.fromisoformat(install_day).date()).days if install_day else None
    except ValueError:
        age = None
    stopped = [e for e in runs if not e.get("finished")]
    return {
        "install": install, "person": named[-1] if named else "",
        "model": last.get("model"), "chip": last.get("chip"), "ram_gb": last.get("ram_gb"),
        "cores": last.get("cores"), "app": last.get("app"), "macos": last.get("macos"),
        "layout": last.get("layout"), "install_day": install_day, "days_installed": age,
        "first_seen": evts[0].get("received"), "last_seen": last.get("received"),
        "active_today": any(e.get("day") == today.isoformat() for e in evts),
        "days_active": len({e.get("day") for e in evts}),
        "launches": sum(1 for e in evts if e["kind"] == "launch"),
        "sessions": len(sessions), "session_min": round((avg(sessions) or 0) / 60, 1) if sessions else None,
        "runs": len(runs), "letters": int(sum(e.get("letters", 0) for e in runs)),
        "chars": int(sum(e.get("chars", 0) for e in runs)),
        "minutes": round(sum(e.get("seconds", 0) for e in runs) / 60, 1),
        "wpm_real": avg(e.get("wpm_real") for e in runs), "on_time": avg(e.get("on_time") for e in runs),
        "lag_avg": avg(e.get("lag_avg") for e in runs), "cpu": avg(e.get("cpu") for e in runs),
        "key_by_key": sum(1 for e in runs if e.get("key_by_key")),
        "stopped_at": avg(e.get("progress") for e in stopped),
        "pauses": avg(e.get("pauses") for e in runs), "held": avg(e.get("held") for e in runs),
        "battery_pct": round(100 * sum(1 for e in runs if e.get("battery")) / len(runs)) if runs else None,
        "unmapped": int(sum(e.get("unmapped", 0) for e in runs)),
        "errors": sum(1 for e in evts if e["kind"] == "error"),
        "feedback": sum(1 for e in evts if e["kind"] == "feedback"),
        "perm": perms[-1] if perms else None, "perm_path": perms,
        "settings": {k: v for k, v in (settings[-1] if settings else {}).items()
                     if k in ("wpm_set", "countdown", "realism", "key_by_key", "flatten",
                              "auto_paste", "calibrated", "snippets", "custom", "hook")},
        "tour_steps": [t for t in TOUR if any(e["kind"] == "tour_step" and e.get("step") == t for e in evts)],
        "features": dict(Counter(e["name"] for e in evts if e["kind"] == "feature")),
    }


TOUR = ["welcome", "permission", "paste", "start", "pause", "lock", "stop", "type_paste",
        "destruct", "done"]


def summary():
    if time.time() - _cache["at"] < 5 and _cache["data"]:
        return _cache["data"]
    events = load_events()
    today = datetime.now().date()
    days = [(today - timedelta(days=i)).isoformat() for i in range(29, -1, -1)]
    week = set(days[-7:])
    runs = [e for e in events if e["kind"] == "run"]
    real = [e for e in runs if e.get("mode") != "practice"]
    per = by_mac(events)
    macs = sorted((mac_row(i, ev, today) for i, ev in per.items()),
                  key=lambda m: m["last_seen"] or "", reverse=True)

    daily = []
    for d in days:
        dr = [e for e in real if e.get("day") == d]
        daily.append({"day": d, "letters": int(sum(e.get("letters", 0) for e in dr)), "runs": len(dr),
                      "macs": len({e["install"] for e in events if e.get("day") == d})})

    # When people type: runs by weekday (0 = Monday) and hour.
    heat = [[0] * 24 for _ in range(7)]
    for e in real:
        if isinstance(e.get("wday"), (int, float)) and isinstance(e.get("hour"), (int, float)):
            heat[int(e["wday"])][int(e["hour"])] += 1

    # Tour funnel: how many Macs reached each step.
    reached = defaultdict(set)
    for e in events:
        if e["kind"] == "tour_step":
            reached[e.get("step")].add(e["install"])
    funnel = [{"step": s, "macs": len(reached.get(s, ()))} for s in TOUR]

    # Retention: of the Macs installed in each week, how many came back in later weeks.
    cohorts = defaultdict(lambda: {"macs": set(), "weeks": defaultdict(set)})
    for install, evts in per.items():
        start = next((e.get("install_day") for e in evts if e.get("install_day")), None) or evts[0].get("day")
        try:
            s0 = datetime.fromisoformat(start).date()
        except (TypeError, ValueError):
            continue
        key = (s0 - timedelta(days=s0.weekday())).isoformat()
        cohorts[key]["macs"].add(install)
        for e in evts:
            try:
                w = (datetime.fromisoformat(e.get("day")).date() - s0).days // 7
            except (TypeError, ValueError):
                continue
            if 0 <= w <= 7:
                cohorts[key]["weeks"][w].add(install)
    retention = [{"week_of": k, "macs": len(v["macs"]),
                  "weeks": [round(100 * len(v["weeks"].get(w, ())) / len(v["macs"])) for w in range(8)]}
                 for k, v in sorted(cohorts.items(), reverse=True)[:8]]

    features = Counter(e["name"] for e in events if e["kind"] == "feature")
    features["key_by_key"] = features.get("key_by_key", 0) + sum(1 for e in real if e.get("key_by_key"))
    sessions = [e.get("seconds") for e in events if e["kind"] == "session"]
    first_runs = [e.get("minutes") for e in events if e["kind"] == "feature" and e.get("name") == "first_run"]
    stopped = [e for e in real if not e.get("finished")]
    names = {m["install"]: (m["person"] or m["install"]) for m in macs}
    data = {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "totals": {
            "macs": len(per), "named": sum(1 for m in macs if m["person"]),
            "active_today": sum(1 for m in macs if m["active_today"]),
            "active_7d": len({e["install"] for e in events if e.get("day") in week}),
            "runs": len(real), "letters": int(sum(e.get("letters", 0) for e in real)),
            "chars": int(sum(e.get("chars", 0) for e in real)),
            "typing_hours": round(sum(e.get("seconds", 0) for e in real) / 3600, 2),
            "typos": int(sum(e.get("typos", 0) for e in real)),
            "wpm_real": avg(e.get("wpm_real") for e in real), "wpm_set": avg(e.get("wpm_set") for e in real),
            "on_time": avg(e.get("on_time") for e in real), "lag_avg": avg(e.get("lag_avg") for e in real),
            "finished_pct": round(100 * sum(1 for e in real if e.get("finished")) / len(real)) if real else None,
            "practice_runs": len(runs) - len(real),
            "session_min": round(median(sessions) / 60, 1) if sessions else None,
            "launches": sum(1 for e in events if e["kind"] == "launch"),
            "first_run_min": median(first_runs),
            "stopped_at": avg(e.get("progress") for e in stopped),
            "pauses": avg(e.get("pauses") for e in real), "held": avg(e.get("held") for e in real),
            "cpu": avg(e.get("cpu") for e in real),
            "battery_pct": round(100 * sum(1 for e in real if e.get("battery")) / len(real)) if real else None,
            "lowpower_pct": round(100 * sum(1 for e in real if e.get("lowpower")) / len(real)) if real else None,
            "unmapped": int(sum(e.get("unmapped", 0) for e in real)),
            "errors": sum(1 for e in events if e["kind"] == "error"),
        },
        "daily": daily, "heat": heat, "funnel": funnel, "retention": retention,
        "starts": dict(Counter(e.get("start") or "?" for e in real)),
        "modes": dict(Counter(e.get("mode", "normal") for e in real)),
        "realism": dict(Counter(e.get("realism") or "?" for e in real)),
        "features": dict(features),
        "perm": dict(Counter(e.get("outcome") or "?" for e in events if e["kind"] == "perm")),
        "updates": dict(Counter(e.get("action") or "?" for e in events if e["kind"] == "update")),
        "errors": dict(Counter(f"{e.get('where')}: {e.get('type')}" for e in events if e["kind"] == "error")),
        "layouts": dict(Counter(m["layout"] or "?" for m in macs)),
        "no_shortcuts": [m["person"] or m["install"] for m in macs if m["settings"].get("hook") is False],
        "unmapped_by_layout": dict(Counter({m["layout"] or "?": m["unmapped"] for m in macs if m["unmapped"]})),
        "versions": dict(Counter(m["app"] or "?" for m in macs)),
        "macos": dict(Counter((m["macos"] or "?").split(".")[0] for m in macs)),
        "chips": dict(Counter(m["chip"] or "?" for m in macs)),
        "feedback": [{"who": names.get(e["install"], e["install"]), "install": e["install"],
                      "rating": e.get("rating"), "text": e.get("text", ""), "day": e.get("day")}
                     for e in reversed([e for e in events if e["kind"] == "feedback"])][:40],
        "macs": macs,
    }
    _cache.update(at=time.time(), data=data)
    return data


def mac_detail(install):
    """One Mac's whole story: its row, recent runs, sessions, errors, feedback and
    when it types."""
    events = [e for e in load_events() if e.get("install") == install]
    if not events:
        return None
    today = datetime.now().date()
    row = mac_row(install, events, today)
    heat = [[0] * 24 for _ in range(7)]
    for e in events:
        if e["kind"] == "run" and isinstance(e.get("wday"), (int, float)) and isinstance(e.get("hour"), (int, float)):
            heat[int(e["wday"])][int(e["hour"])] += 1
    keep = ("day", "hour", "mode", "start", "chars", "letters", "seconds", "wpm_set", "wpm_real",
            "typos", "on_time", "lag_avg", "progress", "finished", "pauses", "held", "lock_s",
            "key_by_key", "kbk_rate", "cpu", "battery", "lowpower", "thermal", "unmapped", "realism")
    runs = [{k: e.get(k) for k in keep if k in e} for e in events if e["kind"] == "run"][-60:][::-1]
    timeline = []
    for e in events[-300:][::-1]:
        if e["kind"] in ("run", "settings"):
            continue
        what = {"launch": "Opened HumanType", "open": "First open of the day",
                "session": f"Used for {round((e.get('seconds') or 0) / 60, 1)} min",
                "tour_step": f"Tour: {e.get('step')}", "perm": f"Permission: {e.get('outcome')}",
                "update": f"Update {e.get('to', '')}: {e.get('action')}",
                "error": f"Error in {e.get('where')}: {e.get('type')}",
                "feature": f"Used {e.get('name')}" + (f" ({e.get('minutes')} min after install)" if e.get("minutes") else ""),
                "feedback": f"Feedback ({e.get('rating')}): {e.get('text', '')}"}.get(e["kind"], e["kind"])
        timeline.append({"day": e.get("day"), "hour": e.get("hour"), "kind": e["kind"], "what": what})
    return {"mac": row, "runs": runs, "timeline": timeline[:150], "heat": heat}


class IngestHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        if self.path.split("?")[0] != "/ht/api/stats":
            return self._send(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= 262144:
            return self._send(413, {"error": "too large"})
        try:
            payload = json.loads(self.rfile.read(length))
        except Exception:
            return self._send(400, {"error": "bad json"})
        self._send(*ingest(payload if isinstance(payload, dict) else {}))

    def do_GET(self):
        self._send(404, {"error": "not found"})


class DashHandler(IngestHandler):
    def do_POST(self):
        self._send(405, {"error": "read only"})

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/summary":
            return self._send(200, summary())
        if path.startswith("/api/mac/"):
            detail = mac_detail(path.rsplit("/", 1)[-1][:8])
            return self._send(200, detail) if detail else self._send(404, {"error": "unknown Mac"})
        if path in ("/", "/index.html"):
            with open(DASHBOARD, "rb") as fh:
                raw = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            return self.wfile.write(raw)
        self._send(404, {"error": "not found"})


def main():
    ingest_srv = ThreadingHTTPServer(INGEST_ADDR, IngestHandler)
    dash_srv = ThreadingHTTPServer(DASH_ADDR, DashHandler)
    threading.Thread(target=ingest_srv.serve_forever, daemon=True).start()
    print(f"collector on {INGEST_ADDR}, dashboard on {DASH_ADDR}", flush=True)
    dash_srv.serve_forever()


if __name__ == "__main__":
    main()
