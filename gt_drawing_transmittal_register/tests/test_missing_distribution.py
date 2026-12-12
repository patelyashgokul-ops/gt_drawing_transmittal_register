from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common_matrix import MatrixCase
from ..models.recipient_status import DETAIL, FOLLOW, HISTORY, STATUS, WIZ


@tagged('post_install', '-at_install', 'drawing_phase4')
class TestMissingDistribution(MatrixCase):
    def test_p4_407_415_scope_dates_and_discipline(self):
        all_rows = self.d1 | self.d2
        self.assertEqual(len(self.positions(all_rows)), 2)
        self.dist.write(dict(distribution_scope='disciplines', discipline_ids=[Command.set(self.discipline.ids)]))
        self.assertEqual(len(self.positions(all_rows)), 2)
        self.d2.discipline_id = False
        self.assertEqual(self.positions(all_rows).drawing_id, self.d1)
        self.dist.write(dict(distribution_scope='drawings', drawing_ids=[Command.set(self.d2.ids)]))
        self.assertEqual(self.positions(all_rows).drawing_id, self.d2)
        self.dist.effective_from = self.today + timedelta(days=1)
        self.assertFalse(self.positions(all_rows))
        self.dist.write(dict(effective_from=False, effective_to=self.today - timedelta(days=1)))
        self.assertFalse(self.positions(all_rows))
        self.dist.write(dict(effective_to=self.today))
        self.assertTrue(self.positions(self.d2).missing_distribution)
        self.dist.active = False
        self.assertFalse(self.positions(all_rows))

    def test_p4_426_431_new_subcontractor(self):
        self.issue()
        partner = self.env['res.partner'].create({'name': 'New subcontractor'})
        self.distribution(partner_id=partner.id)
        gap = self.positions().filtered('missing_distribution')
        self.assertEqual(gap.partner_id, partner)
        h = self.transmittal()
        self.assertTrue(gap.missing_distribution)
        self.cancel(h)
        self.assertFalse(gap.historical_exposure or gap.last_issued_assignment_id)
        preview = self.model_as(WIZ).browse(gap.action_prepare_initial()['res_id'])
        self.assertEqual(preview.line_ids.exception_type, 'missing')
        self.issue(self.generate(preview))
        self.assertFalse(gap.missing_distribution)
        self.assertTrue(gap.current_revision_issued)
        self.assertEqual(self.d1.missing_count, 0)
