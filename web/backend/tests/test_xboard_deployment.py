import base64
import json
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import Database
from app.events import EventHub
from app.routers.xboard import router
from app.timeutil import iso_now, to_iso, utc_now


class XboardDeploymentTests(unittest.TestCase):
    node_id = "n_" + "1" * 32
    endpoint = "/api/integrations/xboard/deployments/" + node_id

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.key = root / "signing.pem"
        config = root / "xboard-deploy"
        config.mkdir()
        (config / "targets.json").write_text(json.dumps({self.node_id: "example.com"}))
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", self.key],
            check=True, capture_output=True,
        )
        subprocess.run(
            ["openssl", "pkey", "-in", self.key, "-pubout", "-out", config / "public.pem"],
            check=True, capture_output=True,
        )
        self.db = Database(root / "db.sqlite")
        self.db.init()
        now = iso_now()
        self.db.execute("INSERT INTO dns_channels VALUES ('c','DNS','dns_cf','{}',?,?)", (now, now))
        self.db.execute(
            "INSERT INTO domains (id,domain,dns_channel_id,cert_sha256,expires_at,created_at,updated_at) "
            "VALUES ('d','example.com','c',?,?,?,?)",
            ("f" * 64, to_iso(utc_now() + timedelta(days=7)), now, now),
        )
        self.db.execute(
            "INSERT INTO nodes (id,name,token_hash,last_heartbeat_at,created_at,updated_at) VALUES (?,'Test node','hash',?,?,?)",
            (self.node_id, now, now, now),
        )
        self.db.execute(
            "INSERT INTO node_assignments (id,node_id,domain_id,desired_sha256,created_at,updated_at) VALUES ('a',?,'d',?,?,?)",
            (self.node_id, "f" * 64, now, now),
        )
        app = FastAPI()
        app.state.config = SimpleNamespace(runtime_config_dir=root, node_heartbeat_interval_seconds=150,
                                           node_offline_missed_heartbeats=5)
        app.state.db = self.db
        app.state.event_hub = EventHub(self.db)
        app.include_router(router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def sign(self, method, path=None, age=0):
        timestamp = str(int(time.time()) - age)
        signature = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", self.key],
            input=f"{method}\n{path or self.endpoint}\n{timestamp}".encode(),
            check=True, capture_output=True,
        ).stdout
        return {"X-Xboard-Time": timestamp, "X-Xboard-Signature": base64.b64encode(signature).decode()}

    def test_only_fresh_scoped_requests_can_queue(self):
        for headers in ({}, self.sign("GET"), self.sign("POST", age=61)):
            self.assertEqual(self.client.post(self.endpoint, headers=headers).status_code, 403)
        other = self.endpoint[:-1] + "2"
        self.assertEqual(self.client.post(other, headers=self.sign("POST", other)).status_code, 403)
        self.db.execute("DELETE FROM node_assignments")
        result = self.client.post(self.endpoint, headers=self.sign("POST"))
        self.assertEqual(result.json()["state"], "unassigned")
        self.assertEqual(self.db.query_all("SELECT id FROM node_commands"), [])

    def test_queue_deduplicates_and_reports_the_node_result(self):
        headers = self.sign("POST")
        with ThreadPoolExecutor(max_workers=2) as workers:
            responses = workers.map(lambda _: self.client.post(self.endpoint, headers=headers), (0, 1))
            self.assertEqual([r.json()["state"] for r in responses], ["pending", "pending"])
        commands = self.db.query_all("SELECT * FROM node_commands")
        self.assertEqual(len(commands), 1)
        self.assertEqual(json.loads(commands[0]["payload_json"])["domainIds"], ["d"])
        self.assertEqual(len(self.db.query_all("SELECT id FROM jobs")), 1)
        self.db.execute("UPDATE node_commands SET status='failed', completed_at=?", (iso_now(),))
        result = self.client.get(self.endpoint, headers=self.sign("GET")).json()
        self.assertEqual(result["state"], "failed")
        self.assertIsNotNone(result["at"])
        self.db.execute(
            "UPDATE node_commands SET created_at=?", (to_iso(utc_now() - timedelta(minutes=3)),),
        )
        result = self.client.post(self.endpoint, headers=self.sign("POST")).json()
        self.assertEqual(result["state"], "pending")

    def test_new_certificate_does_not_reuse_previous_success(self):
        self.client.post(self.endpoint, headers=self.sign("POST")).raise_for_status()
        self.db.execute("UPDATE node_commands SET status='completed', completed_at=?", (iso_now(),))
        self.db.execute("UPDATE domains SET cert_sha256=?", ("a" * 64,))
        self.db.execute("UPDATE node_assignments SET desired_sha256=?", ("a" * 64,))
        self.assertEqual(self.client.get(self.endpoint, headers=self.sign("GET")).json()["state"], "ready")
        self.assertEqual(self.client.post(self.endpoint, headers=self.sign("POST")).json()["state"], "pending")
        self.assertEqual(len(self.db.query_all("SELECT id FROM node_commands")), 2)

    def test_rollout_controls_apply_to_xboard(self):
        now = iso_now()
        self.db.execute("INSERT INTO nodes (id,name,token_hash,last_heartbeat_at,created_at,updated_at) VALUES ('canary','Canary','h',?,?,?)",
                        (now, now, to_iso(utc_now() - timedelta(days=1))))
        self.db.execute("INSERT INTO node_assignments (id,node_id,domain_id,desired_sha256,created_at,updated_at) VALUES ('c','canary','d',?,?,?)",
                        ("f" * 64, to_iso(utc_now() - timedelta(days=1)), now))
        # The canary has not verified the release yet, so this node must wait its turn.
        self.assertEqual(self.client.post(self.endpoint, headers=self.sign("POST")).json()["state"], "waiting")
        self.db.execute("UPDATE node_assignments SET status='synced', deployed_sha256=?, tls_verified=1 WHERE node_id='canary'", ("f" * 64,))
        self.assertEqual(self.client.post(self.endpoint, headers=self.sign("POST")).json()["state"], "pending")
        command = self.db.query_one("SELECT id FROM node_commands")["id"]
        self.assertEqual(self.db.query_one("SELECT deploy_command_id FROM node_assignments WHERE id='a'")["deploy_command_id"], command)

    def test_paused_release_and_disabled_domain_are_refused(self):
        self.db.execute("UPDATE node_assignments SET paused_release=?", ("f" * 64,))
        self.assertEqual(self.client.post(self.endpoint, headers=self.sign("POST")).json()["state"], "paused")
        self.db.execute("UPDATE node_assignments SET paused_release=NULL")
        self.db.execute("UPDATE domains SET enabled=0")
        self.assertEqual(self.client.post(self.endpoint, headers=self.sign("POST")).json()["state"], "unavailable")
        self.assertEqual(self.db.query_all("SELECT id FROM node_commands"), [])
