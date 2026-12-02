from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import tarfile
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory


SELF_UPDATE_MIN_VERSION = "2026.12.02.1"
API_ONLY_CERT_VERSION = "2026.12.02.1"
AGENT_FILES = (
    ("cert-node-agent.sh", 0o750),
    ("cert-node-pull.sh", 0o750),
    ("cert-puller.service", 0o644),
    ("cert-puller.timer", 0o644),
)
VERSION_PATTERN = re.compile(r'^AGENT_VERSION="([^"]+)"$', re.MULTILINE)


def node_asset_dir() -> Path:
    bundled = Path("/opt/ssl-sync-node")
    if bundled.exists():
        return bundled

    for parent in Path(__file__).resolve().parents:
        if (parent / "cert-node-agent.sh").exists():
            return parent
    return Path.cwd()


@lru_cache(maxsize=1)
def latest_agent_version() -> str:
    source = (node_asset_dir() / "cert-node-agent.sh").read_text(encoding="utf-8")
    match = VERSION_PATTERN.search(source)
    if match is None:
        raise RuntimeError("Unable to determine bundled node agent version")
    return match.group(1)


def supports_self_update(version: str | None) -> bool:
    return _version_key(version) >= _version_key(SELF_UPDATE_MIN_VERSION)


def needs_legacy_certificate_gateway(version: str | None) -> bool:
    return bool(version and (0,) < _version_key(version) < _version_key(API_ONLY_CERT_VERSION))


def agent_update_available(current_version: str | None) -> bool:
    return _version_key(latest_agent_version()) > _version_key(current_version)


def _release_contents() -> tuple[bytes, dict[str, bytes]]:
    asset_dir = node_asset_dir()
    payloads = {name: (asset_dir / name).read_bytes() for name, _ in AGENT_FILES}
    manifest = json.dumps(
        {
            "version": latest_agent_version(),
            "minimumSelfUpdateVersion": SELF_UPDATE_MIN_VERSION,
            "files": {name: {"sha256": hashlib.sha256(payloads[name]).hexdigest(), "mode": mode}
                      for name, mode in AGENT_FILES},
        },
        separators=(",", ":"),
    ).encode("utf-8")
    return manifest, payloads


def verify_agent_signature(signing_dir: Path, manifest: bytes) -> bytes:
    public_key = signing_dir / "public.pem"
    signature_path = signing_dir / "manifest.sig"
    if not public_key.is_file() or not signature_path.is_file():
        raise ValueError("Signed agent release is unavailable")
    signature = signature_path.read_bytes()
    if len(signature) != 64:
        raise ValueError("Invalid agent release signature")
    with TemporaryDirectory() as work_dir:
        manifest_path = Path(work_dir) / "manifest.json"
        manifest_path.write_bytes(manifest)
        verified = subprocess.run(
            ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(public_key), "-rawin",
             "-in", str(manifest_path), "-sigfile", str(signature_path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        )
    if verified.returncode:
        raise ValueError("Agent release does not match its signature")
    return signature


def build_agent_bundle(signing_dir: Path) -> bytes:
    manifest, payloads = _release_contents()
    signature = verify_agent_signature(signing_dir, manifest)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        _add_bytes(archive, "manifest.json", manifest, 0o644)
        _add_bytes(archive, "manifest.sig", signature, 0o644)
        for name, mode in AGENT_FILES:
            _add_bytes(archive, name, payloads[name], mode)
    return buffer.getvalue()


def sign_release(private_key: Path, output_dir: Path) -> None:
    manifest, _ = _release_contents()
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_dir) as work_dir:
        work = Path(work_dir)
        source = work / "manifest.json"
        source.write_bytes(manifest)
        subprocess.run(
            ["openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(work / "public.pem")],
            check=True,
        )
        subprocess.run(
            ["openssl", "pkeyutl", "-sign", "-inkey", str(private_key), "-rawin",
             "-in", str(source), "-out", str(work / "manifest.sig")],
            check=True,
        )
        verify_agent_signature(work, manifest)
        (work / "public.pem").replace(output_dir / "public.pem")
        (work / "manifest.sig").replace(output_dir / "manifest.sig")


def _version_key(version: str | None) -> tuple[int, ...]:
    values = [int(part) for part in re.findall(r"\d+", str(version or ""))]
    return tuple(values) if values else (0,)


def _add_bytes(archive: tarfile.TarFile, name: str, payload: bytes, mode: int) -> None:
    info = tarfile.TarInfo(name=name)
    info.size = len(payload)
    info.mode = mode
    archive.addfile(info, io.BytesIO(payload))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sign the bundled node-agent release on a trusted host.")
    parser.add_argument("--signing-key", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    sign_release(args.signing_key, args.output_dir)
