import json
import hashlib
import subprocess
from types import SimpleNamespace

import pytest
from pyrage import x25519
from app.db import Database, DEFAULT_SETTINGS
from app.recovery import recover, run_backup
from app.timeutil import iso_now


@pytest.fixture
def master(tmp_path):
    home = tmp_path / 'acme'
    pair = home / 'example.com_ecc'
    pair.mkdir(parents=True)
    chain = pair / 'fullchain.cer'
    subprocess.run(['openssl','req','-x509','-nodes','-newkey','ec','-pkeyopt','ec_paramgen_curve:prime256v1',
                    '-subj','/CN=example.com','-keyout',pair/'example.com.key','-out',chain], check=True, capture_output=True)
    db = Database(tmp_path/'master.db')
    db.init()
    now = iso_now()
    db.execute("INSERT INTO dns_channels VALUES ('c','test','dns_cf','{}',?,?)", (now, now))
    db.execute("INSERT INTO domains(id,domain,dns_channel_id,cert_sha256,created_at,updated_at) VALUES('d','example.com','c',?,?,?)",
               (hashlib.sha256(chain.read_bytes()).hexdigest(), now, now))
    settings = {**DEFAULT_SETTINGS, 'acme': {**DEFAULT_SETTINGS['acme'], 'acmeHome': str(home)}}
    db.execute("UPDATE app_settings SET value=? WHERE key='settings'", (json.dumps(settings),))
    key = x25519.Identity.generate()
    identity = tmp_path/'test.agekey'
    identity.write_text(str(key))
    config = SimpleNamespace(db_path=db.path, backup_dir=tmp_path/'backups', runtime_config_dir=tmp_path/'config',
                             runtime_tmp_dir=tmp_path, backup_recipient=str(key.to_public()), default_acme_home=str(home),
                             backup_keep=2, backup_hours=24)
    return config, db, identity


def test_snapshot_roundtrip_and_rotation(master, tmp_path):
    config, db, identity = master
    folder = config.runtime_config_dir/'xboard-deploy'
    folder.mkdir(parents=True)
    (folder/'targets.json').write_text('{}')
    (folder/'private.key').write_text('exclude')
    now = iso_now()
    db.execute("INSERT INTO nodes(id,name,token_hash,created_at,updated_at) VALUES('n','Demo','hash',?,?)", (now,now))
    db.execute("INSERT INTO node_commands(id,node_id,type,created_at,updated_at) VALUES('cmd','n','delete_domains',?,?)",(now, now))
    result = run_backup(config, db)
    assert not result.get('error'), result
    archive = config.backup_dir/result['file']
    assert archive.read_bytes().startswith(b'age-encryption.org/v1')
    assert run_backup(config, db) is None
    assert recover(archive,identity) == 1
    output = tmp_path/'restore'
    assert recover(archive,identity,output) == 1
    assert (output/'config/xboard-deploy/targets.json').exists()
    assert not (output/'config/xboard-deploy/private.key').exists()
    assert Database(output/'data/ssl-sync.db').query_one('SELECT status FROM node_commands')['status']=='failed'
    assert db.query_one('SELECT status FROM node_commands')['status']=='pending'
    with pytest.raises(FileExistsError):
        recover(archive,identity,output)
    for _ in range(2):
        assert not run_backup(config,db,force=True)['error']
    assert not archive.exists() and len(list(config.backup_dir.glob('*.age'))) == 2


def test_bad_identity_corruption_and_bad_pair(master, tmp_path):
    config, db, identity = master
    archive = config.backup_dir/run_backup(config, db)['file']
    other = tmp_path/'other.agekey'
    other.write_text(str(x25519.Identity.generate()))
    output = tmp_path/'out'
    with pytest.raises(ValueError, match="Cannot authenticate"):
        recover(archive,other,output)
    archive.write_bytes(archive.read_bytes()[:-20])
    with pytest.raises(ValueError, match="Cannot authenticate"):
        recover(archive,identity,output)
    assert not output.exists()
    (tmp_path/'acme/example.com_ecc/example.com.key').write_text('broken')
    assert run_backup(config,db,force=True)['error']
    assert run_backup(config,db) is None
    assert len(list(config.backup_dir.glob('*.age'))) == 1
