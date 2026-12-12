"""Separate committed PostgreSQL transactions with whole-transaction retries."""
from datetime import timedelta

from odoo import api, Command, fields, SUPERUSER_ID
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from . import test_transmittal_concurrency as earlier
from .common import PDF
from .common_communication import WIZ as RECEIPT
from ..models.recipient_status import DETAIL, DRAWING, FOLLOW, HEADER, REVISION, STATUS, WIZ


@tagged('post_install', '-at_install', 'drawing_phase4')
class TestDistributionConcurrency(TransactionCase):
    race = earlier.TestTransmittalConcurrency.race

    def initialize(self, issue=False, missing=False):
        self.f = earlier.TestTransmittalConcurrency.fixture(self)
        with self.env.registry.cursor() as cr:
            env = self.environment(cr)
            h = self.header(env)
            self.f['dist'] = h.recipient_ids.distribution_id.id
            if issue:
                date = fields.Date.today() - timedelta(days=1)
                h.write(dict(issue_date=date, acknowledgement_required=True, acknowledgement_due_date=date))
                h.action_issue()
            else:
                h.assignment_ids.unlink()
                self.f['wizard'] = [self.drawing(env).action_prepare_redistribution()['res_id'] for i in range(2)]
            if missing:
                env.flush_all()
                cr.execute('DELETE FROM gt_drawing_recipient_status WHERE drawing_id=%s', [self.f['drawing']])
            cr.commit()

    def environment(self, cr):
        return api.Environment(cr, self.f['uid'], {'allowed_company_ids': [self.f['company']]})

    def header(self, env):
        return env[HEADER].browse(self.f['ids'][0])

    def drawing(self, env):
        return env[DRAWING].browse(self.f['drawing'])

    def positions(self, env):
        return env[STATUS].search([('drawing_id', '=', self.f['drawing'])])

    def refresh(self, env):
        env[STATUS]._refresh(self.drawing(env))
        return 'refreshed'

    def prepare(self, env, index=0):
        result = env[WIZ].browse(self.f['wizard'][index]).action_create_redistribution()
        return result['res_id']

    def test_p4_507_concurrent_rebuild(self):
        self.initialize(missing=True)
        self.assertEqual(self.race(self.f, [self.refresh, self.refresh]), ['refreshed'] * 2)
        with self.env.registry.cursor() as cr:
            self.assertEqual(len(self.positions(self.environment(cr))), 1)

    def test_p4_508_concurrent_preview(self):
        self.initialize()
        results = self.race(self.f, [self.prepare, lambda env: self.prepare(env, 1)])
        self.assertEqual(results.count('ValidationError'), 1, results)
        with self.env.registry.cursor() as cr:
            env = self.environment(cr)
            self.assertEqual(env[DETAIL].search_count([('reserved', '=', True)]), 1)
            self.assertIn(self.positions(env).prepared_draft_id.id, results)

    def test_p4_509_publication(self):
        self.initialize()
        def publish(env):
            return env[REVISION].browse(self.f['new']).action_publish()
        result, published = self.race(self.f, [self.prepare, publish])
        self.assertTrue(published)
        with self.env.registry.cursor() as cr:
            env = self.environment(cr)
            self.assertEqual(self.positions(env).current_revision_id.id, self.f['new'])
            if result != 'ValidationError':
                self.assertTrue(env[HEADER].browse(result).line_ids.stale)
            self.assertFalse(self.positions(env).prepared_draft_id)

    def test_p4_510_independent_issue(self):
        self.initialize()
        def issue(env):
            h = self.header(env)
            h.action_prepare_recipients()
            h.action_review_revisions()
            return h.action_issue()
        result, issued = self.race(self.f, [self.prepare, issue])
        self.assertIs(issued, True)
        with self.env.registry.cursor() as cr:
            env = self.environment(cr)
            self.assertTrue(self.positions(env).current_revision_issued)
            if result != 'ValidationError':
                draft = env[HEADER].browse(result)
                draft.action_review_revisions()
                from odoo.exceptions import ValidationError
                with self.assertRaises(ValidationError):
                    draft.action_issue()

    def test_p4_511_cancel(self):
        self.initialize(issue=True)
        def cancel(env):
            self.header(env)._cancel('Independent cancellation')
            return 'cancelled'
        self.assertEqual(self.race(self.f, [self.refresh, cancel]), ['refreshed', 'cancelled'])
        with self.env.registry.cursor() as cr:
            self.assertEqual(self.positions(self.environment(cr)).distribution_status, 'cancelled')

    def test_p4_512_receipt(self):
        self.initialize(issue=True)
        # Remove the activity only. Reconciliation may recreate it before the receipt.
        with self.env.registry.cursor() as cr:
            self.positions(self.environment(cr)).followup_ids.sudo().activity_id.unlink()
            cr.commit()
        def acknowledge(env):
            h = self.header(env)
            env[RECEIPT].create(dict(transmittal_id=h.id, transmittal_recipient_id=h.recipient_ids.id,
                assignment_ids=[Command.set(h.assignment_ids.ids)], acknowledgement_date=fields.Date.today(),
                evidence_file=PDF, evidence_file_name='signed.pdf')).action_confirm()
            return 'ack'
        self.assertEqual(self.race(self.f, [self.refresh, acknowledge]), ['refreshed', 'ack'])
        with self.env.registry.cursor() as cr:
            env = self.environment(cr)
            self.assertTrue(self.positions(env).current_revision_acknowledged)
            self.assertFalse(env[FOLLOW].search([('state', '=', 'open')]))

    def test_p4_513_deactivation(self):
        self.initialize()
        def archive(env):
            return env['gt.drawing.distribution'].browse(self.f['dist']).write({'active': False})
        result, changed = self.race(self.f, [self.prepare, archive])
        self.assertIs(changed, True)
        with self.env.registry.cursor() as cr:
            env = self.environment(cr)
            self.assertFalse(self.positions(env))
            if result != 'ValidationError':
                self.assertEqual(env[HEADER].browse(result).state, 'draft')

    def test_p4_514_scheduled_interactive(self):
        self.initialize(issue=True)
        def scheduled(env):
            return env[STATUS].sudo()._reconcile_batch(self.drawing(env))
        self.assertEqual(self.race(self.f, [self.refresh, scheduled]), ['refreshed', []])
        with self.env.registry.cursor() as cr:
            env = self.environment(cr)
            items = env[FOLLOW].search([('state', '=', 'open')])
            self.assertEqual(len(items), 1)
            self.assertTrue(items.activity_id.active)
            self.assertTrue(self.positions(env).overdue_acknowledgement)

