import asyncio
import fcntl
import hashlib
import importlib
import io
import json
import os
import subprocess
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agent_release import (
    agent_update_available, build_agent_bundle, latest_agent_version, release_manifest, sign_release, verify_release_version,
)
from app.live_ops import _acme_files, _acme_write_lock, cleanup_bundle, extract_domain_bundle
from app.routers.node import _observed_client_ip, _render_agent_installer
from app.timeutil import iso_now


@pytest.fixture
def client(tmp_path, monkeypatch):
    paths = {
        "DATA_DIR": tmp_path / "data",
        "LOG_DIR": tmp_path / "logs",
        "RUNTIME_CONFIG_DIR": tmp_path / "config",
        "RUNTIME_TMP_DIR": tmp_path / "runtime",
        "FRONTEND_DIST": tmp_path / "no-frontend",
    }
    for name, value in paths.items():
        monkeypatch.setenv(f"SSL_SYNC_{name}", str(value))
    monkeypatch.setenv("SSL_SYNC_SECRET_KEY", "test-key-for-issue-regressions-with-32-bytes")
    monkeypatch.setenv("SSL_SYNC_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("SSL_SYNC_ADMIN_PASSWORD", "original-password")
    app = importlib.import_module("app.main").create_app()
    with TestClient(app) as test_client:
        yield test_client


def login(client, password="original-password"):
    response = client.post("/api/auth/login", json={"username": "admin", "password": password})
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["token"]}


def test_account_change_preserves_current_session_only(client):
    old = login(client)
    body = {"username": "admin", "currentPassword": "incorrect", "newPassword": "changed-password"}
    result = client.patch("/api/auth/account", headers=old, json=body)
    assert result.status_code == 400
    assert client.get("/api/auth/account", headers=old).status_code == 200

    body["currentPassword"] = "original-password"
    result = client.patch("/api/auth/account", headers=old, json=body)
    assert result.status_code == 200
    new = {"Authorization": "Bearer " + result.json()["token"]}
    assert client.get("/api/auth/account", headers=old).status_code == 401
    assert client.get("/api/auth/account", headers=new).status_code == 200
    assert client.get("/api/admin/events/stream", params={"token": new["Authorization"][7:]}).status_code == 401


def test_login_limits_repeated_attempts(client):
    for _ in range(5):
        result = client.post("/api/auth/login", json={"username": "admin", "password": "invalid"})
        assert result.status_code == 401
    result = client.post("/api/auth/login", json={"username": "another", "password": "invalid"})
    assert result.status_code == 429
    assert int(result.headers["Retry-After"]) > 0


def test_login_rate_limit_does_not_lock_an_account_across_ips(client):
    with TestClient(client.app, client=("192.0.2.10", 50000)) as first:
        for _ in range(5):
            response = first.post("/api/auth/login", json={"username": "admin", "password": "invalid"})
            assert response.status_code == 401
        assert first.post("/api/auth/login", json={"username": "admin", "password": "invalid"}).status_code == 429

    with TestClient(client.app, client=("192.0.2.11", 50000)) as second:
        assert login(second)["Authorization"].startswith("Bearer ")


def test_blocked_address_can_still_sign_in_with_the_right_password(client, monkeypatch):
    from app.routers import auth

    async def instant(_seconds):
        return None

    monkeypatch.setattr(auth, "_pause", instant)
    with TestClient(client.app, client=("192.0.2.20", 50000)) as peer:
        for _ in range(5):
            assert peer.post("/api/auth/login", json={"username": "admin", "password": "invalid"}).status_code == 401
        blocked = peer.post("/api/auth/login", json={"username": "admin", "password": "invalid"})
        assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) > 0
        assert login(peer)["Authorization"].startswith("Bearer ")


def test_domain_validation_and_provider_switch(client):
    headers = login(client)
    endpoint = "/api/admin/dns-channels"
    channel = client.post(endpoint, headers=headers, json={
        "name": "Test DNS", "provider": "dns_cf", "credentials": {"CF_Token": "example-value"},
    }).json()
    settings = {"domain": "Example.COM.", "dnsChannelId": channel["id"]}
    assert client.post("/api/admin/domains", headers=headers, json=settings).json()["domain"] == "example.com"
    settings["domain"] = "invalid..example.com"
    assert client.post("/api/admin/domains", headers=headers, json=settings).status_code == 422

    endpoint += "/" + channel["id"]
    assert client.patch(endpoint, headers=headers, json={"provider": "dns_ali"}).status_code == 400
    result = client.patch(endpoint, headers=headers, json={"provider": "dns_ali", "credentials": {"Ali_Key": "value"}})
    assert result.status_code == 400
    result = client.patch(endpoint, headers=headers, json={
        "provider": "dns_ali", "credentials": {"Ali_Key": "value", "Ali_Secret": "value"},
    })
    assert result.status_code == 200
    assert set(result.json()["credentials"]) == {"Ali_Key", "Ali_Secret"}
    unsafe = client.patch(endpoint, headers=headers, json={"credentials": {"REQUESTED_DOMAIN": "reserved"}})
    assert unsafe.status_code == 422


def test_assignments_omit_webdav_credentials(client):
    headers = login(client)
    created = client.post("/api/admin/nodes", headers=headers, json={"name": "Test Node"})
    assert created.status_code == 200
    result = client.get("/api/node/v1/assignments", headers={"Authorization": "Bearer " + created.json()["token"]})
    assert result.status_code == 200
    assert set(result.json()) == {"nodeId", "assignments"}


def test_observed_client_ip_uses_socket_peer():
    request = SimpleNamespace(
        client=SimpleNamespace(host="192.0.2.1"),
        headers={"forwarded": "for=192.0.2.2", "x-forwarded-for": "192.0.2.3", "x-real-ip": "192.0.2.4"},
    )
    assert _observed_client_ip(request) == "192.0.2.1"


def test_extract_bundle_reads_acme_files_without_mutating_config(tmp_path):
    actual = tmp_path / "*.example.com_ecc"
    actual.mkdir()
    subdomain = tmp_path / "*.sub.example.com_ecc"
    subdomain.mkdir()
    config_file = actual / "*.example.com.conf"
    config_file.write_text("existing config")
    subprocess.run(
        ["openssl", "req", "-new", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
         "-nodes", "-subj", "/CN=example.com", "-days", "2", "-keyout", str(actual / "*.example.com.key"),
         "-out", str(actual / "fullchain.cer")],
        check=True, capture_output=True,
    )
    config = SimpleNamespace(db_path=tmp_path / "db", runtime_tmp_dir=tmp_path)
    settings = {"acme": {"acmeHome": str(tmp_path)}}
    with (tmp_path / "db.acme.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            extract_domain_bundle(config, settings, "example.com")
    bundle = extract_domain_bundle(config, settings, "example.com")
    try:
        assert bundle.sha256 == hashlib.sha256((actual / "fullchain.cer").read_bytes()).hexdigest()
        assert bundle.key_file.stat().st_mode & 0o777 == 0o600
        assert config_file.read_text() == "existing config"
    finally:
        cleanup_bundle(bundle)


def test_agent_release_rejects_missing_and_modified_signatures(tmp_path):
    private_key = tmp_path / "private.pem"
    signing_dir = tmp_path / "published"
    with pytest.raises(ValueError):
        build_agent_bundle(signing_dir)
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private_key)], check=True)
    sign_release(private_key, signing_dir)
    assert sorted(path.name for path in signing_dir.iterdir()) == ["manifest.json", "manifest.sig", "public.pem"]
    payload = build_agent_bundle(signing_dir)
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        assert "manifest.sig" in archive.getnames()
        assert latest_agent_version().encode() in archive.extractfile("manifest.json").read()
    sig = signing_dir / "manifest.sig"
    contents = bytearray(sig.read_bytes())
    contents[0] ^= 1
    sig.write_bytes(contents)
    with pytest.raises(ValueError, match="signature"):
        build_agent_bundle(signing_dir)


def test_http_installer_refuses_before_host_modifications(tmp_path):
    script = tmp_path / "installer.sh"
    script.write_text(_render_agent_installer("http://192.0.2.10", "", "", "", ""))
    subprocess.run(["bash", "-n", str(script)], check=True)
    result = subprocess.run(["bash", str(script), "--token", "test"], text=True, capture_output=True)
    assert result.returncode == 1
    assert "Master URL must use HTTPS" in result.stderr


def test_acme_writer_waits_for_readers_without_blocking_the_loop(tmp_path, monkeypatch):
    monkeypatch.setattr("app.live_ops.ACME_LOCK_RETRY_SECONDS", 0.005)
    config = SimpleNamespace(db_path=tmp_path / "db")

    async def run():
        entered = asyncio.Event()

        async def writer():
            async with _acme_write_lock(config):
                entered.set()

        with _acme_files(config):
            task = asyncio.create_task(writer())
            await asyncio.sleep(0.02)
            assert not task.done()
            assert not entered.is_set()
        await asyncio.wait_for(task, 1)
        assert entered.is_set()

    asyncio.run(run())


def test_acme_writer_reports_a_readable_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr("app.live_ops.ACME_WRITE_LOCK_TIMEOUT_SECONDS", 0.01)
    config = SimpleNamespace(db_path=tmp_path / "db")

    async def run():
        with _acme_files(config), pytest.raises(RuntimeError, match="Certificate files are busy"):
            async with _acme_write_lock(config):
                pytest.fail("Writer acquired a lock held by a reader")

    asyncio.run(run())


def test_legacy_gateway_only_serves_assigned_certificates(client, monkeypatch):
    monkeypatch.setattr("app.routers.node.utc_now", lambda: datetime(2026, 12, 3, tzinfo=timezone.utc))
    headers = login(client)
    node = client.post("/api/admin/nodes", headers=headers, json={"name": "Legacy Node"}).json()
    node_headers = {"Authorization": "Bearer " + node["token"]}
    assert client.post("/api/node/v1/heartbeat", headers=node_headers, json={"version": "2026.08.15.1"}).status_code == 200
    assignments = client.get("/api/node/v1/assignments", headers=node_headers)
    assert assignments.status_code == 200
    assert assignments.headers["Cache-Control"] == "no-store"
    gateway = assignments.json()["webdav"]
    assert gateway["url"].endswith("/api/node/v1/legacy-certificates")
    credentials = tuple(gateway["auth"].split(":", 1))
    auth = client.app.state.db
    now = iso_now()
    auth.execute("INSERT INTO dns_channels VALUES ('c', 'DNS', 'dns_cf', '{}', ?, ?)", (now, now))
    auth.execute(
        "INSERT INTO domains (id, domain, dns_channel_id, cert_sha256, created_at, updated_at) "
        "VALUES ('d', 'example.com', 'c', 'test-digest', ?, ?)",
        (now, now),
    )
    path = "/api/node/v1/legacy-certificates/example.com/example.com.sha256"
    assert client.get(path, auth=credentials).status_code == 404
    assert client.put(path, auth=credentials).status_code == 405
    ok = client.put(f"/api/admin/nodes/{node['id']}/assignments", headers=headers, json={"domainIds": ["d"]})
    assert ok.status_code == 200
    assert client.get(path, auth=credentials).text == "test-digest\n"

    assert client.post("/api/node/v1/heartbeat", headers=node_headers,
                       json={"version": "2026.12.02.3", "hasUpgradeKey": False}).status_code == 200
    detail = client.get(f"/api/admin/nodes/{node['id']}", headers=headers).json()
    assert detail["hasUpgradeKey"] is False
    assert "webdav" not in client.get("/api/node/v1/assignments", headers=node_headers).json()
    assert client.get(path, auth=credentials).status_code == 401

    assert client.post("/api/node/v1/heartbeat", headers=node_headers, json={"version": "2026.08.15.1"}).status_code == 200
    monkeypatch.setattr("app.routers.node.utc_now", lambda: datetime(2027, 3, 2, tzinfo=timezone.utc))
    assert "webdav" not in client.get("/api/node/v1/assignments", headers=node_headers).json()
    assert client.get(path, auth=credentials).status_code == 401


def test_installer_preserves_local_settings_and_uses_explicit_master_url(tmp_path):
    for directory in ("etc/default", "etc/systemd/system", "usr/local/bin", "var/log", "bin", "certs"):
        (tmp_path / directory).mkdir(parents=True)
    config = tmp_path / "etc/default/cert-node"
    config.write_text(
        f"MASTER_URL=http://old.example.com\nNODE_TOKEN=old-token\nCERT_BASE_DIR={tmp_path}/certs\n"
        "ALLOW_INSECURE=1\nTG_CHAT_ID='fixture-chat'\nSERVICE_TEST_CMD='custom nginx -t'\n"
    )
    script = _render_agent_installer("http://default.example.com", "#!/bin/bash\nexit 0", "", "", "")
    for path in ("/etc/", "/etc/default ", "/usr/local/bin", "/var/log"):
        script = script.replace(path, str(tmp_path) + path)
    script = script.replace('if [[ ${EUID} -ne 0 ]]; then', 'if false; then')
    script_file = tmp_path / "installer.sh"
    script_file.write_text(script)
    for command in ("apt-get", "systemctl"):
        executable = tmp_path / "bin" / command
        executable.write_text("#!/bin/bash\nexit 0\n")
        executable.chmod(0o700)
    result = subprocess.run(
        ["bash", str(script_file), "--preserve-config", "--master-url", "https://new.example.com"],
        env={**os.environ, "PATH": f"{tmp_path}/bin:{os.environ['PATH']}"},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    result = subprocess.check_output(
        ["bash", "-c", 'source "$1"; printf "%s\n" "$MASTER_URL" "$NODE_TOKEN" "$TG_CHAT_ID" "$SERVICE_TEST_CMD" "$ALLOW_INSECURE"',
         "_", str(config)], text=True,
    )
    assert result.splitlines() == ["https://new.example.com", "old-token", "fixture-chat", "custom nginx -t", "0"]


def test_changed_node_assets_require_a_new_release_version():
    current = release_manifest()
    prior = json.loads(current)
    prior["files"]["cert-node-pull.sh"]["sha256"] = "old hash"
    with pytest.raises(ValueError, match="Bump AGENT_VERSION"):
        verify_release_version(json.dumps(prior).encode(), current)
    prior["version"] = "2026.12.02.2"
    verify_release_version(json.dumps(prior).encode(), current)
    assert agent_update_available(prior["version"])

def test_login_ipv6_prefix_and_account_delay(client, monkeypatch):
    from app.routers import auth
    assert auth._login_bucket("2001:db8::10") == auth._login_bucket("2001:db8::20")
    assert auth._login_bucket("2001:db8::10") != auth._login_bucket("2001:db8:0:1::10")
    assert auth._login_bucket("::ffff:192.0.2.1") == auth._login_bucket("192.0.2.1")
    delays = []

    async def record(seconds):
        delays.append(seconds)

    monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: 1000))
    monkeypatch.setattr(auth, "_pause", record)
    for i in range(6):
        with TestClient(client.app, client=(f"192.0.2.{i+1}", 50000)) as peer:
            assert peer.post("/api/auth/login", json={"username": "admin", "password": "bad"}).status_code == 401
    assert delays == [0.25]
    login(client)
    assert delays == [0.25, 0.5]
    login(client)
    assert len(delays) == 2


def test_node_release_matches_checked_in_manifest():
    manifest = Path(__file__).resolve().parents[3] / "release" / "agent-manifest.json"
    current = release_manifest()
    verify_release_version(manifest.read_bytes(), current)
    assert json.loads(manifest.read_bytes()) == json.loads(current), "Refresh release/agent-manifest.json"


def test_admin_audit_is_authenticated_paginated_and_excludes_secrets(client):
    assert client.get("/api/admin/audit").status_code == 401
    headers = login(client)
    response = client.post("/api/admin/dns-channels?private=secret-query", headers=headers, json={
        "name": "DNS", "provider": "dns_cf", "credentials": {"CF_Token": "secret-value"},
    })
    assert response.is_success
    assert client.delete("/api/admin/nodes/nonexistent", headers=headers).status_code == 404
    audit = client.get("/api/admin/audit", headers=headers)
    assert audit.is_success
    data = audit.json()
    assert data[0]["status"] == 404 and data[0]["target"] == "nonexistent"
    assert data[1]["operation"] == "admin/dns-channels" and data[1]["actor"] == "admin"
    assert data[2]["operation"] == "auth/login"
    assert all(s not in audit.text for s in ["original-password", "secret-value", "secret-query", headers["Authorization"]])
    older = client.get("/api/admin/audit", params={"before": data[1]["id"]}, headers=headers)
    assert older.json() == data[2:]
