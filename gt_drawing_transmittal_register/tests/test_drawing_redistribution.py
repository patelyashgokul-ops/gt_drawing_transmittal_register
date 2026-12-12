from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common_matrix import MatrixCase
from ..models.recipient_status import DETAIL, FOLLOW, HISTORY, STATUS, WIZ


@tagged('post_install', '-at_install', 'drawing_phase4')
class TestRedistribution(MatrixCase):
    def test_p4_443_459_exact_review(self):
        old = self.issued(drawings=self.d1)
        receipt = self.portal_ack(old.assignment_ids)
        new = self.next_published()
        other = self.env['res.partner'].create({'name': 'Roof only'})
        self.distribution(partner_id=other.id, distribution_scope='drawings', drawing_ids=[Command.set(self.d2.ids)])
        w = self.preview(self.d1 | self.d2)
        self.assertEqual((w.drawing_count, w.recipient_count, w.assignment_count), (2, 2, 3))
        line = w.line_ids.filtered(lambda l: l.drawing_id == self.d1)
        self.assertEqual((line.previous_revision_id, line.target_revision_id), (self.r1, new))
        draft = self.generate(w)
        self.assertEqual(draft.state, 'draft')
        self.assertEqual({(a.drawing_id.id, a.partner_id.id) for a in draft.assignment_ids},
            {(self.d1.id, self.contact.id), (self.d2.id, self.contact.id), (self.d2.id, other.id)})
        history = self.origin(draft)
        self.assertEqual(history.state, 'prepared')
        self.assertEqual(history.line_ids.generated_assignment_id, draft.assignment_ids)
        self.assertTrue(self.positions().redistribution_required)
        self.issue(draft)
        self.assertEqual(history.state, 'issued')
        self.assertTrue(self.positions().current_revision_issued)
        self.assertFalse(self.positions().current_revision_acknowledged)
        self.assertEqual(self.positions().latest_acknowledgement_id, receipt)
        self.assertEqual(old.assignment_ids.revision_id, self.r1)
        self.assertFalse(self.preview().assignment_count)

    def test_p4_460_461_468_stale_refresh(self):
        w = self.preview()
        new = self.next_published()
        with self.assertRaises(ValidationError):
            self.generate(w)
        draft = self.generate()
        draft.action_review_revisions()
        later = self.published(self.revision(self.d1, revision_code='C'))
        with self.assertRaises(ValidationError):
            draft.action_issue()
        draft.action_refresh_revisions()
        history = self.origin(draft)
        self.assertEqual(history.line_ids.filtered('reserved').target_revision_id, later)
        self.assertEqual(history.line_ids.filtered(lambda l: not l.reserved).target_revision_id, new)
        self.assertTrue(draft.review_required)
        self.issue(draft)
        self.assertFalse(history.line_ids.filtered('reserved'))

    def test_p4_462_464_466_467_repeat_cancel_remove(self):
        w = self.preview()
        h = self.generate(w)
        with self.assertRaises(ValidationError):
            self.generate(w)
        self.assertEqual(self.preview().line_ids.existing_draft_id, h)
        self.cancel(h)
        self.assertEqual(self.origin(h).state, 'cancelled')
        manual = self.transmittal(self.d1)
        self.assertFalse(self.preview().assignment_count)
        manual.unlink()
        for child in ('line_ids', 'recipient_ids', 'assignment_ids'):
            draft = self.generate()
            draft[child].unlink()
            self.assertFalse(self.origin(draft).line_ids.reserved)
            self.assertTrue(self.preview().assignment_count)
        draft = self.generate()
        history = self.origin(draft)
        draft.unlink()
        self.assertEqual(history.state, 'cancelled')
        self.assertTrue(history.line_ids.target_revision_id)
        draft = self.issue(self.generate())
        self.cancel(draft)
        self.assertEqual(self.origin(draft).line_ids.generated_assignment_id, draft.assignment_ids)
        self.assertTrue(self.positions().redistribution_required)

    def test_p4_465_independent_coverage(self):
        h = self.generate()
        self.issue(self.transmittal(self.d1))
        h.action_review_revisions()
        with self.assertRaises(ValidationError):
            h.action_issue()
        self.assertTrue(self.positions().current_revision_issued)

    def test_p4_447_448_506_eligibility_changes(self):
        w = self.preview()
        self.dist.active = False
        with self.assertRaises(ValidationError):
            self.generate(w)
        self.dist.active = True
        w = self.preview()
        self.dist.effective_to = self.today - timedelta(days=1)
        with self.assertRaises(ValidationError):
            self.generate(w)
        self.assertFalse(self.positions())
