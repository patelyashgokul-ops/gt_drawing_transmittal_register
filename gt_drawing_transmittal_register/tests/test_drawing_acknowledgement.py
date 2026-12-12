from ast import literal_eval
from datetime import timedelta
from lxml import etree

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from .common import PREFIX
from .common_communication import CommunicationCase, ACK, EVENT, WIZ


@tagged('post_install', '-at_install', 'drawing_phase3')
class TestDrawingAcknowledgement(CommunicationCase):
    def test_t351_t360_exact_partial_full(self):
        h = self.issued()
        row = h.assignment_ids[0]
        before = fields.Datetime.now()
        self.portal_ack(row)
        ack = h.acknowledgement_ids
        self.assertEqual(ack.assignment_id, row)
        self.assertEqual(ack.revision_id, row.revision_id)
        self.assertEqual(ack.acknowledged_by_user_id, self.client)
        self.assertTrue(before <= ack.acknowledged_at <= fields.Datetime.now())
        self.assertEqual(ack.recipient_statement, row._statement())
        self.assertFalse(self.portal_ack(row))
        self.assertEqual(row.acknowledgement_status, 'done')
        self.assertEqual(h.acknowledgement_status, 'partial')
        self.assertEqual(h.recipient_ids.acknowledgement_progress, '1/2')
        self.portal_ack(h.assignment_ids)
        self.assertEqual(h.acknowledgement_count, 2)
        self.assertEqual(h.recipient_ids.acknowledgement_status, 'full')
        self.assertEqual(h.acknowledgement_status, 'full')
        other = self.issue()
        self.assertEqual(other.acknowledgement_status, 'none')
        with self.assertRaises(ValidationError):
            self.portal_ack(other.assignment_ids)

    def test_t363_t368_supersession_and_dates(self):
        yesterday = self.today - timedelta(days=1)
        h = self.issued(issue_date=yesterday, acknowledgement_due_date=yesterday)
        due = self.issued()
        self.assertFalse(due.overdue)
        self.assertTrue(h.overdue)
        self.assertEqual(h.search([('id', 'in', (h | due).ids), ('overdue', '=', True)]), h)
        current = self.next_published()
        old = h.assignment_ids.filtered(lambda a: a.revision_id == self.r1)
        self.portal_ack(old)
        self.assertFalse(current.acknowledgement_ids)
        self.assertTrue(old.acknowledgement_ids.superseded_at_acknowledgement)
        self.assertTrue(old.acknowledgement_ids.late_acknowledgement)
        self.assertTrue(h.overdue and h.recipient_ids.overdue)
        self.assertEqual(h.acknowledgement_status, 'partial')
        self.cancel(h)
        self.assertFalse(h.pending_count or h.overdue)
        self.assertEqual(h.acknowledgement_count, 1)
        with self.assertRaises(ValidationError):
            self.portal_ack(h.assignment_ids)

    def test_t386_t393_t407_security_and_backend_contract(self):
        h = self.issued()
        self.portal_ack(h.assignment_ids[0])
        h.action_send_transmittal()
        for record in (h.acknowledgement_ids, h.delivery_ids):
            for actor in (self.portal, self.client, self.outsider):
                with self.assertRaises(AccessError):
                    record.with_user(actor).read(['partner_id'])
            with self.assertRaises(AccessError):
                record.with_user(self.manager).with_context(allowed_company_ids=self.b.ids).read(['partner_id'])
            with self.assertRaises(AccessError):
                record.with_user(self.manager).with_context(_gt_evidence=True).create({})
            for action in (record.copy, record.unlink, lambda: record.write({'partner_id': self.portal.partner_id.id})):
                with self.assertRaises(AccessError):
                    action()
        for actor in (self.viewer, self.controller, self.pm, self.manager):
            record = h.with_user(actor)
            self.assertEqual(record.acknowledgement_count, 1)
            self.assertEqual(record.project_id.pending_drawing_count, 1)
            self.assertEqual(self.d1.with_user(actor).issued_assignment_count, 1)
            self.assertEqual(record.delivery_count, 1)
            self.assertEqual(record.action_pending()['res_model'], h.assignment_ids._name)
            for model in (h._name, EVENT, ACK):
                obj = self.model_as(model, actor)
                for kind in ('form', 'list', 'search'):
                    tree = etree.fromstring(obj.get_view(view_type=kind)['arch'])
                    self.assertEqual(tree.tag, kind)
                    if kind == 'search':
                        for node in tree.xpath('//filter[@domain]'):
                            if node.get('name') in {'unsent', 'queued', 'sent', 'failed', 'manual',
                                                   'portal', 'pending', 'partial', 'full', 'overdue'}:
                                domain = literal_eval(node.get('domain'))
                                key = 'id' if model == h._name else 'transmittal_id'
                                found = obj.search_count([(key, '=', h.id)] + domain)
                                self.assertEqual(bool(found), node.get('name') in {'queued', 'portal', 'pending', 'partial'},
                                                 (actor.name, model, node.get('name')))
                    if kind == 'form' and model == h._name:
                        self.assertEqual(bool(tree.xpath("//button[@name='action_send_transmittal']")), actor in (self.manager, self.controller))
                        self.assertEqual(bool(tree.xpath("//button[@name='action_manual_acknowledgement']")), actor == self.manager)
            visible = self.env['ir.ui.menu'].with_user(actor)._visible_menu_ids()
            for name in ('delivery_history', 'acknowledgements'):
                self.assertIn(self.env.ref(PREFIX + 'menu_' + name).id, visible)
                self.assertIn(self.env.ref(PREFIX + 'action_' + name).res_model, (EVENT, ACK))
        wizard = self.model_as(WIZ)
        self.assertIn('transmittal_recipient_id', wizard.fields_get()['assignment_ids']['domain'])
        form = etree.fromstring(wizard.get_view(view_type='form')['arch'])
        self.assertIn('ack', form.xpath("//field[@name='evidence_file']")[0].get('required'))
        selection = wizard.new({'transmittal_id': h.id, 'assignment_ids': [(6, 0, h.assignment_ids.ids)]})
        self.assertTrue(selection.assignment_ids)
        selection._clear_assignments()
        self.assertFalse(selection.assignment_ids)
        self.assertEqual(self.p1.with_user(self.outsider).pending_drawing_count, 0)
        with self.assertRaises(AccessError):
            self.p1.with_user(self.outsider).action_pending_drawings()
