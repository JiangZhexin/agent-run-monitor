"""Local, read-only dashboard for agent run snapshots."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path, PurePosixPath
import re
from stat import S_ISREG
import threading
from urllib.parse import parse_qs, urlsplit
import webbrowser


WEB = Path(__file__).resolve().with_name("web")
JSON_LIMIT = 512 * 1024
REPORT_LIMIT = 1024 * 1024
STATUSES = {"pending", "running", "completed", "incomplete", "no_final_text",
            "truncated", "failed", "cancelled", "unknown"}
TERMINAL = STATUSES - {"pending", "running", "unknown"}
USAGE_FIELDS = ("reported_input_tokens", "cache_read_tokens", "output_tokens")
VERDICTS = {"not_reviewed", "in_progress", "passed", "failed", "inconclusive"}
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])", re.I)
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


def json_object(data):
    value = json.loads(data.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def read_limited(path, limit):
    if not S_ISREG(path.stat().st_mode):
        raise ValueError("expected a regular file")
    with path.open("rb") as stream:
        return stream.read(limit + 1)


def relative_path(value):
    """Require a portable, literal path from the configured data root."""
    if not isinstance(value, str) or not value:
        raise ValueError("expected a relative path")
    for part in value.split("/"):
        if (not part or part in {".", ".."} or part.endswith((".", " "))
                or WINDOWS_DEVICE.fullmatch(part.split(".")[0].rstrip())
                or any(c in part for c in '\\:"<>|?*') or any(ord(c) < 32 for c in part)):
            raise ValueError(f"invalid relative path: {value}")
    return PurePosixPath(value)


def resolve_file(root, relative):
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise ValueError("file resolves outside data_root")
    return target


def string(value, limit=500):
    if not isinstance(value, str):
        return None
    # JSON can contain lone surrogate escapes, which are invalid UTF-8.
    return value[:limit].encode("utf-8", "replace").decode("utf-8").strip() or None


def count(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def member(value, allowed, default):
    return value if isinstance(value, str) and value in allowed else default


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else None
    except (OverflowError, ValueError):
        return None


def iso(value):
    return value.isoformat().replace("+00:00", "Z") if value else None


def config_integer(config, key, default, minimum, maximum):
    value = config.get(key, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{key} must be an integer in [{minimum}, {maximum}]")
    return value


def load_config(path):
    path = path.resolve()
    raw = read_limited(path, JSON_LIMIT)
    if len(raw) > JSON_LIMIT:
        raise ValueError("config is too large")
    config = json_object(raw)
    if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
        raise ValueError("config schema_version must be 1")
    root_value = config.get("data_root")
    if not isinstance(root_value, str) or not root_value.strip():
        raise ValueError("data_root must be a directory path")
    root = (path.parent / root_value).resolve()
    if not root.is_dir():
        raise ValueError("data_root must be an existing directory")
    agents = config.get("agents")
    if not isinstance(agents, list):
        raise ValueError("agents must be a list")
    by_id = {}
    used_paths = set()
    run_state = relative_path(config.get("run_state", "run.json"))
    used_paths.add(resolve_file(root, run_state))
    for agent in agents:
        agent_id = agent.get("id") if isinstance(agent, dict) else None
        if not isinstance(agent_id, str) or not SAFE_ID.fullmatch(agent_id) or agent_id in by_id:
            raise ValueError("agent IDs must be unique and match [A-Za-z0-9][A-Za-z0-9_-]{0,63}")
        state = relative_path(agent.get("state", f"agents/{agent_id}.json"))
        report = relative_path(agent["report"]) if agent.get("report") is not None else None
        for file in (state, report):
            if file is not None:
                resolved = resolve_file(root, file)
                if resolved in used_paths:
                    raise ValueError("state and report paths must be unique")
                used_paths.add(resolved)
        by_id[agent_id] = {
            "id": agent_id,
            "name": string(agent.get("name")) or agent_id,
            "model": string(agent.get("model")),
            "role": string(agent.get("role")),
            "effort": string(agent.get("effort")),
            "state": state,
            "report": report,
        }
    budget = config.get("output_budget_tokens")
    if budget is not None and (count(budget) is None or budget == 0):
        raise ValueError("output_budget_tokens must be a positive integer or null")
    return {
        "root": root, "title": string(config.get("title")) or "Agent Run Monitor",
        "run_state": run_state, "agents": by_id, "output_budget_tokens": budget,
        "poll_interval_ms": config_integer(config, "poll_interval_ms", 3000, 500, 60000),
        "stale_after_seconds": config_integer(config, "stale_after_seconds", 120, 0, 86400),
    }


class Monitor:
    def __init__(self, config):
        self.config = config
        self.root = config["root"]
        self.cache = {}
        self.lock = threading.Lock()

    def read_state(self, name):
        cached_data, cached_state = self.cache.get(name, (None, {}))
        try:
            raw = read_limited(resolve_file(self.root, name), JSON_LIMIT)
            if raw == cached_data:
                return cached_state, None
            if len(raw) > JSON_LIMIT:
                raise ValueError("state too large")
            state = json_object(raw)
            if type(state.get("schema_version")) is not int or state["schema_version"] != 1:
                raise ValueError("state schema_version must be 1")
        except (FileNotFoundError, NotADirectoryError):
            self.cache.pop(name, None)
            return {}, "missing"
        except (ValueError, RuntimeError, OSError, RecursionError):
            return cached_state, "cached" if cached_data is not None else "unreadable"
        self.cache[name] = (raw, state)
        return state, None

    def report_path(self, agent_id):
        agent = self.config["agents"].get(agent_id)
        file = agent["report"] if agent else None
        if file is None:
            return None
        try:
            path = resolve_file(self.root, file)
            info = path.stat()
            return path if S_ISREG(info.st_mode) and info.st_size > 0 else None
        except (ValueError, RuntimeError, OSError):
            return None

    def report(self, agent_id):
        path = self.report_path(agent_id)
        if path is None:
            return None
        try:
            raw = read_limited(path, REPORT_LIMIT)
        except (ValueError, RuntimeError, OSError):
            return None
        if not raw:
            return None
        return {
            "text": raw[:REPORT_LIMIT].decode("utf-8-sig", errors="replace"),
            "preview_truncated": len(raw) > REPORT_LIMIT,
        }

    def agent_snapshot(self, agent, run_heartbeat, now):
        raw, issue = self.read_state(agent["state"])
        default_status = "pending" if issue == "missing" else "unknown"
        status = member(raw.get("status"), STATUSES, default_status)
        started = timestamp(raw.get("started_at"))
        ended = timestamp(raw.get("finished_at"))
        elapsed = count(raw.get("elapsed_seconds"))
        if started:
            if status == "running":
                elapsed = max(0, int((now - started).total_seconds()))
            elif status in TERMINAL and ended and ended >= started and elapsed is None:
                elapsed = int((ended - started).total_seconds())
        own_heartbeat = timestamp(raw.get("heartbeat_at"))
        heartbeat = own_heartbeat or run_heartbeat
        freshness = None
        threshold = self.config["stale_after_seconds"]
        if status == "running" and threshold:
            if heartbeat is None or heartbeat > now:
                freshness = "unknown"
            else:
                freshness = "stale" if (now - heartbeat).total_seconds() >= threshold else "fresh"
        usage = raw.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        fields = {key: count(usage.get(key)) for key in USAGE_FIELDS}
        fields["input_basis"] = member(usage.get("input_basis"),
                                       {"includes_cache", "excludes_cache"}, "unknown")
        fields["state"] = member(usage.get("state"), {"partial", "final"}, "unknown")
        return {
            "id": agent["id"],
            **{key: string(raw.get(key)) or agent[key] for key in ("name", "model", "role", "effort")},
            "status": status, "source_issue": issue,
            "raw_status": string(raw.get("status")) if status == "unknown" else None,
            "stage": string(raw.get("stage")), "summary": string(raw.get("summary"), 2000),
            "updated_at": iso(timestamp(raw.get("updated_at"))),
            "started_at": iso(started), "finished_at": iso(ended), "elapsed_seconds": elapsed,
            "heartbeat_at": iso(heartbeat), "heartbeat_source": (
                "agent" if own_heartbeat else "run" if run_heartbeat else None),
            "freshness": freshness, "usage": fields,
            "report_available": self.report_path(agent["id"]) is not None,
        }

    def snapshot(self, now=None):
        now = now or datetime.now(timezone.utc)
        with self.lock:
            run, issue = self.read_state(self.config["run_state"])
            heartbeat = timestamp(run.get("heartbeat_at"))
            agents = [self.agent_snapshot(agent, heartbeat, now)
                      for agent in self.config["agents"].values()]
        output_values = [agent["usage"]["output_tokens"] for agent in agents
                         if agent["usage"]["output_tokens"] is not None]
        verdict = run.get("verification")
        if not isinstance(verdict, dict):
            verdict = {}
        events = run.get("events")
        recent = []
        if isinstance(events, list):
            for event in events[:20]:
                if isinstance(event, dict) and (detail := string(event.get("text"), 1000)):
                    recent.append({"text": detail, "at": iso(timestamp(event.get("at")))})
        return {
            "schema_version": 1, "now": iso(now), "title": self.config["title"],
            "poll_interval_ms": self.config["poll_interval_ms"],
            "run": {
                "phase": string(run.get("phase")), "summary": string(run.get("summary"), 2000),
                "heartbeat_at": iso(heartbeat), "updated_at": iso(timestamp(run.get("updated_at"))),
                "source_issue": issue, "events": recent,
                "verification": {"status": member(verdict.get("status"), VERDICTS, "not_reviewed"),
                                 "summary": string(verdict.get("summary"), 2000)},
            },
            "agents": agents,
            "counts": {
                "total": len(agents),
                "running": sum(agent["status"] == "running" for agent in agents),
                "terminal": sum(agent["status"] in TERMINAL for agent in agents),
                "reports": sum(agent["report_available"] for agent in agents),
                "issues": sum(agent["status"] in TERMINAL - {"completed"} for agent in agents),
            },
            "usage": {
                "output_tokens_known_subtotal": sum(output_values) if output_values else None,
                "output_agents_with_values": len(output_values),
                "output_agents_final": sum(agent["usage"]["state"] == "final"
                                           and agent["usage"]["output_tokens"] is not None
                                           for agent in agents),
                "output_budget_tokens": self.config["output_budget_tokens"],
            },
        }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_body(self, status, body, media_type):
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self';"
                         " base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def send_json(self, status, value):
        self.send_body(status, json.dumps(value, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

    def local_request(self):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get_all("Host", [])
        origin = self.headers.get_all("Origin", [])
        fetch_site = self.headers.get("Sec-Fetch-Site")
        return (len(host) == 1 and host[0] in hosts
                and (not origin or origin == [f"http://{host[0]}"])
                and fetch_site in (None, "same-origin", "none"))

    def do_GET(self):
        if not self.local_request():
            self.send_json(403, {"error": "forbidden host or origin"})
            return
        if not self.path.startswith("/") or self.path.startswith("//"):
            self.send_json(404, {"error": "not found"})
            return
        try:
            url = urlsplit(self.path)
        except ValueError:
            self.send_json(404, {"error": "not found"})
            return
        if url.path in STATIC and not url.query and not url.fragment:
            file, typ = STATIC[url.path]
            self.send_body(200, (WEB / file).read_bytes(), typ)
        elif url.path == "/api/status" and not url.query and not url.fragment:
            self.send_json(200, self.server.monitor.snapshot())
        elif url.path == "/api/report" and not url.fragment:
            try:
                query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True,
                                 max_num_fields=1)
            except ValueError:
                query = {}
            agent_id = query["id"][0] if set(query) == {"id"} else ""
            if not SAFE_ID.fullmatch(agent_id):
                self.send_json(400, {"error": "expected exactly one valid agent ID"})
                return
            report = self.server.monitor.report(agent_id)
            self.send_json(200 if report else 404, report or {"error": "report unavailable"})
        else:
            self.send_json(404, {"error": "not found"})

    def method_not_allowed(self):
        self.send_json(405, {"error": "method not allowed"})

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = method_not_allowed


def create_server(monitor, port):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.monitor = monitor
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8767, help="loopback TCP port (default 8767)")
    operating_mode = parser.add_mutually_exclusive_group()
    operating_mode.add_argument("--check", action="store_true", help="print one local snapshot")
    operating_mode.add_argument("--open", action="store_true", help="also open the dashboard")
    options = parser.parse_args()
    if not 1 <= options.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        monitor = Monitor(load_config(options.config))
        if options.check:
            print(json.dumps(monitor.snapshot(), ensure_ascii=True, indent=2))
            return
        with create_server(monitor, options.port) as server:
            url = f"http://127.0.0.1:{server.server_port}/"
            print(f"Agent Run Monitor: {url}", flush=True)
            if options.open:
                webbrowser.open(url)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, RuntimeError, RecursionError) as error:
        parser.exit(1, f"monitor: {error}\n")


if __name__ == "__main__":
    main()
