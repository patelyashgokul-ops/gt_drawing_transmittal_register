from odoo import api, Command, fields, SUPERUSER_ID
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from unittest.mock import patch
from . import test_transmittal_concurrency as phase2
from .common import PDF
from .common_communication import WIZ, EVENT

HEADER = 'gt.drawing.transmittal'


@tagged('post_install', '-at_install', 'drawing_phase3')
class TestCommunicationConcurrency(TransactionCase):
    race = phase2.TestTransmittalConcurrency.race

    def setUp(self):
        super().setUp()
        self.f = phase2.TestTransmittalConcurrency.fixture(self)
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            h = self.header(env)
            h.company_id.email = 'office@example.test'
            partner = h.recipient_ids.partner_id
            partner.email = 'race%s@example.test' % partner.id
            self.f['portal'] = env['res.users'].with_context(no_reset_password=True).create({
                'name': partner.name, 'partner_id': partner.id, 'login': partner.email, 'email': partner.email,
                'company_id': h.company_id.id, 'company_ids': [Command.set(h.company_id.ids)],
                'group_ids': [Command.set([env.ref('base.group_portal').id])]}).id
            h = self.header(api.Environment(cr, self.f['uid'], {'allowed_company_ids': h.company_id.ids}))
            h.write({'acknowledgement_required': True, 'acknowledgement_due_date': fields.Date.today()})
            h.action_issue()
            cr.commit()

    def header(self, env):
        return env[HEADER].browse(self.f['ids'][0])

    def receipt(self, env):
        h = self.header(env).with_user(self.f['portal']).sudo()
        return len(h.assignment_ids._acknowledge(h.recipient_ids))

    def queue(self, env):
        self.header(env).action_send_transmittal()
        return 'queued'

    def cancel(self, env):
        self.header(env)._cancel('Race cancellation')
        return 'cancelled'

    def test_t394_concurrent_portal(self):
        self.assertEqual(sorted(self.race(self.f, [self.receipt, self.receipt])), [0, 1])

    def test_t395_concurrent_manual(self):
        def manual(env):
            h = self.header(env)
            env[WIZ].create({'transmittal_id': h.id, 'transmittal_recipient_id': h.recipient_ids.id,
                'assignment_ids': [Command.set(h.assignment_ids.ids)], 'acknowledgement_date': fields.Date.today(),
                'evidence_file': PDF, 'evidence_file_name': 'signed.pdf'}).action_confirm()
            return 1
        outcomes = self.race(self.f, [manual, self.receipt])
        self.assertIn(outcomes, ([1, 0], ['ValidationError', 1]))
        with self.env.registry.cursor() as cr:
            self.assertEqual(len(self.header(api.Environment(cr, SUPERUSER_ID, {})).acknowledgement_ids), 1)

    def test_t396_concurrent_send(self):
        self.assertEqual(self.race(self.f, [self.queue, self.queue]), ['queued', 'queued'])
        with self.env.registry.cursor() as cr:
            h = self.header(api.Environment(cr, SUPERUSER_ID, {}))
            self.assertEqual(len(h.delivery_ids), 1)
            self.assertEqual(h.delivery_ids.mail_id.state, 'outgoing')
            h._cancel('End test queue')
            cr.commit()

    def test_t397_concurrent_cancel_send(self):
        outcome, cancelled = self.race(self.f, [self.queue, self.cancel])
        self.assertEqual(cancelled, 'cancelled')
        self.assertIn(outcome, ['queued', 'ValidationError'])
        with self.env.registry.cursor() as cr:
            h = self.header(api.Environment(cr, SUPERUSER_ID, {}))
            self.assertEqual(h.state, 'cancelled')
            self.assertEqual(h.delivery_ids.mapped('event_type'), ['cancelled'] if outcome == 'queued' else [])

    def test_concurrent_retry(self):
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, self.f['uid'], {'allowed_company_ids': [self.f['company']]})
            self.queue(env)
            h = self.header(env)
            with patch.object(type(env['ir.mail_server']), '_connect__', side_effect=OSError('No connection')):
                h.delivery_ids.sudo().mail_id.send()
            self.assertEqual(h.delivery_ids.event_type, 'failed')
            cr.commit()

        def retry(env):
            self.header(env).action_retry_failed_delivery()
            return 'checked'

        self.assertEqual(self.race(self.f, [retry, retry]), ['checked', 'checked'])
        with self.env.registry.cursor() as cr:
            h = self.header(api.Environment(cr, SUPERUSER_ID, {}))
            self.assertEqual(h.delivery_ids.sorted('attempt_number').mapped('event_type'), ['failed', 'queued'])
            h._cancel('End retry test')
            cr.commit()

    def test_t398_concurrent_cancel_ack(self):
        outcome, cancelled = self.race(self.f, [self.receipt, self.cancel])
        self.assertEqual(cancelled, 'cancelled')
        self.assertIn(outcome, [1, 'ValidationError'])
        with self.env.registry.cursor() as cr:
            h = self.header(api.Environment(cr, SUPERUSER_ID, {}))
            self.assertEqual(h.acknowledgement_count, int(outcome == 1))
            self.assertEqual(h.pending_count, 0)

    def test_t399_concurrent_publication_download(self):
        def publish(env):
            env['gt.drawing.revision'].browse(self.f['new']).action_publish()
            return 'published'
        def download(env):
            h = self.header(env).with_user(self.f['portal']).sudo()
            row = h.assignment_ids
            row._authorize(h.recipient_ids, portal=True)
            if row.historical_revision:
                return 'blocked'
            row.revision_id._check_integrity()
            row.env[EVENT]._record(h.recipient_ids, row, 'download')
            return 'authorized'
        outcome, published = self.race(self.f, [download, publish])
        self.assertEqual(published, 'published')
        self.assertIn(outcome, ('authorized', 'blocked'))
        with self.env.registry.cursor() as cr:
            h = self.header(api.Environment(cr, SUPERUSER_ID, {}))
            self.assertTrue(h.assignment_ids.historical_revision)
            self.assertEqual(len(h.delivery_ids), int(outcome == 'authorized'))
