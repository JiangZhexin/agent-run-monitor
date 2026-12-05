from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from demo import atomic_json, atomic_text
from monitor import Monitor, REPORT_LIMIT, create_server, iso, load_config


class MonitorTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.now = datetime(2026, 1, 1, 9, tzinfo=timezone.utc)

    def make_monitor(self, total=1, **options):
        agents = [{"id": f"s-{i}", "model": f"fictional-{i}", "name": f"Agent {i}",
                   "role": "worker", "report": f"reports/s-{i}.md"} for i in range(total)]
        config = {"schema_version": 1, "data_root": "data", "agents": agents, **options}
        path = self.root / "config.json"
        atomic_json(path, config)
        return Monitor(load_config(path))

    def state(self, index, **fields):
        path = self.data / "agents" / f"s-{index}.json"
        atomic_json(path, {"schema_version": 1, **fields})
        return path

    def run_state(self, **fields):
        atomic_json(self.data / "run.json", {"schema_version": 1, **fields})

    def test_dynamic_counts(self):
        for count in (0, 1, 3, 8):
            with self.subTest(count=count):
                snapshot = self.make_monitor(count).snapshot(self.now)
                self.assertEqual(snapshot["counts"]["total"], count)
                self.assertEqual(snapshot["counts"]["running"], 0)
                self.assertEqual([a["status"] for a in snapshot["agents"]], ["pending"] * count)
                self.assertIsNone(snapshot["usage"]["output_tokens_known_subtotal"])

    def test_invalid_config_rejected(self):
        for agents in (
            [{"id": "../outside"}],
            [{"id": "same"}, {"id": "same"}],
            [{"id": "a", "state": "run.json"}],
            [{"id": "a", "report": "../outside"}],
            [{"id": "a", "report": "C:/outside"}],
            [{"id": "a", "report": "/etc/passwd"}],
            [{"id": "a", "report": r"reports\outside"}],
            [{"id": "a", "report": "reports/COM¹.txt"}],
        ):
            with self.subTest(agents=agents), self.assertRaises(ValueError):
                self.make_monitor(agents=agents)
        with self.assertRaises(ValueError):
            self.make_monitor(output_budget_tokens=True)

    def test_metadata_and_unknown_status(self):
        monitor = self.make_monitor()
        self.state(0, status="provider-varying-status", name="Different agent", role="reviewer",
                   effort="standard", stage="Comparing", summary="文字", model="another-model")
        result = monitor.snapshot(self.now)["agents"][0]
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["raw_status"], "provider-varying-status")
        self.assertEqual(
            [result[k] for k in ("id", "name", "role", "model", "effort", "stage", "summary")],
            ["s-0", "Different agent", "reviewer", "another-model", "standard", "Comparing", "文字"],
        )
        self.state(0, status=["unhashable"], usage=[])
        self.assertEqual(monitor.snapshot(self.now)["agents"][0]["status"], "unknown")
        self.state(0, status="running", schema_version=True)
        self.assertEqual(monitor.snapshot(self.now)["agents"][0]["source_issue"], "cached")

    def test_terminal_counts_reports_and_verification_are_independent(self):
        monitor = self.make_monitor(8)
        for i, label in enumerate(("completed", "incomplete", "no_final_text", "truncated",
                                   "failed", "cancelled", "running", "unknown")):
            self.state(i, status=label)
        atomic_text(self.data / "reports/s-1.md", "Partial report")
        atomic_text(self.data / "reports/s-4.md", "")
        self.run_state(phase="Review queue", verification={"status": "failed", "summary": "Check found gaps"})
        result = monitor.snapshot(self.now)
        self.assertEqual(result["counts"], {"total": 8, "running": 1, "terminal": 6,
                                           "reports": 1, "issues": 5})
        self.assertEqual(result["run"]["phase"], "Review queue")
        self.assertEqual(result["run"]["verification"]["status"], "failed")
        self.assertIsNone(monitor.report("s-4"))

    def test_heartbeat_evidence_remains_separate_from_running_status(self):
        monitor = self.make_monitor(5, stale_after_seconds=30)
        old = iso(self.now - timedelta(seconds=30))
        start = iso(self.now - timedelta(minutes=20))
        self.run_state(heartbeat_at=iso(self.now - timedelta(seconds=5)))
        self.state(0, status="running", started_at=start, updated_at=start)
        self.state(1, status="running", heartbeat_at=old)
        self.state(2, status="running", heartbeat_at=iso(self.now + timedelta(seconds=1)))
        self.state(3, status="failed", heartbeat_at=old)
        self.state(4, status="completed", started_at=start, finished_at=iso(self.now))
        agents = monitor.snapshot(self.now)["agents"]
        self.assertEqual([a["freshness"] for a in agents], ["fresh", "stale", "unknown", None, None])
        self.assertEqual([a["heartbeat_source"] for a in agents[:2]], ["run", "agent"])
        self.assertEqual([a["status"] for a in agents[:2]], ["running", "running"])
        self.assertEqual(agents[0]["elapsed_seconds"], 1200)
        self.assertEqual(agents[4]["elapsed_seconds"], 1200)

    def test_missing_and_disabled_heartbeats(self):
        self.state(0, status="running", heartbeat_at="2026-01-01T08:59:00")
        self.assertEqual(self.make_monitor().snapshot(self.now)["agents"][0]["freshness"], "unknown")
        self.assertIsNone(self.make_monitor(stale_after_seconds=0).snapshot(self.now)["agents"][0]["freshness"])

    def test_unknown_and_partial_usage_with_distinct_cache_basis(self):
        monitor = self.make_monitor(3, output_budget_tokens=45)
        self.state(0, status="running", usage={"output_tokens": 0, "reported_input_tokens": True,
                   "input_basis": "excludes_cache", "state": "partial"})
        self.state(1, status="completed", usage={"output_tokens": 60, "reported_input_tokens": 100,
                   "input_basis": "includes_cache", "cache_read_tokens": 50, "state": "final"})
        result = monitor.snapshot(self.now)
        self.assertIsNone(result["agents"][0]["usage"]["reported_input_tokens"])
        self.assertIsNone(result["agents"][0]["usage"]["cache_read_tokens"])
        self.assertEqual(result["agents"][0]["usage"]["output_tokens"], 0)
        self.assertEqual(result["agents"][1]["usage"]["reported_input_tokens"], 100)
        self.assertEqual(result["agents"][1]["usage"]["cache_read_tokens"], 50)
        self.assertEqual(result["agents"][1]["usage"]["input_basis"], "includes_cache")
        self.assertEqual(result["usage"], {"output_tokens_known_subtotal": 60, "output_agents_with_values": 2,
                                          "output_agents_final": 1, "output_budget_tokens": 45})

    def test_json_cache_and_atomic_replacement(self):
        monitor = self.make_monitor()
        path = self.state(0, status="running")
        self.assertIsNone(monitor.snapshot(self.now)["agents"][0]["source_issue"])
        with path.open("w", encoding="utf-8") as broken:
            broken.write('{"schema_version":')
        result = monitor.snapshot(self.now)["agents"][0]
        self.assertEqual((result["source_issue"], result["status"]), ("cached", "running"))
        self.state(0, status="pending")
        time_before_replace = path.stat().st_mtime_ns
        self.assertEqual(monitor.snapshot(self.now)["agents"][0]["status"], "pending")
        self.state(0, status="running")
        os.utime(path, ns=(time_before_replace, time_before_replace))
        result = monitor.snapshot(self.now)["agents"][0]
        self.assertEqual((result["source_issue"], result["status"]), (None, "running"))
        path.unlink()
        self.assertEqual(monitor.snapshot(self.now)["agents"][0]["source_issue"], "missing")
        path.write_text("[]", encoding="utf-8")
        self.assertEqual(monitor.snapshot(self.now)["agents"][0]["source_issue"], "unreadable")

    def test_report_preview_bound(self):
        monitor = self.make_monitor()
        atomic_text(self.data / "reports/s-0.md", "x" * (REPORT_LIMIT + 10))
        report = monitor.report("s-0")
        self.assertEqual(len(report["text"]), REPORT_LIMIT)
        self.assertTrue(report["preview_truncated"])
        self.assertIsNone(monitor.report("unlisted"))

    def test_symbolic_link_escape_after_startup(self):
        monitor = self.make_monitor()
        outside = self.root / "external"
        outside.mkdir()
        (outside / "s-0.md").write_text("outside-data-root", encoding="utf-8")
        link = self.data / "reports"
        try:
            if os.name == "nt":
                import _winapi

                _winapi.CreateJunction(str(outside), str(link))
            else:
                link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"directory link creation is unavailable: {error}")
        self.assertFalse(monitor.snapshot(self.now)["agents"][0]["report_available"])
        self.assertIsNone(monitor.report("s-0"))
        with self.assertRaises(ValueError):
            self.make_monitor()

    def start_server(self):
        server = create_server(self.make_monitor(), 0)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        return server.server_port

    def request(self, port, path, headers=None, method="GET"):
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request(method, path, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_http_static_status_reports_and_route_allowlist(self):
        port = self.start_server()
        report_text = "# Example\n<script>alert('text only')</script>"
        atomic_text(self.data / "reports/s-0.md", report_text)
        self.assertEqual(self.request(port, "/")[0], 200)
        status, headers, data = self.request(port, "/api/status")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(data)["agents"][0]["report_available"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        status, headers, data = self.request(port, "/api/report?id=s-0")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(json.loads(data)["text"], report_text)
        for route in ("/reports", "/reports/s-0.md", "/../config.json", "/%2e%2e/config.json",
                      "/api/report?id=none"):
            self.assertEqual(self.request(port, route)[0], 404)
        for route in ("/api/report?id=..%2Fconfig.json", "/api/report?id=s-0&id=s-0",
                      "/api/report?path=reports%2Fs-0.md"):
            self.assertEqual(self.request(port, route)[0], 400)
        self.assertEqual(self.request(port, "/api/status", method="POST")[0], 405)

    def test_http_host_origin_and_cross_site_rejected(self):
        port = self.start_server()
        canonical = f"127.0.0.1:{port}"
        for headers in (
            {"Host": "evil.example"},
            {"Origin": "https://evil.example"},
            {"Origin": "null"},
            {"Origin": f"http://localhost:{port}"},
            {"Host": canonical, "Sec-Fetch-Site": "cross-site"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.request(port, "/api/status", headers)[0], 403)
        self.assertEqual(self.request(port, "/api/status", {"Origin": f"http://{canonical}"})[0], 200)
        self.assertEqual(self.request(port, "/api/status", {"Host": f"localhost:{port}"})[0], 200)


if __name__ == "__main__":
    unittest.main()
