from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common_matrix import MatrixCase
from ..models.recipient_status import DETAIL, FOLLOW, HISTORY, STATUS, WIZ


@tagged('post_install', '-at_install', 'drawing_phase4')
class TestOutdatedDistribution(MatrixCase):
    def test_p4_414_419_421_425_formal_exposure(self):
        h = self.issued()
        self.portal_ack(h.assignment_ids)
        s = self.positions()
        self.next_published()
        self.assertTrue(s.outdated_exposure and s.redistribution_required)
        self.assertEqual(s.last_issued_revision_id, self.r1)
        self.assertFalse(s.current_revision_acknowledged)
        second = self.issued()
        self.assertFalse(s.outdated_exposure or s.redistribution_required)
        self.assertTrue(s.acknowledgement_followup_required)
        third = self.issued()
        self.cancel(third)
        self.assertEqual(s.last_issued_assignment_id.transmittal_id, third)
        self.assertEqual(s.latest_effective_assignment_id.transmittal_id, second)
        self.assertTrue(s.current_revision_issued)
        self.cancel(second)
        self.assertFalse(s.current_revision_issued)
        self.assertEqual(s.distribution_status, 'cancelled')
        self.assertTrue(s.outdated_exposure and s.redistribution_required)
        self.assertEqual(s.latest_effective_issued_revision_id, self.r1)
        self.dist.active = False
        self.assertTrue(s.historical_exposure and s.outdated_exposure)
        self.assertEqual(s.distribution_status, 'historical')
        self.assertFalse(s.redistribution_required)
        self.assertFalse(self.preview().assignment_count)
        self.dist.active = True
        self.assertTrue(s.redistribution_required)
        self.client.active = False
        self.contact.active = False
        self.assertFalse(s.is_required_recipient)
        self.assertTrue(s.last_issued_assignment_id)
        self.contact.active = True
        self.p1.active = False
        self.assertFalse(s.is_required_recipient)
        self.p1.active = True
        self.assertTrue(s.is_required_recipient)
        self.d1.with_user(self.manager).active = False
        self.assertFalse(s.is_required_recipient)

