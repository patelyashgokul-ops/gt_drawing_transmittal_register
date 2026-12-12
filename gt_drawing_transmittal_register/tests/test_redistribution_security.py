from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common_matrix import MatrixCase
from ..models.recipient_status import DETAIL, FOLLOW, HISTORY, STATUS, WIZ


@tagged('post_install', '-at_install', 'drawing_phase4')
class TestRedistributionSecurity(MatrixCase):
    def test_p4_449_450_494_506_authority(self):
        s = self.positions()
        for user in (self.viewer, self.pm, self.outsider, self.client):
            with self.assertRaises(AccessError):
                s.with_user(user).action_prepare_redistribution()
        other = self.drawing(project_id=self.p2.id, drawing_number='P2')
        with self.assertRaises(ValidationError):
            self.preview(self.d1 | other)
        b = self.env['gt.drawing.register'].create(dict(name='Company B', drawing_number='B',
            company_id=self.b.id, project_id=self.pb.id))
        with self.assertRaises(ValidationError):
            self.preview((self.d1 | b).with_context(allowed_company_ids=(self.a | self.b).ids))
        with self.assertRaises(AccessError):
            self.preview(self.d1 | b)
        w = self.preview()
        with self.assertRaises(AccessError):
            w.with_user(self.manager).action_create_redistribution()
        with self.assertRaises(AccessError):
            w.with_context(allowed_company_ids=self.b.ids).action_create_redistribution()
        with self.assertRaises(AccessError):
            w.write({'line_ids': [Command.create({})]})
        with self.assertRaises(AccessError):
            w.line_ids.write({'target_revision_id': self.r2.id})
        with self.assertRaises(AccessError):
            self.model_as(WIZ).with_context(_preview=True).create({})
        h = self.generate(w)
        history = self.origin(h)
        for record in (s, self.open_items(), history, history.line_ids):
            for user in (self.client, self.outsider):
                with self.assertRaises(AccessError):
                    record.with_user(user).read(['project_id'])
            with self.assertRaises(AccessError):
                record.with_context(allowed_company_ids=self.b.ids).read(['project_id'])
            for action in (record.copy, record.unlink, lambda: record.with_context(_preview=True).create({}),
                           lambda: record.sudo().with_context(_internal=True).write({'project_id': self.p2.id})):
                with self.assertRaises(AccessError):
                    action()
        with self.assertRaises(AccessError):
            self.open_items().write({'state': 'resolved'})
        with self.assertRaises(AccessError):
            h.line_ids.write({'revision_id': self.r2.id})
        self.assertEqual(self.p1.with_user(self.outsider).missing_count, 0)
        self.assertEqual(self.p1.with_user(self.viewer).missing_count, 2)
        self.assertEqual(self.p1.with_user(self.viewer).with_context(allowed_company_ids=self.b.ids).missing_count, 0)
        self.assertEqual(self.d1.with_user(self.viewer).history_count, 0)

    def test_p4_524_backend_ui_contract(self):
        from lxml import etree
        from .common import PREFIX
        from odoo.tools.safe_eval import safe_eval
        self.issue(self.generate())
        self.next_published()
        for user in (self.viewer, self.pm, self.controller, self.manager):
            controller = user in (self.controller, self.manager)
            menu_ids = self.env['ir.ui.menu'].with_user(user)._visible_menu_ids()
            self.assertIn(self.env.ref(PREFIX + 'menu_matrix').id, menu_ids)
            self.assertEqual(self.env.ref(PREFIX + 'menu_redistribution').id in menu_ids, controller)
            obj = self.model_as(STATUS, user)
            for kind in ('list', 'form', 'search'):
                arch = etree.fromstring(obj.get_view(view_type=kind)['arch'])
                if kind == 'search':
                    for domain in arch.xpath('//filter/@domain'):
                        obj.search_count(safe_eval(domain, {'uid': user.id}))
                    self.assertEqual(len(arch.xpath('//filter[@context]')), 8)
                else:
                    self.assertEqual(arch.get('edit'), '0')
                    self.assertEqual(bool(arch.xpath("//button[@name='action_prepare_redistribution']")), controller)
                    for field in ('current_revision_id', 'last_issued_revision_id','latest_effective_issued_revision_id',
                                  'latest_delivery_revision_id', 'latest_acknowledged_revision_id'):
                        self.assertTrue(arch.xpath("//field[@name='%s']" % field))
            for record in (self.p1, self.d1, self.d1.current_revision_id):
                scoped = record.with_user(user)
                form = etree.fromstring(scoped.get_view(view_type='form')['arch'])
                self.assertEqual(bool(form.xpath("//button[@name='action_prepare_redistribution']")), controller)
                for node in form.xpath("//button[@name='action_distribution_metric']"):
                    key = node.xpath('field/@name')[0]
                    action = scoped.with_context(drawing_metric=key).action_distribution_metric()
                    self.assertEqual(scoped[key], scoped.env[action['res_model']].search_count(action['domain']))
            self.assertEqual(obj.search_count([('distribution_status', '=', 'outdated')]), 1)
        form = etree.fromstring(self.model_as(WIZ).get_view(view_type='form')['arch'])
        self.assertEqual(form.xpath("//field[@name='acknowledgement_due_date']/@required"), ['acknowledgement_required'])
        self.assertTrue(self.model_as(WIZ).fields_get()['subject']['required'])
        self.assertTrue(self.model_as(WIZ + '.line').fields_get()['target_revision_id']['readonly'])
        self.assertEqual(self.d1.with_user(self.controller).outdated_count, 1)
