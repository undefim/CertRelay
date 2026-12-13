"""Encrypted Master snapshots. Recovery always writes to a new offline tree."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import ssl
import tarfile
import tempfile
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from pyrage import DecryptError, decrypt_io, encrypt_io, x25519

from .db import Database, dumps, merged_settings
from .live_ops import _acme_files
from .schemas import validate_domain
from .timeutil import iso_now, parse_iso, utc_now


DB = "data/ssl-sync.db"
CONFIG_FILES = ("agent-signing/public.pem", "agent-signing/manifest.sig",
                "xboard-deploy/public.pem", "xboard-deploy/targets.json")


def check_database(path: Path, home: Path) -> int:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or conn.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("SQLite validation failed")
        if conn.execute("SELECT count(*) FROM app_settings WHERE key IN ('settings','auth')").fetchone()[0] != 2:
            raise ValueError("Missing Master settings")
        rows = conn.execute("SELECT domain,cert_sha256 FROM domains WHERE cert_sha256 IS NOT NULL").fetchall()
        for name, digest in rows:
            validate_domain(name)
            for host, suffix in ((f"*.{name}", "_ecc"), (name, "_ecc"), (f"*.{name}", ""), (name, "")):
                folder = home / (host + suffix)
                chain, key = folder / "fullchain.cer", folder / (host + ".key")
                if chain.is_file() and key.is_file():
                    if hashlib.sha256(chain.read_bytes()).hexdigest() != digest:
                        raise ValueError("Published certificate digest mismatch")
                    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(chain, key, password=b"")
                    break
            else:
                raise ValueError("Missing published certificate or private key")
        return len(rows)


def status(config, db):
    row = db.query_one("SELECT value FROM app_settings WHERE key='snapshot'")
    info = json.loads(row["value"]) if row else {}
    recipient = config.backup_recipient
    fingerprint = hashlib.sha256(recipient.encode()).hexdigest()[:16]
    if info.get("keyId") != fingerprint:
        info = {"keyId": fingerprint}
    return {**info, "enabled": bool(recipient), "intervalHours": config.backup_hours, "keep": config.backup_keep}


def write_snapshot(config, key_id):
    recipient = x25519.Recipient.from_str(config.backup_recipient)
    dest = config.backup_dir
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    prefix = f"master-{key_id}-"
    target = dest / (prefix + utc_now().strftime("%Y%m%dT%H%M%S%fZ.age"))
    with tempfile.TemporaryDirectory(dir=config.runtime_tmp_dir) as work:
        work = Path(work)
        snapshot = work / "db"
        with _acme_files(config), closing(sqlite3.connect(config.db_path)) as src, closing(sqlite3.connect(snapshot)) as dst:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            settings = merged_settings(dst.execute("SELECT value FROM app_settings WHERE key='settings'").fetchone()[0])
            home = Path(settings["acme"]["acmeHome"]).expanduser().resolve()
            if not config.default_acme_home or home != Path(config.default_acme_home).expanduser().resolve():
                raise ValueError("ACME Home must match SSL_SYNC_DEFAULT_ACME_HOME")
            if not home.is_dir() or home == Path("/") or any(p.resolve().is_relative_to(home) for p in (dest, work, config.db_path)):
                raise ValueError("Use a dedicated ACME Home")
            count = check_database(snapshot, home)
            with tarfile.open(work / "archive", "w:gz", dereference=True) as archive:
                archive.add(snapshot, DB)
                for path in home.rglob("*"):
                    if path.is_symlink() or not (path.is_file() or path.is_dir()):
                        raise ValueError("Unsupported ACME file type")
                    if path.is_file():
                        archive.add(path, "acme/" + path.relative_to(home).as_posix(), recursive=False)
                for name in CONFIG_FILES:
                    path = config.runtime_config_dir / name
                    if path.is_file():
                        if path.resolve() != config.runtime_config_dir.resolve() / name:
                            raise ValueError("Linked configuration file")
                        archive.add(path, "config/" + name, recursive=False)
        with tempfile.NamedTemporaryFile(dir=dest, delete=False) as out:
            temporary = Path(out.name)
        try:
            with (work / "archive").open("rb") as source, temporary.open("wb") as encrypted:
                encrypt_io(source, encrypted, [recipient])
                encrypted.flush()
                os.fsync(encrypted.fileno())
            with temporary.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    for old in sorted(dest.glob(prefix + "*.age"), reverse=True)[config.backup_keep:]:
        if old.is_file() and not old.is_symlink():
            old.unlink()
    return {"file": target.name, "sha256": digest, "certificateCount": count, "lastSuccess": iso_now()}


def run_backup(config, db, *, force=False):
    if not config.backup_recipient:
        return None
    with open(str(config.db_path) + ".backup.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = status(config, db)
        last = parse_iso(info.get("lastSuccess"))
        retry = parse_iso(info.get("retryAt"))
        if not force and (retry and retry > utc_now() or not retry and last and last + timedelta(hours=config.backup_hours) > utc_now()):
            return None
        try:
            info.update(write_snapshot(config, info["keyId"]), error=None, retryAt=None)
        except BlockingIOError:
            # A renewal holds the acme.sh lock; try again shortly without reporting a failure.
            info.update(retryAt=(utc_now() + timedelta(minutes=2)).isoformat())
        except Exception as exc:
            detail = str(exc).strip().splitlines()[0][:200] if str(exc).strip() else ""
            info.update(error=f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__,
                        retryAt=(utc_now() + timedelta(minutes=15)).isoformat())
        db.execute("INSERT OR REPLACE INTO app_settings(key,value,updated_at) VALUES('snapshot',?,?)", (dumps(info), iso_now()))
        return info


def recover(source: Path, identity_file: Path, output: Path | None = None) -> int:
    identity = x25519.Identity.from_str(identity_file.read_text().strip())
    if output is not None:
        output = output.absolute()
        if output.exists() or output.is_symlink():
            raise FileExistsError("Recovery destination must not exist")
    with tempfile.TemporaryDirectory(dir=output.parent if output else None) as temp:
        root = Path(temp).resolve() / "recovered"
        for part in ("acme", "data", "config", "logs"):
            (root / part).mkdir(mode=0o700, parents=True)
        with source.open("rb") as encrypted, tempfile.TemporaryFile(dir=temp) as plain:
            try:
                decrypt_io(encrypted, plain, [identity])
            except (DecryptError, OSError) as exc:
                raise ValueError("Cannot authenticate or read this snapshot") from exc
            plain.seek(0)
            with tarfile.open(fileobj=plain, mode="r:gz") as archive:
                for member in archive:
                    name = member.name
                    if (not member.isfile() or ".." in Path(name).parts or
                            not (name == DB or name.startswith("acme/") or name in {"config/" + f for f in CONFIG_FILES})):
                        raise ValueError("Unexpected archive member")
                    path = root / name
                    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with archive.extractfile(member) as src, path.open("xb") as dst:
                        path.chmod(0o700 if member.mode & 0o111 else 0o600)
                        shutil.copyfileobj(src, dst)
        count = check_database(root / DB, root / "acme")
        if output is not None:
            with closing(sqlite3.connect(root / DB)) as conn, conn:
                now = iso_now()
                conn.execute("DELETE FROM app_settings WHERE key='snapshot'")
                conn.execute("UPDATE node_commands SET status='failed',last_error='Master restored',completed_at=?,updated_at=? WHERE status='pending'", (now, now))
                conn.execute("UPDATE jobs SET status='failed',error='Master restored',ended_at=?,updated_at=? WHERE status='running'", (now, now))
                conn.execute("UPDATE nodes SET last_heartbeat_at=NULL, is_online=0")
            if output.exists():
                raise FileExistsError(output)
            root.rename(output)
        return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("keygen").add_argument("identity", type=Path)
    commands.add_parser("backup")
    for cmd in ("verify", "restore"):
        sub = commands.add_parser(cmd)
        sub.add_argument("archive", type=Path)
        sub.add_argument("--identity", required=True, type=Path)
        if cmd == "restore":
            sub.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "keygen":
        identity = x25519.Identity.generate()
        with os.fdopen(os.open(args.identity, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(str(identity) + "\n")
        print(identity.to_public())
    elif args.command == "backup":
        from .config import load_config
        config = load_config()
        result = run_backup(config, Database(config.db_path), force=True)
        if not result or result.get("error"):
            raise SystemExit((result or {}).get("error") or "No backup recipient configured")
        print(json.dumps(result))
    else:
        count = recover(args.archive, args.identity, getattr(args, "output", None))
        print(f"Verified Master database and {count} published certificate pairs.")


if __name__ == "__main__":
    main()
