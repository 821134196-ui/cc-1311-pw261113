"""Tests for the Publisher core and the stdlib HTTP transport."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from publisher.publisher import Publisher  # noqa: E402
from publisher.server import make_server  # noqa: E402
from publisher.scenario import load_config  # noqa: E402


def _http_json(server, method: str, path: str, body: dict | None = None):
    url = f"http://127.0.0.1:{server.server_address[1]}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


class TestPublisherCore(unittest.TestCase):
    def test_predict_envelope_and_event(self):
        pub = Publisher(config=load_config("routing_pin"))
        resp = pub.predict({
            "text": "医院医生手术治疗癌症疫苗",
            "tenant_id": "healthline",
            "caller_id": "partner-feed",
            "capabilities": ["schema:labels.v1-order"],
            "request_id": "fixed-id-1",
        })
        d = resp.to_dict()
        self.assertTrue(d["ok"])
        self.assertEqual(d["request_id"], "fixed-id-1")
        self.assertEqual(d["routing"]["model_version"], "v2")
        self.assertEqual(d["routing"]["schema_version"], "labels.v2")
        self.assertEqual(d["result"]["contract"], "legacy-v1-order")
        self.assertEqual(len(pub.metrics), 1)
        event = pub.metrics.events[0]
        self.assertEqual(event["request_id"], "fixed-id-1")
        self.assertIn("medical_health", event["native"]["probs"])
        self.assertNotIn("medical", event["native"]["probs"])  # native is v2 schema

    def test_batch_and_jsonl_flush(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "events.jsonl"
            pub = Publisher(config=load_config("routing_capability"), events_log=log)
            responses = pub.predict_batch([
                {"text": "足球比赛进球夺冠", "tenant_id": "t", "caller_id": "c",
                 "capabilities": ["schema:labels.v1-order"]},
                {"text": "人工智能大模型芯片", "tenant_id": "t", "caller_id": "c2",
                 "capabilities": ["schema:labels.v2"]},
            ])
            self.assertEqual(len(responses), 2)
            path = pub.flush_events()
            lines = path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 2)
            for line in lines:
                json.loads(line)  # valid JSONL

    def test_health_and_versions(self):
        pub = Publisher(config=load_config("routing_pin"))
        health = pub.health()
        self.assertEqual(health["status"], "ok")
        self.assertEqual(set(health["versions"]), {"v1", "v2"})
        versions = pub.versions()
        self.assertEqual(len(versions), 2)
        v2 = next(v for v in versions if v["version_id"] == "v2")
        self.assertEqual(v2["migration"]["merges"][0]["group_id"], "medical_health")


class TestHTTPServer(unittest.TestCase):
    def setUp(self):
        self.publisher = Publisher(config=load_config("routing_pin"))
        self.server = make_server("127.0.0.1", 0, self.publisher)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_health_and_versions_endpoints(self):
        status, body = _http_json(self.server, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        status, body = _http_json(self.server, "GET", "/versions")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["versions"]), 2)

    def test_predict_projection_over_http(self):
        status, body = _http_json(self.server, "POST", "/predict", {
            "text": "医院医生为患者手术，癌症疫苗临床治疗有效",
            "tenant_id": "healthline",
            "caller_id": "partner-feed",
            "capabilities": ["schema:labels.v1-order"],
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["routing"]["model_version"], "v2")
        result = body["result"]
        self.assertIsNone(result["probabilities"][3])
        self.assertIsNone(result["probabilities"][4])
        self.assertIsNotNone(result["groups"]["medical_health"]["prob"])

    def test_batch_endpoint(self):
        status, body = _http_json(self.server, "POST", "/predict/batch", {
            "requests": [
                {"text": "央行降息股市涨停", "tenant_id": "acme-bank",
                 "capabilities": ["schema:labels.v1-order"]},
                {"text": "电影票房导演演员演唱会", "tenant_id": "globemedia",
                 "capabilities": ["schema:labels.v2"]},
            ]
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["count"], 2)
        self.assertEqual(len(body["responses"]), 2)

    def test_admin_rollback_endpoint(self):
        # Current config is routing_pin (mixed). Roll back to its previous
        # snapshot: the Publisher was constructed directly with routing_pin,
        # so history has only one snapshot and rollback must 400.  Instead
        # apply baseline first, then mixed, then rollback.
        status, body = _http_json(self.server, "POST", "/admin/config",
                                  load_config("baseline_v1").to_dict())
        self.assertEqual(status, 200, body)
        status, body = _http_json(self.server, "POST", "/admin/config",
                                  load_config("routing_pin").to_dict())
        self.assertEqual(status, 200, body)
        status, body = _http_json(self.server, "POST", "/admin/rollback",
                                  {"reason": "http test"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["restored"]["config_version"], "cfg-baseline-v1-20261202")

        status, body = _http_json(self.server, "POST", "/predict", {
            "text": "医院手术治疗", "tenant_id": "healthline",
            "capabilities": ["schema:labels.v1-order"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(body["routing"]["model_version"], "v1")

    def test_empty_text_is_400(self):
        status, body = _http_json(self.server, "POST", "/predict", {"text": ""})
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"]["code"], "bad_request")

    def test_unknown_path_404(self):
        status, _ = _http_json(self.server, "GET", "/nope")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
