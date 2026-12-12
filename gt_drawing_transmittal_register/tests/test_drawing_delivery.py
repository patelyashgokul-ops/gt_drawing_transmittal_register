from datetime import timedelta

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common_communication import CommunicationCase, EVENT


@tagged('post_install', '-at_install', 'drawing_phase3')
class TestDrawingDelivery(CommunicationCase):
    def test_audit_parent_message_removal(self):
        h = self.issued()
        h.action_send_transmittal()
        event = h.delivery_ids
        message_id = event.message_identifier
        event.sudo().mail_id.mail_message_id.unlink()
        self.assertFalse(event.mail_id)
        self.assertEqual(event.event_type, 'unknown')
        self.assertTrue(event.needs_review and event.closed_at)
        self.assertEqual(event.message_identifier, message_id)
        self.assertEqual(h.recipient_ids.email_status, 'unknown')
        with self.assertRaises(ValidationError):
            h.action_retry_failed_delivery()

    def test_audit_independent_retry(self):
        partner = self.env['res.partner'].create({'name': 'Second contact', 'email': 'second@example.test'})
        self.account(partner)
        self.distribution(partner_id=partner.id)
        h = self.issued()
        h.action_send_transmittal()
        failed, uncertain = h.recipient_ids
        self.transport(failed.delivery_ids.sudo().mail_id, 'connect')
        uncertain.delivery_ids.sudo().mail_id.unlink()
        result = h.action_retry_failed_delivery()
        self.assertIn('1 queued, 1 skipped', result['params']['message'])
        self.assertIn('review', result['params']['message'].lower())
        self.assertEqual(failed.email_status, 'queued')
        self.assertEqual(failed.latest_attempt_id.attempt_number, 2)
        self.assertEqual(uncertain.email_status, 'unknown')
        self.assertEqual(len(uncertain.delivery_ids), 1)

    def test_t301_t305_t308_t313_t315_personal_queue(self):
        other = self.make_user('second', 'base.group_portal')
        other.email = 'second@example.test'
        self.dist.write({'distribution_scope': 'drawings', 'drawing_ids': [Command.set(self.d1.ids)]})
        self.distribution(partner_id=other.partner_id.id, distribution_scope='drawings', drawing_ids=[Command.set(self.d2.ids)])
        self.d1.name = 'North <b>private</b>'
        h = self.issued(internal_notes='secret instruction')
        self.assertFalse(h.delivery_ids)
        r = h.recipient_ids.filtered(lambda r: r.partner_id == self.contact)
        self.wizard(h, 'send', self.controller, recipient_ids=[Command.set(r.ids)]).action_confirm()
        self.assertEqual(len(h.delivery_ids), 1)
        h.with_context(default_email_cc='intruder@example.test').action_send_transmittal()
        h.action_send_transmittal()
        self.assertEqual(len(h.delivery_ids), 2)
        self.assertEqual(r.email_status, 'queued')
        for rec in h.recipient_ids:
            mail = rec.delivery_ids.sudo().mail_id
            own = rec.assignment_ids
            excluded = (h.assignment_ids - own)
            self.assertEqual(mail.email_to, rec.email_snapshot)
            self.assertEqual(mail.subject, 'Drawing Transmittal ' + h.name)
            self.assertIn(own.drawing_number, mail.body_html)
            self.assertIn('Revision ' + own.revision_code, mail.body_html)
            self.assertIn('/my/drawing-transmittals/%s' % h.id, mail.body_html)
            self.assertNotIn('<b>private', mail.body_html)
            for text in [excluded.drawing_number, excluded.partner_id.email, 'secret instruction', '/web/content']:
                self.assertNotIn(text, mail.body_html)
            self.assertFalse(mail.attachment_ids or mail.email_cc or mail.recipient_ids or mail.model)
            self.assertEqual(mail.state, 'outgoing')
            with self.assertRaises(AccessError):
                mail.write({'email_to': 'intruder@example.test'})
            with self.assertRaises(AccessError):
                mail.copy()
            self.transport(mail)
            self.assertEqual(rec.email_status, 'sent')
            self.assertTrue(rec.delivery_ids.sent_at)
            self.assertFalse(rec.acknowledgement_count)
        h.action_send_transmittal()
        self.assertEqual(len(h.delivery_ids), 2)
        self.assertNotIn('North', str(h.message_ids.mapped('body')))

    def test_queue_rechecks_contact_and_preserves_unrelated_mail(self):
        h = self.issued()
        h.action_send_transmittal()
        mail = h.delivery_ids.sudo().mail_id
        other = self.env['mail.mail'].create({'email_to': 'unrelated@example.test', 'subject': 'Other'})
        self.contact.email = 'changed@example.test'
        with self.assertRaises(ValidationError):
            mail._prepare_outgoing_list()
        self.cancel(h)
        self.assertEqual(other.state, 'outgoing')
        self.assertEqual(mail.state, 'cancel')

    def test_t302_t304_t321_states(self):
        h = self.transmittal()
        with self.assertRaises(ValidationError):
            h.action_send_transmittal()
        self.issue(h)
        for user in (self.viewer, self.pm, self.portal, self.outsider):
            with self.assertRaises(AccessError):
                h.with_user(user).action_send_transmittal()
        self.next_published()
        with self.assertRaisesRegex(ValidationError, 'Superseded'):
            h.action_send_transmittal()
        self.cancel(h)
        with self.assertRaises(ValidationError):
            h.action_send_transmittal()

    def test_t309_t312_configuration(self):
        h = self.issued()
        self.contact.email = 'changed@example.test'
        with self.assertRaisesRegex(ValidationError, 'differs'):
            h.action_send_transmittal()
        self.contact.email = h.recipient_ids.email_snapshot
        self.client.active = False
        with self.assertRaisesRegex(ValidationError, 'inactive'):
            h.action_send_transmittal()
        partner = self.env['res.partner'].create({'name': 'Unregistered', 'email': 'missing@example.test'})
        self.distribution(partner_id=partner.id)
        h = self.issued()
        with self.assertRaisesRegex(ValidationError, 'missing'):
            h.action_send_transmittal()
        partner.email = False
        with self.assertRaisesRegex(ValidationError, 'valid issued email'):
            self.issued().action_send_transmittal()

    @mute_logger('odoo.addons.mail.models.mail_mail')
    def test_t316_t320_failure_retry_missing_uncertain(self):
        h = self.issued()
        h.action_send_transmittal()
        first = h.delivery_ids
        self.transport(first.sudo().mail_id, 'connect')
        self.assertEqual(first.event_type, 'failed')
        self.assertTrue(first.failed_at and first.failure_reason)
        with self.assertRaises(AccessError):
            first.with_user(self.viewer).read(['failure_reason'])
        h.action_retry_failed_delivery()
        self.assertEqual(len(h.delivery_ids), 2)
        second = h.recipient_ids.latest_attempt_id
        self.assertEqual(second.attempt_number, 2)
        self.transport(second.sudo().mail_id, 'timeout')
        self.assertTrue(second.needs_review)
        with self.assertRaises(ValidationError):
            h.action_retry_failed_delivery()
        self.wizard(h, 'review', evidence_reference='Server review 98').action_confirm()
        h.recipient_ids.latest_attempt_id.sudo().mail_id.unlink()
        self.assertEqual(h.recipient_ids.email_status, 'unknown')
        self.assertEqual(h.recipient_ids.failed_attempt_count, 2)
        self.assertEqual(first.event_type, 'failed')
        with self.assertRaises(ValidationError):
            h.action_send_transmittal()

    def test_t322_rollback_and_cancellation(self):
        h = self.issued()
        with self.assertRaisesRegex(ValueError, 'abort'), self.cr.savepoint():
            h.action_send_transmittal()
            mail = h.delivery_ids.sudo().mail_id
            raise ValueError('abort')
        self.assertFalse(h.delivery_ids or mail.exists())
        h.action_send_transmittal()
        other = self.issued()
        other.action_send_transmittal()
        self.cancel(h)
        self.assertEqual(h.delivery_ids.event_type, 'cancelled')
        self.assertEqual(h.delivery_ids.sudo().mail_id.state, 'cancel')
        self.assertEqual(other.delivery_ids.sudo().mail_id.state, 'outgoing')

    def test_t323_t327_manual_delivery(self):
        h = self.issued()
        for values in [{'evidence_file': False}, {'delivery_date': self.today + timedelta(days=1)},
                       {'assignment_ids': [Command.set(self.issued().assignment_ids.ids)]}]:
            with self.assertRaises(ValidationError):
                self.wizard(h, 'delivery', self.controller, **values).action_confirm()
        self.wizard(h, 'delivery', self.controller, evidence_file=False, evidence_reference='Hand receipt 17').action_confirm()
        self.assertEqual(h.delivery_ids.event_type, 'manual')
        self.assertEqual(set(h.delivery_ids.assignment_ids.ids), set(h.assignment_ids.ids))
        self.assertEqual(h.delivery_ids.requested_by_id, self.controller)
        self.assertFalse(h.acknowledgement_ids)
        self.wizard(h, 'delivery', self.controller, delivery_method='confirmed').action_confirm()
        self.assertIn('confirmed', h.delivery_ids.mapped('event_type'))
        with self.assertRaises(AccessError):
            self.env[EVENT].create({'event_type': 'sent'})
        with self.assertRaises(AccessError):
            h.delivery_ids.write({'event_type': 'sent'})
        with self.assertRaises(AccessError):
            h.delivery_ids.unlink()
        self.cancel(h)
        with self.assertRaises(ValidationError):
            self.wizard(h, 'delivery').action_confirm()
