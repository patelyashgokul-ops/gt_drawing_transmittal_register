from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common_matrix import MatrixCase
from ..models.recipient_status import DETAIL, FOLLOW, HISTORY, STATUS, WIZ


@tagged('post_install', '-at_install', 'drawing_phase4')
class TestDistributionReconciliation(MatrixCase):
    def test_p4_484_491_493_transition_and_repair(self):
        from .common import PREFIX
        service = self.env[STATUS]
        cron = self.env.ref(PREFIX + 'cron_distribution')
        self.assertEqual((cron.interval_number, cron.interval_type, cron.user_id.id), (1, 'days', 1))
        tomorrow = self.today + timedelta(days=1)
        self.dist.write(dict(effective_from=tomorrow, effective_to=tomorrow))
        self.assertFalse(self.positions())
        param = self.env['ir.config_parameter']
        key = PREFIX + 'sweep_cursor'
        def sweep(day):
            param.set_param(key, str(self.d1.id - 1))
            with patch('odoo.addons.gt_drawing_transmittal_register.models.recipient_status.today', return_value=day):
                self.assertLessEqual(service._cron_distribution(), 40)
        sweep(tomorrow)
        self.assertTrue(self.positions().missing_distribution)
        activity = self.open_items().activity_id
        self.env.flush_all()
        self.cr.execute('DELETE FROM gt_drawing_recipient_status WHERE id=%s', [self.positions().id])
        self.env.invalidate_all()
        sweep(tomorrow)
        self.assertEqual(self.positions(), self.open_items().recipient_status_id)
        self.assertEqual(activity, self.open_items().activity_id)
        sweep(tomorrow)
        self.assertEqual(len(self.open_items()), 1)
        self.assertEqual(activity, self.open_items().activity_id)
        sweep(tomorrow + timedelta(days=1))
        self.assertFalse(self.positions() or self.open_items())
        self.dist.write(dict(effective_from=False, effective_to=False))
        result = self.p1.with_user(self.controller).action_reconcile_distribution()
        self.assertEqual(result['domain'], [('project_id', '=', self.p1.id)])

    def test_p4_492_failure_isolation(self):
        from odoo.exceptions import UserError
        service = self.env[STATUS]
        original = type(service)._refresh
        def fail_one(model, drawings):
            if self.d1 in drawings:
                raise ValidationError('Isolated test failure')
            return original(model, drawings)
        self.env['ir.config_parameter'].set_param('gt_drawing_transmittal_register.sweep_cursor', str(self.d1.id - 1))
        with patch.object(type(service), '_refresh', fail_one), self.assertLogs(
                'odoo.addons.gt_drawing_transmittal_register.models.drawing_followup', level='ERROR') as captured:
            with self.assertRaisesRegex(UserError, str(self.d1.id)):
                service._cron_distribution()
        self.assertIn('Isolated test failure', str(captured.output))
        self.assertTrue(self.positions(self.d2).missing_distribution)
