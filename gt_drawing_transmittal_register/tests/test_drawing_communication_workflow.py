from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from .common_communication import PortalCase


@tagged('post_install', '-at_install', 'drawing_phase3')
class TestCommunicationWorkflow(PortalCase):
    def test_t410_commercial_building(self):
        self.p1.name = 'Commercial Building'
        self.dist.active = False
        revisions = [self.published(self.revision(self.drawing(drawing_number=number, name=number + ' Plan'),
            revision_code=code)) for number, code in [('STR-001', 'R02'), ('ARC-001', 'R04'), ('ELE-001', 'R01')]]
        drawings = [rev.drawing_id for rev in revisions]
        accounts = []
        scopes = [[0, 1], [0, 2], [2]]
        for index, label in enumerate(['Architect', 'Site Engineer', 'Electrical Contractor']):
            partner = self.env['res.partner'].create({'name': label, 'email': f'building{index}@example.test'})
            accounts.append(self.account(partner))
            self.distribution(partner_id=partner.id, distribution_scope='drawings',
                drawing_ids=[Command.set([drawings[i].id for i in scopes[index]])])
        h = self.issued(drawings=drawings[0] | drawings[1] | drawings[2])
        self.assertEqual((h.drawing_count, h.recipient_count, h.assignment_count), (3, 3, 5))
        h.action_send_transmittal()
        self.assertEqual(len(h.delivery_ids.sudo().mail_id), 3)
        for index, user in enumerate(accounts):
            self.login_as(user)
            rec = h.recipient_ids.filtered(lambda r: r.partner_id == user.partner_id)
            detail = self.url_open(self.detail(h)).text
            for i, drawing in enumerate(drawings):
                for body in (rec.delivery_ids.sudo().mail_id.body_html, detail):
                    self.assertEqual(drawing.drawing_number in body, i in scopes[index])
            if index != 2:
                rows = rec.assignment_ids if not index else rec.assignment_ids.filtered(lambda a: a.revision_id == revisions[0])
                self.assertEqual(self.post(h, rows).status_code, 303)
            self.assertEqual(rec.acknowledgement_progress, ['2/2', '1/2', '0/1'][index])
            self.assertEqual(rec.acknowledgement_status, ['full', 'partial', 'pending'][index])
        self.assertEqual(h.acknowledgement_progress, '3/5')
        self.assertEqual(h.acknowledgement_status, 'partial')
        new = self.published(self.revision(drawings[0], revision_code='R03'))
        self.assertFalse(new.acknowledgement_ids)
        old = h.assignment_ids.filtered(lambda a: a.revision_id == revisions[0])
        self.assertEqual(len(old.acknowledgement_ids), 2)
        self.login_as(accounts[0])
        text = self.url_open(self.detail(h)).text
        self.assertNotIn('R03', text)
        self.assertIn('R02', text)
        self.assertIn('superseded', text)
        self.assertEqual(self.url_open(self.download(old.filtered(lambda a: a.partner_id == accounts[0].partner_id))).status_code, 404)
        self.cancel(h)
        self.assertEqual((h.assignment_count, h.acknowledgement_count, h.pending_count), (5, 3, 0))
        self.login_as(accounts[2])
        pending = h.assignment_ids.filtered(lambda a: a.partner_id == accounts[2].partner_id)
        self.assertEqual(self.url_open(self.download(pending)).status_code, 404)
        self.assertEqual(self.post(h, pending).status_code, 404)
        with self.assertRaises(ValidationError):
            h.action_send_transmittal()
