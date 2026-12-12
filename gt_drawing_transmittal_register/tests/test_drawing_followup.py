from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common_matrix import MatrixCase
from ..models.recipient_status import DETAIL, FOLLOW, HISTORY, STATUS, WIZ


@tagged('post_install', '-at_install', 'drawing_phase4')
class TestDrawingFollowup(MatrixCase):
    def test_p4_469_475_479_482_483_reminders(self):
        missing = self.open_items('missing')
        self.assertEqual(missing.activity_id.user_id, self.controller)
        deadline = missing.activity_id.date_deadline
        original = missing.activity_id
        self.positions().action_refresh_status()
        self.assertEqual(missing.activity_id, original)
        original.action_done()
        self.assertFalse(original.active)
        self.assertEqual(missing.state, 'open')
        self.positions().action_refresh_status()
        self.assertNotEqual(missing.activity_id, original)
        self.assertEqual(missing.activity_id.date_deadline, deadline)
        self.assertTrue(missing.activity_id.active)
        self.issue()
        self.assertEqual(missing.state, 'resolved')
        self.next_published()
        old = self.open_items('outdated')
        self.assertTrue(old.activity_id)
        self.dist.active = False
        self.assertEqual(old.state, 'resolved')
        self.assertIn('no longer', old.resolution_reason)
        self.assertTrue(self.positions().historical_exposure)

    def test_p4_475_478_owner_fallback(self):
        self.dist.responsible_user_id = self.outsider
        self.assertEqual(self.open_items().responsible_user_id, self.controller)
        self.d1.responsible_user_id = self.viewer
        self.p1.user_id = False
        self.assertFalse(self.open_items().responsible_user_id)
        self.assertFalse(self.open_items().activity_id)
        self.dist.responsible_user_id = self.manager
        self.assertEqual(self.open_items().activity_id.user_id, self.manager)
        self.manager.active = False
        self.assertFalse(self.open_items().responsible_user_id)
        self.assertFalse(self.open_items().activity_id)

    def test_p4_472_480_481_487_488_exact_overdue(self):
        first, second = self.issued(drawings=self.d1), self.issued(drawings=self.d1)
        s = self.positions()
        self.assertFalse(s.overdue_acknowledgement)
        with patch('odoo.addons.gt_drawing_transmittal_register.models.recipient_status.today',
                   return_value=self.today + timedelta(days=1)):
            s.action_refresh_status()
            self.assertTrue(s.overdue_acknowledgement)
            self.assertEqual(s.days_overdue, 1)
            overdue = self.open_items('overdue')
            self.assertEqual(len(overdue.activity_id), 2)
            self.assertEqual(set(overdue.activity_id.mapped('date_deadline')), {self.today})
            self.portal_ack(first.assignment_ids)
            self.assertEqual(self.open_items('overdue').assignment_id, second.assignment_ids)
            self.assertTrue(s.pending_acknowledgement and s.current_revision_acknowledged)
            self.next_published()
            self.assertFalse(s.current_revision_acknowledged)
            self.assertTrue(self.open_items('overdue'))
            self.cancel(second)
            self.assertFalse(self.open_items('overdue'))
            self.assertTrue(all(item.state == 'resolved' for item in overdue))
