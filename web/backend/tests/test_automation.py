import asyncio
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.db import Database, dumps, DEFAULT_SETTINGS
from app.events import EventHub
from app.jobs import create_job, finish_job, recover_stale_jobs
from app.live_ops import DomainBundle
from app.scheduler import reconcile, queue_deployments, run_scheduler
from app.timeutil import iso_now, to_iso, utc_now


class AutomationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / 'test.db')
        self.db.init()
        self.hub = EventHub(self.db)
        self.app = SimpleNamespace(state=SimpleNamespace(db=self.db, event_hub=self.hub, config=None))
        now = iso_now()
        self.db.execute("INSERT INTO dns_channels VALUES ('c', 'DNS', 'dns_cf', '{}', ?, ?)", (now, now))
        self.db.execute("INSERT INTO domains (id, domain, dns_channel_id, created_at, updated_at) VALUES ('d', 'example.com', 'c', ?, ?)", (now, now))
        self.db.execute("INSERT INTO nodes (id, name, token_hash, created_at, updated_at) VALUES ('n', 'Node', 'hash', ?, ?)", (now, now))
        self.db.execute("INSERT INTO node_assignments (id, node_id, domain_id, created_at, updated_at) VALUES ('a', 'n', 'd', ?, ?)", (now, now))
        self.bundle = DomainBundle(Path('/unused'), Path('/unused'), 'new-sha', to_iso(utc_now() + timedelta(days=90)), Path(self.tmp.name) / 'bundle')

    async def test_alert_thresholds_retry_and_rotation(self):
        from app.scheduler import check_expiry
        config = {**DEFAULT_SETTINGS, 'telegram': {'botToken': 'test', 'chatId': 'test'}}
        self.db.execute("UPDATE app_settings SET value=? WHERE key='settings'", (dumps(config),))
        def set_expiry(days, digest='current'):
            self.db.execute("UPDATE domains SET cert_sha256=?, expires_at=?", (digest, to_iso(utc_now() + timedelta(days=days))))
        with patch('app.scheduler.send_telegram_message') as send:
            for days in (31, 30, 14, 7, 3, 1, 0):
                set_expiry(days)
                await check_expiry(self.app)
                await check_expiry(self.app)
            self.assertEqual(send.call_count, 6)
            set_expiry(2, 'next')
            send.side_effect = RuntimeError('unavailable')
            await check_expiry(self.app)
            await check_expiry(self.app)
            self.assertEqual(send.call_count, 7)
            self.db.execute("UPDATE expiry_alerts SET retry_at=NULL")
            send.side_effect = None
            await check_expiry(self.app)
            self.assertEqual(send.call_count, 8)
            self.assertEqual(len(self.db.query_all("SELECT * FROM events WHERE type='cert_expiring'")), 7)

    async def test_alerts_raised_without_telegram_are_not_replayed_later(self):
        from app.scheduler import check_expiry
        for days in (20, 10, 5):
            self.db.execute("UPDATE domains SET cert_sha256='current', expires_at=?", (to_iso(utc_now() + timedelta(days=days)),))
            await check_expiry(self.app)
        self.assertEqual(len(self.db.query_all("SELECT * FROM events WHERE type='cert_expiring'")), 3)
        config = {**DEFAULT_SETTINGS, 'telegram': {'botToken': 'test', 'chatId': 'test'}}
        self.db.execute("UPDATE app_settings SET value=? WHERE key='settings'", (dumps(config),))
        with patch('app.scheduler.send_telegram_message') as send:
            await check_expiry(self.app)
            self.assertEqual(send.call_count, 0)
            self.db.execute("UPDATE domains SET expires_at=?", (to_iso(utc_now() + timedelta(days=2)),))
            await check_expiry(self.app)
            self.assertEqual(send.call_count, 1)

    async def test_rollout_view_distinguishes_tls_errors_and_holds(self):
        from app.scheduler import rollout_plan
        self.db.execute("UPDATE node_assignments SET desired_sha256='new', deployed_sha256='new', status='synced', tls_verified=0")
        plan, = rollout_plan(self.db, 3)
        self.assertEqual((plan['wave'], plan['completed'], plan['failed']), (1, 0, ['n']))
        self.db.execute("UPDATE node_assignments SET tls_verified=1")
        plan, = rollout_plan(self.db, 3)
        self.assertEqual((plan['wave'], plan['completed'], plan['verified']), (None, 1, 1))
        self.db.execute("UPDATE node_assignments SET rollback_sha256='old', paused_release='new'")
        plan, = rollout_plan(self.db, 3)
        self.assertTrue(plan['paused'])
        self.assertEqual((plan['held'], plan['total'], plan['waiting']), (['n'], 0, []))

    async def test_rollout_waits_for_whole_wave_and_ack(self):
        now = iso_now()
        for i in range(1, 6):
            nid = f'n{i}'
            self.db.execute("INSERT INTO nodes(id,name,token_hash,created_at,updated_at) VALUES(?,?,?,?,?)",
                            (nid, nid, nid, now, now))
            self.db.execute("INSERT INTO node_assignments(id,node_id,domain_id,created_at,updated_at) VALUES(?,?,'d',?,?)",
                            (f'a{i}', nid, now, now))
        self.db.execute("UPDATE node_assignments SET desired_sha256='new'")
        def pending():
            queue_deployments(self.app)
            return {r['node_id'] for r in self.db.query_all("SELECT node_id FROM node_commands WHERE status='pending'")}
        def success(nid):
            self.db.execute("UPDATE node_assignments SET status='synced',deployed_sha256='new' WHERE node_id=?", (nid,))
            self.db.execute("UPDATE node_commands SET status='completed' WHERE node_id=?", (nid,))
        self.assertEqual(pending(), {'n'})
        self.db.execute("UPDATE node_assignments SET status='synced',deployed_sha256='new' WHERE node_id='n'")
        self.assertEqual(pending(), {'n'})
        # A report can arrive even when the final acknowledgement is lost.
        self.db.execute("UPDATE node_commands SET status='failed' WHERE node_id='n'")
        self.assertEqual(pending(), set())
        self.db.execute("UPDATE node_commands SET updated_at=?", (to_iso(utc_now()-timedelta(minutes=6)),))
        self.assertEqual(pending(), {'n'})
        success('n')
        self.assertEqual(pending(), {'n1','n2','n3'})
        success('n1')
        success('n2')
        self.db.execute("UPDATE node_assignments SET status='error' WHERE node_id='n3'")
        self.assertEqual(pending(), {'n3'})
        success('n3')
        self.assertEqual(pending(), {'n4','n5'})

    async def test_renewal_supersedes_queued_automatic_commands(self):
        from app.live_ops import update_domain_state
        self.db.execute("UPDATE node_assignments SET desired_sha256='previous'")
        queue_deployments(self.app)
        update_domain_state(self.db, 'd', self.bundle, mark_issued=True)
        recover_stale_jobs(self.db, self.hub)
        self.assertEqual(self.db.query_one("SELECT status FROM node_commands")['status'], 'failed')
        self.assertEqual(self.db.query_one("SELECT status FROM jobs")['status'], 'failed')
        self.assertEqual(self.db.query_one("SELECT desired_sha256 FROM node_assignments")['desired_sha256'], 'new-sha')

    async def test_renewal_keeps_other_domains_in_a_shared_command(self):
        from app.live_ops import update_domain_state
        now = iso_now()
        self.db.execute("INSERT INTO domains (id, domain, dns_channel_id, created_at, updated_at) VALUES ('d2', 'other.example.com', 'c', ?, ?)", (now, now))
        self.db.execute("INSERT INTO node_assignments (id, node_id, domain_id, created_at, updated_at) VALUES ('a2', 'n', 'd2', ?, ?)", (now, now))
        self.db.execute("UPDATE node_assignments SET desired_sha256='previous'")
        queue_deployments(self.app)
        update_domain_state(self.db, 'd', self.bundle, mark_issued=True)
        command = self.db.query_one("SELECT status, payload_json FROM node_commands")
        self.assertEqual(command['status'], 'pending')
        self.assertIn('"domainIds":["d2"]', command['payload_json'].replace(' ', ''))
        self.assertIsNone(self.db.query_one("SELECT deploy_command_id FROM node_assignments WHERE domain_id='d'")['deploy_command_id'])

    async def test_offline_canary_does_not_block_the_rollout(self):
        from app.scheduler import rollout_plan
        now = iso_now()
        recent = iso_now()
        stale = to_iso(utc_now() - timedelta(days=1))
        self.app.state.config = SimpleNamespace(node_heartbeat_interval_seconds=150, node_offline_missed_heartbeats=5)
        self.db.execute("UPDATE nodes SET last_heartbeat_at=? WHERE id='n'", (stale,))
        for i in range(1, 4):
            nid = f'n{i}'
            self.db.execute("INSERT INTO nodes(id,name,token_hash,last_heartbeat_at,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                            (nid, nid, nid, recent, now, now))
            self.db.execute("INSERT INTO node_assignments(id,node_id,domain_id,created_at,updated_at) VALUES(?,?,'d',?,?)",
                            (f'a{i}', nid, now, now))
        self.db.execute("UPDATE node_assignments SET desired_sha256='new'")
        queue_deployments(self.app)
        pending = {r['node_id'] for r in self.db.query_all("SELECT node_id FROM node_commands WHERE status='pending'")}
        self.assertEqual(pending, {'n1'})
        plan, = rollout_plan(self.db, 3, {'n1', 'n2', 'n3'})
        self.assertEqual(plan['deferred'], ['n'])
        self.assertIn('n', plan['waiting'])

    async def test_rollback_blocks_only_the_rejected_release_and_keeps_expiry(self):
        from app.live_ops import update_domain_state
        from app.scheduler import check_expiry
        from app.routers.admin import _queue_node_command
        now = iso_now()
        digest = 'b' * 64
        expiry = to_iso(utc_now() + timedelta(hours=18))
        self.db.execute("INSERT INTO nodes(id,name,token_hash,created_at,updated_at) VALUES('peer','Peer','h',?,?)", (now, now))
        self.db.execute("INSERT INTO node_assignments(id,node_id,domain_id,created_at,updated_at) VALUES('p','peer','d',?,?)", (now, now))
        self.db.execute("UPDATE node_assignments SET desired_sha256='rejected', backups_json=?", (dumps([digest]),))
        _queue_node_command(self.db, self.hub, 'n', 'rollback', ['d'], rollback=digest)
        self.db.execute("UPDATE node_commands SET status='completed'")
        self.db.execute("UPDATE node_assignments SET deployed_sha256=?, expires_at=?, status='synced' WHERE node_id='n'",
                        (digest, expiry))
        queue_deployments(self.app)
        self.assertFalse(self.db.query_all("SELECT * FROM node_commands WHERE status='pending'"))
        update_domain_state(self.db, 'd', self.bundle, mark_issued=True)
        queue_deployments(self.app)
        self.assertEqual(self.db.query_all("SELECT node_id FROM node_commands WHERE status='pending'"), [{'node_id':'peer'}])
        self.assertEqual(self.db.query_one("SELECT expires_at FROM node_assignments WHERE node_id='n'")['expires_at'], expiry)
        await check_expiry(self.app)
        self.assertEqual(len(self.db.query_all("SELECT * FROM events WHERE type='cert_expiring'")), 1)

    async def test_rollback_requires_reported_backup_and_pauses_until_resume(self):
        from app.routers.admin import _queue_node_command, rollback_node_certificate
        from app.routers.node import report
        from app.schemas import NodeReport, NodeReportItem, RollbackRequest
        from fastapi import HTTPException
        digest = 'a' * 64
        request = RollbackRequest(domainId='d', sha256=digest)
        self.db.execute("UPDATE node_assignments SET desired_sha256='new'")
        with self.assertRaises(HTTPException):
            await rollback_node_certificate('n', request, self.db, self.hub)
        node = {'id':'n', 'name':'Node'}
        await report(NodeReport(items=[NodeReportItem(domainId='d', status='synced', deployedSha256='new',
                                                       backupSha256=[digest])]), node, self.db, self.hub)
        await rollback_node_certificate('n', request, self.db, self.hub)
        with self.assertRaises(HTTPException):
            _queue_node_command(self.db, self.hub, 'n', 'sync_domains', ['d'])
        self.db.execute("UPDATE node_commands SET status='completed'")
        await report(NodeReport(items=[NodeReportItem(domainId='d', status='synced', deployedSha256=digest)]),
                     node, self.db, self.hub)
        queue_deployments(self.app)
        self.assertEqual(len(self.db.query_all("SELECT * FROM node_commands")), 1)
        self.assertEqual(self.db.query_one("SELECT status FROM node_assignments")['status'], 'synced')
        _queue_node_command(self.db, self.hub, 'n', 'sync_domains', ['d'])
        self.assertIsNone(self.db.query_one("SELECT rollback_sha256 FROM node_assignments")['rollback_sha256'])

    async def test_prune_history_preserves_recent_and_running_work(self):
        from app.scheduler import prune_history

        old = to_iso(utc_now() - timedelta(days=40))
        yesterday = to_iso(utc_now() - timedelta(days=2))
        running = create_job(self.db, self.hub, "renew", "d")
        completed = create_job(self.db, self.hub, "deploy", "n")
        finish_job(self.db, self.hub, completed["id"])
        self.db.execute("UPDATE jobs SET updated_at = ?, ended_at = ?", (old, old))
        self.db.execute("UPDATE events SET created_at = ?", (old,))
        heartbeat = self.hub.publish("node_heartbeat", "info", "Heartbeat")
        self.db.execute("UPDATE events SET created_at = ? WHERE id = ?", (yesterday, heartbeat["id"]))
        recent = self.hub.publish("job_started", "info", "New job")

        prune_history(self.db, 14, 30)

        self.assertEqual(self.db.query_all("SELECT id FROM jobs"), [{"id": running["id"]}])
        self.assertEqual(self.db.query_all("SELECT id FROM events"), [{"id": recent["id"]}])

    async def test_issue_and_queue_offline_node_once(self):
        with patch('app.scheduler.run_domain_script', new_callable=AsyncMock, return_value=self.bundle) as run:
            await reconcile(self.app)
            await reconcile(self.app)
        run.assert_awaited_once()
        self.assertTrue(run.call_args.kwargs['force_reissue'])
        self.assertEqual(len(self.db.query_all('SELECT * FROM node_commands')), 1)
        self.assertEqual(self.db.query_one("SELECT desired_sha256 FROM node_assignments")['desired_sha256'], 'new-sha')

    async def test_disabled_and_not_due_are_skipped(self):
        self.db.execute("UPDATE domains SET enabled = 0")
        with patch('app.scheduler.run_domain_script', new_callable=AsyncMock) as run:
            await reconcile(self.app)
            self.db.execute("UPDATE domains SET enabled = 1, expires_at = ?, cert_sha256 = 'old'", (self.bundle.expires_at,))
            await reconcile(self.app)
        run.assert_not_awaited()

    async def test_configured_threshold_is_used(self):
        settings = {**DEFAULT_SETTINGS, 'acme': {**DEFAULT_SETTINGS['acme'], 'defaultRenewDays': 30}}
        self.db.execute("UPDATE app_settings SET value = ? WHERE key = 'settings'", (dumps(settings),))
        self.db.execute("UPDATE domains SET expires_at = ?, cert_sha256 = 'old'", (to_iso(utc_now() + timedelta(days=20)),))
        with patch('app.scheduler.run_domain_script', new_callable=AsyncMock, return_value=self.bundle) as run:
            await reconcile(self.app)
        run.assert_awaited_once()

    async def test_renew_failure_cooldown(self):
        with patch('app.scheduler.run_domain_script', new_callable=AsyncMock, side_effect=RuntimeError('DNS failure')) as run:
            await reconcile(self.app)
            await reconcile(self.app)
        run.assert_awaited_once()
        self.assertEqual(self.db.query_one('SELECT status FROM jobs')['status'], 'failed')
        self.assertEqual(self.db.query_all('SELECT * FROM node_commands'), [])

    async def test_domain_delete_handles_missing_busy_and_queued_cleanup(self):
        from fastapi import HTTPException
        from app.db import loads_object
        from app.routers.admin import delete_domain

        with self.assertRaises(HTTPException) as missing:
            await delete_domain("missing", self.db, self.hub)
        self.assertEqual(missing.exception.status_code, 404)
        running = create_job(self.db, self.hub, "issue", "d")
        with self.assertRaises(HTTPException) as conflict:
            await delete_domain("d", self.db, self.hub)
        self.assertEqual(conflict.exception.status_code, 409)
        finish_job(self.db, self.hub, running["id"])
        self.assertEqual(await delete_domain("d", self.db, self.hub), {"success": True})
        self.assertIsNone(self.db.query_one("SELECT 1 FROM domains WHERE id = 'd'"))
        command = self.db.query_one("SELECT * FROM node_commands")
        self.assertEqual(command["node_id"], "n")
        self.assertEqual(loads_object(command["payload_json"])["domainNames"], ["example.com"])
        self.assertTrue(loads_object(command["payload_json"])["removedDomain"])

    async def test_node_delete_returns_404_on_repeat(self):
        from fastapi import HTTPException
        from app.routers.admin import delete_node

        await delete_node("n", self.db, self.hub)
        with self.assertRaises(HTTPException) as missing:
            await delete_node("n", self.db, self.hub)
        self.assertEqual(missing.exception.status_code, 404)

    async def test_concurrent_issue_requests_get_conflict(self):
        from fastapi import HTTPException
        from app.routers.admin import run_domain_action

        entered, finish = asyncio.Event(), asyncio.Event()

        async def delayed_issue(*args, **kwargs):
            entered.set()
            await finish.wait()
            return self.bundle

        request = SimpleNamespace(app=self.app)
        with patch("app.routers.admin.run_domain_script", side_effect=delayed_issue):
            first = asyncio.create_task(run_domain_action("d", "issue", request, self.db, self.hub))
            try:
                await asyncio.wait_for(entered.wait(), timeout=2)
                with self.assertRaises(HTTPException) as error:
                    await run_domain_action("d", "issue", request, self.db, self.hub)
                self.assertEqual(error.exception.status_code, 409)
            finally:
                finish.set()
                await first

    async def test_manual_operation_blocks_automatic_renewal(self):
        create_job(self.db, self.hub, 'issue', 'bulk')
        with patch('app.scheduler.run_domain_script', new_callable=AsyncMock) as run:
            await reconcile(self.app)
        run.assert_not_awaited()

    async def test_deployed_and_disabled_assignments_are_skipped(self):
        self.db.execute("UPDATE node_assignments SET desired_sha256 = 'same', deployed_sha256 = 'same', status = 'synced'")
        queue_deployments(self.app)
        self.db.execute("UPDATE domains SET enabled = 0")
        self.db.execute("UPDATE node_assignments SET desired_sha256 = 'new', status = 'pending'")
        queue_deployments(self.app)
        self.assertEqual(self.db.query_all('SELECT * FROM node_commands'), [])

    async def test_failed_deployment_retries_after_cooldown(self):
        self.db.execute("UPDATE node_assignments SET desired_sha256 = 'new'")
        queue_deployments(self.app)
        self.db.execute("UPDATE node_commands SET status = 'failed'")
        queue_deployments(self.app)
        self.assertEqual(len(self.db.query_all('SELECT * FROM node_commands')), 1)
        self.db.execute("UPDATE node_commands SET updated_at = ?", (to_iso(utc_now() - timedelta(minutes=6)),))
        queue_deployments(self.app)
        self.assertEqual(len(self.db.query_all('SELECT * FROM node_commands')), 2)

    async def test_job_duration_uses_utc(self):
        job = create_job(self.db, self.hub, 'renew', 'd')
        self.db.execute("UPDATE jobs SET started_at = ? WHERE id = ?", (to_iso(utc_now() - timedelta(seconds=5)), job['id']))
        result = finish_job(self.db, self.hub, job['id'])
        self.assertGreaterEqual(result['durationMs'], 5000)
        self.assertLess(result['durationMs'], 10000)

    async def test_saving_assignments_preserves_deployment(self):
        from app.routers.admin import update_node_assignments
        from app.schemas import AssignmentUpdate
        self.db.execute("UPDATE node_assignments SET deployed_sha256 = 'deployed', status = 'synced'")
        with patch('app.routers.admin._node_detail', return_value={}):
            await update_node_assignments('n', AssignmentUpdate(domainIds=['d', 'd']), SimpleNamespace(app=self.app), self.db, self.hub)
        row = self.db.query_one('SELECT * FROM node_assignments')
        self.assertEqual(row['id'], 'a')
        self.assertEqual(row['deployed_sha256'], 'deployed')

    async def test_invalid_assignment_update_is_atomic(self):
        from fastapi import HTTPException
        from app.routers.admin import update_node_assignments
        from app.schemas import AssignmentUpdate
        with self.assertRaises(HTTPException):
            await update_node_assignments('n', AssignmentUpdate(domainIds=['missing']), SimpleNamespace(app=self.app), self.db, self.hub)
        self.assertEqual(self.db.query_one('SELECT id FROM node_assignments')['id'], 'a')

    async def test_tls_report_and_legacy_report(self):
        from app.routers.node import report
        from app.schemas import NodeReport, NodeReportItem
        from app.serializers import public_assignment
        for verified in (True, False, None):
            item = NodeReportItem(domainId='d', status='error' if verified is False else 'synced',
                                  deployedSha256='deployed', tlsVerified=verified)
            await report(NodeReport(items=[item]), {'id': 'n', 'name': 'Node'}, self.db, self.hub)
            row = public_assignment(self.db.query_one('SELECT * FROM node_assignments'))
            self.assertIs(row['tlsVerified'], verified)
            self.assertEqual(bool(row['tlsCheckedAt']), verified is not None)

    async def test_old_node_report_does_not_mark_new_certificate_synced(self):
        from app.routers.node import report
        from app.schemas import NodeReport, NodeReportItem
        self.db.execute("UPDATE node_assignments SET desired_sha256 = 'new'")
        await report(NodeReport(items=[NodeReportItem(domainId='d', status='synced', deployedSha256='old')]),
                     {'id': 'n', 'name': 'Node'}, self.db, self.hub)
        self.assertEqual(self.db.query_one('SELECT status FROM node_assignments')['status'], 'pending')

    async def test_interrupted_job_does_not_block_renewal_forever(self):
        job = create_job(self.db, self.hub, 'renew', 'd')
        old = to_iso(utc_now() - timedelta(hours=2))
        self.db.execute('UPDATE jobs SET started_at = ?, updated_at = ? WHERE id = ?', (old, old, job['id']))
        with patch('app.scheduler.run_domain_script', new_callable=AsyncMock, return_value=self.bundle) as run:
            await reconcile(self.app)
        run.assert_awaited_once()
        self.assertEqual(self.db.query_one('SELECT status FROM jobs WHERE id = ?', (job['id'],))['status'], 'failed')

    async def test_explicit_deletion_is_not_immediately_undone(self):
        from app.routers.admin import _queue_node_command
        self.db.execute("UPDATE node_assignments SET desired_sha256 = 'new'")
        _queue_node_command(self.db, self.hub, 'n', 'delete_domains', ['d'])
        self.db.execute("UPDATE node_commands SET status = 'completed', completed_at = ?", (iso_now(),))
        queue_deployments(self.app)
        self.assertEqual(len(self.db.query_all('SELECT * FROM node_commands')), 1)

    def queue_command(self, command_type='sync_domains'):
        from app.routers.admin import _queue_node_command
        job = _queue_node_command(self.db, self.hub, 'n', command_type, ['d'])
        command = self.db.query_one('SELECT * FROM node_commands WHERE job_id = ?', (job['id'],))
        return job, command

    def age_command(self, command):
        self.db.execute('UPDATE node_commands SET created_at = ? WHERE id = ?',
                        (to_iso(utc_now() - timedelta(minutes=31)), command['id']))

    async def test_expired_node_command_is_failed_and_not_delivered(self):
        from app.routers.node import commands
        job, command = self.queue_command()
        self.age_command(command)
        result = await commands({'id': 'n'}, self.db, self.hub)
        self.assertEqual(result['commands'], [])
        self.assertEqual(self.db.query_one('SELECT status FROM node_commands')['status'], 'failed')
        row = self.db.query_one('SELECT * FROM jobs WHERE id = ?', (job['id'],))
        self.assertEqual(row['status'], 'failed')
        self.assertIsNotNone(row['ended_at'])
        self.assertIn('30 分钟', row['log_text'])
        self.assertIn('超时', row['error'])

    async def test_late_ack_does_not_overwrite_timeout(self):
        from app.routers.node import ack_command
        from app.schemas import NodeCommandAck
        job, command = self.queue_command()
        self.age_command(command)
        await ack_command(command['id'], NodeCommandAck(status='completed'),
                          {'id': 'n', 'name': 'Node'}, self.db, self.hub)
        self.assertEqual(self.db.query_one('SELECT status FROM node_commands')['status'], 'failed')
        self.assertEqual(self.db.query_one('SELECT status FROM jobs WHERE id = ?', (job['id'],))['status'], 'failed')

    async def test_recent_offline_command_keeps_waiting(self):
        job, command = self.queue_command()
        recover_stale_jobs(self.db, self.hub)
        self.assertEqual(self.db.query_one('SELECT status FROM node_commands')['status'], 'pending')
        self.assertEqual(self.db.query_one('SELECT status FROM jobs WHERE id = ?', (job['id'],))['status'], 'running')

    async def test_on_time_ack_still_completes_normally(self):
        from app.routers.node import ack_command
        from app.schemas import NodeCommandAck
        job, command = self.queue_command()
        with patch('app.routers.node._notify_node_command_result', new_callable=AsyncMock):
            await ack_command(command['id'], NodeCommandAck(status='completed', summary='done'),
                              {'id': 'n', 'name': 'Node'}, self.db, self.hub)
        self.assertEqual(self.db.query_one('SELECT status FROM node_commands')['status'], 'completed')
        self.assertEqual(self.db.query_one('SELECT status FROM jobs WHERE id = ?', (job['id'],))['status'], 'success')

    async def test_missing_command_closes_old_deployment(self):
        job = create_job(self.db, self.hub, 'deploy', 'n')
        self.db.execute('UPDATE jobs SET started_at = ? WHERE id = ?',
                        (to_iso(utc_now() - timedelta(days=60)), job['id']))
        recover_stale_jobs(self.db, self.hub)
        self.assertEqual(self.db.query_one('SELECT status FROM jobs')['status'], 'failed')
        self.assertIn('已丢失', self.db.query_one('SELECT error FROM jobs')['error'])

    async def test_terminal_command_repairs_unfinished_job(self):
        for command_status, expected in [('completed', 'success'), ('failed', 'failed')]:
            with self.subTest(command_status=command_status):
                job, command = self.queue_command()
                self.db.execute('UPDATE node_commands SET status = ?, last_error = ? WHERE id = ?',
                                (command_status, 'node failure' if expected == 'failed' else None, command['id']))
                recover_stale_jobs(self.db, self.hub)
                self.assertEqual(self.db.query_one('SELECT status FROM jobs WHERE id = ?', (job['id'],))['status'], expected)

    async def test_delete_and_upgrade_commands_also_expire(self):
        for job_type, command_type in [('delete', 'delete_domains'), ('upgrade', 'upgrade_agent')]:
            with self.subTest(job_type=job_type):
                job, command = self.queue_command('delete_domains')
                self.db.execute('UPDATE jobs SET type = ? WHERE id = ?', (job_type, job['id']))
                self.db.execute('UPDATE node_commands SET type = ? WHERE id = ?', (command_type, command['id']))
                self.age_command(command)
                recover_stale_jobs(self.db, self.hub)
                self.assertEqual(self.db.query_one('SELECT status FROM jobs WHERE id = ?', (job['id'],))['status'], 'failed')

    async def test_recent_log_does_not_extend_node_deadline(self):
        job, command = self.queue_command()
        self.age_command(command)
        self.db.execute('UPDATE jobs SET updated_at = ? WHERE id = ?', (iso_now(), job['id']))
        recover_stale_jobs(self.db, self.hub)
        self.assertEqual(self.db.query_one('SELECT status FROM jobs WHERE id = ?', (job['id'],))['status'], 'failed')

    async def test_finishing_is_idempotent(self):
        job = create_job(self.db, self.hub, 'deploy', 'n')
        finish_job(self.db, self.hub, job['id'], 'failed', 'timeout')
        before = self.db.query_one('SELECT * FROM jobs WHERE id = ?', (job['id'],))
        finish_job(self.db, self.hub, job['id'], 'success')
        self.assertEqual(self.db.query_one('SELECT * FROM jobs WHERE id = ?', (job['id'],)), before)

    async def test_watchdog_runs_while_renewal_is_busy(self):
        self.app.state.config = SimpleNamespace(db_path=self.db.path, event_retention_days=14, job_retention_days=30,
                                                node_heartbeat_interval_seconds=150, node_offline_missed_heartbeats=5)
        job, command = self.queue_command()
        renewal_started = asyncio.Event()
        real_sleep = asyncio.sleep
        ticks = 0

        async def busy_renewal(app):
            renewal_started.set()
            await asyncio.Event().wait()

        async def advance_tick(seconds):
            nonlocal ticks
            ticks += 1
            if ticks == 1:
                await real_sleep(0)
                self.assertTrue(renewal_started.is_set())
                self.age_command(command)
            else:
                raise asyncio.CancelledError

        with patch('app.scheduler.reconcile', side_effect=busy_renewal), patch('app.scheduler.asyncio.sleep', side_effect=advance_tick):
            with self.assertRaises(asyncio.CancelledError):
                await run_scheduler(self.app)
        self.assertEqual(self.db.query_one('SELECT status FROM jobs WHERE id = ?', (job['id'],))['status'], 'failed')


class ConfigTests(unittest.TestCase):
    def test_signing_key_must_be_configured(self):
        from app.config import load_config

        for value in ("", "change-me-before-production", "change-me-before-production-padded", "x" * 31):
            with self.subTest(value=value), patch.dict("os.environ", {"SSL_SYNC_SECRET_KEY": value}):
                with self.assertRaisesRegex(ValueError, "SSL_SYNC_SECRET_KEY"):
                    load_config()
        with patch.dict("os.environ", {"SSL_SYNC_SECRET_KEY": "f" * 64}):
            self.assertEqual(load_config().secret_key, "f" * 64)


class InputValidationTests(unittest.TestCase):
    def test_domain_is_normalized_and_unsafe_names_are_rejected(self):
        from pydantic import ValidationError
        from app.schemas import BackupDomain, DomainCreate, DomainPatch

        self.assertEqual(DomainCreate(domain=".Example.COM.", dnsChannelId="c").domain, "example.com")
        for model in (DomainCreate, DomainPatch, BackupDomain):
            with self.subTest(model=model), self.assertRaises(ValidationError) as caught:
                model(domain="../../etc/example.com", id="d", dnsChannelId="c", createdAt="", updatedAt="")
            self.assertIn("domain", [error["loc"][0] for error in caught.exception.errors()])

    def test_invalid_dns_plugin_and_reserved_keys_are_rejected(self):
        from pydantic import ValidationError
        from app.schemas import BackupDnsChannel, DnsChannelCreate, DnsChannelPatch

        for model in (DnsChannelCreate, DnsChannelPatch, BackupDnsChannel):
            for key in ("X;Y", "PATH", "BASH_ENV", "WEBDAV_AUTH", "TG_BOT_TOKEN", "DOMAINS"):
                with self.subTest(model=model, key=key), self.assertRaises(ValidationError) as caught:
                    model(id="c", name="DNS", provider="dns_cf", credentials={key: "secret"}, createdAt="", updatedAt="")
                self.assertIn("credentials", [error["loc"][0] for error in caught.exception.errors()])
        with self.assertRaises(ValidationError):
            DnsChannelCreate(name="DNS", provider="../dns_cf")
