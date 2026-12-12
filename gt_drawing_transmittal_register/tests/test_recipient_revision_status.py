from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common_matrix import MatrixCase
from ..models.recipient_status import DETAIL, FOLLOW, HISTORY, STATUS, WIZ


@tagged('post_install', '-at_install', 'drawing_phase4')
class TestRecipientStatus(MatrixCase):
    def test_p4_401_406_420_422_controlled_pointer(self):
        s = self.positions()
        self.assertEqual(s.current_revision_id, self.r1)
        later = self.revision(self.d1, revision_code='001')
        self.assertEqual(s.current_revision_id, self.r1)
        with self.assertRaises(ValidationError):
            later.with_user(self.manager).action_publish()
        self.assertTrue(s.missing_distribution)
        self.approved(later)
        self.assertEqual(s.current_revision_id, self.r1)
        later.with_user(self.manager).action_publish()
        self.assertEqual(s.current_revision_id, later)
        self.assertGreater(s.current_revision_sequence, self.r1.revision_sequence)
        unpublished = self.positions(self.drawing(drawing_number='DRAFT'))
        self.assertEqual(unpublished.distribution_status, 'unpublished')
        self.assertFalse(unpublished.redistribution_required)

    def test_p4_432_438_442_delivery_partial_retry(self):
        h = self.issued()
        s = self.positions()
        h.action_send_transmittal()
        self.assertEqual(s.current_revision_delivery_status, 'queued')
        self.transport(h.delivery_ids.sudo().mail_id, 'connect')
        self.assertTrue(s.delivery_followup_required)
        self.assertTrue(self.open_items('delivery').activity_id)
        self.assertEqual(s.distribution_status, 'failed')
        self.assertFalse(s.redistribution_required)
        self.assertFalse(self.preview().assignment_count)
        h.action_retry_failed_delivery()
        self.assertTrue(s.delivery_followup_required)
        self.transport(h.recipient_ids.latest_attempt_id.sudo().mail_id)
        self.assertFalse(s.delivery_followup_required)
        self.assertEqual(s.current_revision_delivery_status, 'sent')
        self.assertEqual(s.latest_delivery_revision_id, self.r1)
        self.assertEqual(len(h.delivery_ids), 2)
        self.portal_ack(h.assignment_ids.filtered(lambda a: a.drawing_id == self.d1))
        self.assertTrue(s.current_revision_acknowledged)
        self.assertEqual(h.acknowledgement_status, 'partial')
        self.assertTrue(self.positions(self.d2).pending_acknowledgement)
        self.next_published()
        self.assertFalse(s.current_revision_acknowledged)
        self.assertEqual(s.latest_acknowledged_revision_id, self.r1)

    def test_p4_435_unknown_and_mixed_failure(self):
        h = self.issued()
        h.action_send_transmittal()
        h.delivery_ids.sudo().mail_id.unlink()
        self.assertEqual(self.positions().current_revision_delivery_status, 'unknown')
        self.assertFalse(self.positions().latest_delivery_revision_id)
        self.next_published()
        s = self.positions(self.d2)
        self.assertIn('Mixed issue', s.exception_reason)
        self.wizard(h, mode='delivery').action_confirm()
        self.assertEqual(s.current_revision_delivery_status, 'manual')
        self.assertFalse(s.delivery_followup_required)

    def test_p4_cancelled_failure_with_independent_unsent_issue(self):
        failed = self.issued(drawings=self.d1)
        failed.action_send_transmittal()
        self.transport(failed.delivery_ids.sudo().mail_id, 'connect')
        item = self.open_items('delivery')
        self.assertEqual(item.assignment_id, failed.assignment_ids)
        independent = self.issued(drawings=self.d1)
        self.assertTrue(self.positions().delivery_followup_required)
        self.cancel(failed)
        self.assertEqual(item.state, 'resolved')
        self.assertEqual(item.resolution_reason, 'Issue cancelled')
        self.assertFalse(independent.delivery_ids)
        self.assertFalse(self.positions().latest_delivery_revision_id)
        self.assertEqual(self.positions().current_revision_delivery_status, 'none')

    def test_p4_draft_order_is_not_issue_order(self):
        first_draft = self.transmittal(self.d1)
        second_draft = self.transmittal(self.d1)
        with self.assertRaises(AccessError):
            first_draft.assignment_ids.with_context(_internal=True).write({'issue_order': 99})
        now = fields.Datetime.now()
        with patch.object(fields.Datetime, 'now', return_value=now):
            self.issue(second_draft)
            self.issue(first_draft)
        self.assertEqual(self.positions().last_issued_assignment_id, first_draft.assignment_ids)
        self.assertEqual(self.positions().latest_effective_assignment_id, first_draft.assignment_ids)
        self.cancel(first_draft)
        self.assertEqual(self.positions().latest_effective_assignment_id, second_draft.assignment_ids)

    def test_p4_independent_delivery_success_and_withdrawal(self):
        failed = self.issued(drawings=self.d1)
        failed.action_send_transmittal()
        self.transport(failed.delivery_ids.sudo().mail_id, 'connect')
        independent = self.issued(drawings=self.d1)
        self.wizard(independent, mode='delivery').action_confirm()
        self.assertFalse(self.open_items('delivery'))
        self.assertEqual(self.positions().current_revision_delivery_status, 'manual')
        self.cancel(independent)
        self.assertEqual(self.positions().current_revision_delivery_status, 'failed')
        self.assertEqual(self.open_items('delivery').assignment_id, failed.assignment_ids)
        self.assertFalse(self.positions().redistribution_required)
        self.assertEqual(self.positions().latest_delivery_event_id, independent.delivery_ids)

    def test_p4_439_442_repeated_issues(self):
        h = self.issue()
        s = self.positions()
        self.assertFalse(s.current_revision_acknowledged or s.acknowledgement_required)
        first = self.issued()
        self.portal_ack(first.assignment_ids)
        second = self.issued()
        self.assertTrue(s.current_revision_acknowledged and s.pending_acknowledgement)
        self.assertEqual((first.pending_count, second.pending_count), (0, 2))
        self.cancel(first)
        self.assertFalse(s.current_revision_acknowledged)
        self.assertTrue(s.latest_acknowledgement_id)
        self.assertEqual(s.latest_effective_assignment_id.transmittal_id, second)
        self.assertTrue(s.current_revision_issued)
        self.assertFalse(h.acknowledgement_ids)
