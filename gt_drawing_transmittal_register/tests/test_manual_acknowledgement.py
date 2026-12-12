from datetime import timedelta
from hashlib import sha256
import base64

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from .common import PDF
from .common_communication import CommunicationCase, ACK


@tagged('post_install', '-at_install', 'drawing_phase3')
class TestManualAcknowledgement(CommunicationCase):
    def test_t369_t380_t387_receipt_evidence(self):
        h = self.issued(issue_date=self.today - timedelta(days=1))
        with self.assertRaises(AccessError):
            self.wizard(h, user=self.controller).action_confirm()
        for values in [{'evidence_file': False}, {'evidence_file_name': 'note.exe'},
                       {'evidence_file': 'bm90LWEtcGRm'}, {'acknowledgement_date': False},
                       {'acknowledgement_date': self.today - timedelta(days=2)},
                       {'acknowledgement_date': self.today + timedelta(days=1)}]:
            with self.assertRaises(ValidationError):
                self.wizard(h, **values).action_confirm()
        wiz = self.wizard(h, acknowledgement_date=h.issue_date)
        before = fields.Datetime.now()
        wiz.action_confirm()
        with self.assertRaises(ValidationError):
            wiz.action_confirm()
        receipts = h.acknowledgement_ids.with_user(self.manager)
        self.assertEqual(len(receipts), 2)
        for ack in receipts:
            self.assertTrue(before <= ack.recorded_at <= fields.Datetime.now())
            self.assertEqual(ack.acknowledgement_date, h.issue_date)
            self.assertEqual(ack.recorded_by_user_id, self.manager)
            self.assertFalse(ack.acknowledged_by_user_id or ack.acknowledged_at or ack.recipient_statement)
            self.assertEqual(ack.acknowledgement_method, 'manual')
            self.assertEqual(ack.evidence_checksum, sha256(base64.b64decode(PDF)).hexdigest())
            self.assertEqual(ack.evidence_file.content, base64.b64decode(PDF))
            file = self.env['ir.attachment'].search([('res_model', '=', ACK), ('res_id', '=', ack.id),
                                                    ('res_field', '=', 'evidence_file')])
            self.assertEqual(len(file), 1)
            self.assertFalse(file.public or file.access_token)
            for action in (file.unlink, lambda: file.write({'public': True}), lambda: file.write({'name': 'new.pdf'}),
                           lambda: ack.write({'evidence_file': False}), lambda: ack.with_user(self.viewer).read(['evidence_file']),
                           lambda: file.with_user(self.controller).read(['raw'])):
                with self.assertRaises(AccessError):
                    action()
