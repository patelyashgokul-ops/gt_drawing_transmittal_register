from datetime import timedelta
from hashlib import sha256

from odoo import api, Command, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import email_normalize, email_split

from .communication import ASSIGN, CONTROLLER, EVENT, HEADER, PREFIX, RECIPIENT, Evidence
from .drawing_distribution import lock_records

EMAIL = [('queued', 'Queued'), ('sent', 'Sent to outgoing server'), ('failed', 'Failed'),
         ('cancelled', 'Cancelled'), ('unknown', 'Status Unavailable')]
_TRANSPORT = object()


class Delivery(models.Model):
    _name = EVENT
    _inherit = 'gt.drawing.evidence'
    _description = 'Drawing Delivery History'
    _rec_name = 'event_type'
    _order = 'id desc'

    delivery_method = fields.Selection([('email', 'Email'), ('manual', 'Manual Delivery'),
                                        ('portal', 'Portal Download')], required=True, index=True)
    event_type = fields.Selection(EMAIL + [('manual', 'Manual delivery recorded by staff'),
        ('confirmed', 'Delivery confirmed by staff evidence'), ('download', 'Download requested')],
        required=True, index=True)
    assignment_ids = fields.Many2many(ASSIGN, 'gt_delivery_assignment_rel', 'event_id', 'assignment_id')
    download_assignment_id = fields.Many2one(ASSIGN, ondelete='restrict', index='btree_not_null')
    attempt_number = fields.Integer()
    email_snapshot = fields.Char()
    mail_id = fields.Many2one('mail.mail', ondelete='set null', groups=CONTROLLER, index='btree_not_null')
    message_identifier = fields.Char(groups=CONTROLLER)
    body_checksum = fields.Char(groups=CONTROLLER)
    requested_by_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    requested_at = fields.Datetime(required=True, index=True)
    queued_at = fields.Datetime()
    sent_at = fields.Datetime()
    failed_at = fields.Datetime()
    closed_at = fields.Datetime()
    failure_reason = fields.Text(groups=CONTROLLER)
    needs_review = fields.Boolean()
    actual_date = fields.Date()
    manual_method = fields.Char()
    notes = fields.Text(groups=CONTROLLER)
    _attempt = models.UniqueIndex("(transmittal_recipient_id, attempt_number) WHERE delivery_method = 'email'")
    _queued = models.UniqueIndex("(transmittal_recipient_id) WHERE event_type = 'queued' AND mail_id IS NOT NULL")
    _mail = models.Constraint('UNIQUE(mail_id)', 'One email can only represent one delivery attempt.')

    def _record(self, recipient, rows, kind, **extra):
        now = fields.Datetime.now()
        method = 'email' if kind == 'queued' else 'portal' if kind == 'download' else 'manual'
        if method == 'portal':
            # Called with header and drawing locked. Coalesce repeat requests per user.
            if self.search_count([('download_assignment_id', '=', rows.id), ('requested_by_id', '=', self.env.uid),
                                  ('requested_at', '>=', now - timedelta(hours=1))], limit=1):
                return
            extra['download_assignment_id'] = rows.id
        return self._append(dict(extra, transmittal_recipient_id=recipient.id, delivery_method=method,
            assignment_ids=[Command.set(rows.ids)], event_type=kind, requested_by_id=self.env.uid, requested_at=now))

    def _finish(self, status, failure_type=None, reason=None):
        # One transition from queued to terminal. Keep the original queue evidence.
        now = fields.Datetime.now()
        for event in self.filtered(lambda e: e.event_type == 'queued'):
            mail = event.mail_id
            vals = {'event_type': status, 'closed_at': now}
            if status == 'sent':
                vals.update(sent_at=now, message_identifier=mail.message_id)
            if status == 'failed':
                vals.update(failed_at=now, failure_reason=reason or mail.failure_reason,
                            needs_review=failure_type not in ('mail_smtp', 'mail_email_invalid', 'mail_email_missing',
                                                             'mail_from_invalid', 'mail_from_missing'))
            if status == 'unknown':
                vals['needs_review'] = True
            super(Evidence, event.sudo()).write(vals)


class DeliveryRecipient(models.Model):
    _inherit = RECIPIENT

    delivery_ids = fields.One2many(EVENT, 'transmittal_recipient_id', readonly=True)
    email_status = fields.Selection([('none', 'Not Sent')] + EMAIL, compute='_email_status')
    latest_attempt_id = fields.Many2one(EVENT, compute='_email_status')
    failed_attempt_count = fields.Integer(compute='_email_status')

    @api.depends('delivery_ids.event_type', 'delivery_ids.mail_id')
    def _email_status(self):
        for rec in self:
            emails = rec.delivery_ids.filtered(lambda e: e.delivery_method == 'email')
            latest = emails.sorted('attempt_number', reverse=True)[:1]
            rec.latest_attempt_id = latest
            rec.failed_attempt_count = sum(e.event_type == 'failed' for e in emails)
            rec.email_status = ('unknown' if latest.event_type == 'queued' and not latest.sudo().mail_id
                                else latest.event_type or 'none')

    def _email_problem(self):
        email = self.email_snapshot or ''
        if len(email_split(email)) != 1 or not email_normalize(email) or '\r' in email or '\n' in email:
            return 'A single valid issued email address is required.'
        if email_normalize(email) != email_normalize(self.partner_id.email or ''):
            return 'The current contact email differs from the issued snapshot. Review the contact and issue anew.'
        if self.portal_readiness != 'available':
            return 'Portal account %s for the issuing company.' % self.portal_readiness
        if any(self.assignment_ids.mapped('historical_revision')):
            return 'Superseded revision. Issue a new transmittal for the current revision.'
        return False


class DeliveryHeader(models.Model):
    _inherit = HEADER

    delivery_ids = fields.One2many(EVENT, 'transmittal_id', readonly=True)
    delivery_progress = fields.Char(compute='_delivery_progress')
    delivery_count = fields.Integer(compute='_delivery_progress')

    @api.depends('recipient_ids.email_status', 'delivery_ids.event_type', 'issued_at')
    def _delivery_progress(self):
        for h in self:
            recipients = h.recipient_ids
            statuses = recipients.mapped('email_status')
            h.delivery_count = len(h.delivery_ids)
            h.delivery_progress = ('%d/%d sent • %d queued • %d failed' % (
                statuses.count('sent'), len(recipients), statuses.count('queued'), statuses.count('failed'))
                if h.issued_at else 'Not issued')

    def action_send_transmittal(self):
        return self._queue(self.recipient_ids)

    def action_send_to_selected_recipients(self):
        return self._wizard('send')

    def action_retry_failed_delivery(self):
        return self._queue(self.recipient_ids, retry=True)

    def action_review_delivery(self):
        return self._wizard('review')

    def _queue(self, recipients, retry=False, review=None):
        self.ensure_one()
        with self.env.cr.savepoint():
            self._lock()
            recipients.check_access('read')
            if self.state != 'issued' or not recipients or recipients - self.recipient_ids:
                raise ValidationError('Choose recipients from this issued, non-cancelled transmittal.')
            recipients.assignment_ids.drawing_id._lock()
            lock_records(recipients.partner_id)
            eligible = []
            problems = []
            for rec in recipients:
                rec.assignment_ids._check_issue(rec)
                last = rec.latest_attempt_id
                uncertain = rec.email_status == 'unknown' or last.needs_review
                if review:
                    if not uncertain:
                        raise ValidationError('Only an uncertain outcome can be retried after review.')
                elif uncertain:
                    problems.append('%s — Review uncertain email before retry.' % rec.recipient_name_snapshot)
                    continue
                elif (retry and rec.email_status != 'failed') or (not retry and last):
                    continue
                if problem := rec._email_problem():
                    problems.append('%s — %s' % (rec.recipient_name_snapshot, problem))
                else:
                    eligible.append(rec.id)
            # Retry has no recipient picker. A recipient needing investigation
            # must not prevent a separate, verified failure from being retried.
            if problems and not (retry and eligible):
                raise ValidationError('No emails queued. Select eligible recipients or resolve these issues.\n' + '\n'.join(problems))
            if eligible:
                self._enqueue(recipients.browse(eligible), review)
            summary = '%d queued, %d skipped. Queueing does not confirm delivery.' % (
                len(eligible), len(recipients) - len(eligible))
            return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
                'title': 'Drawing transmittal', 'type': 'warning' if problems else 'info',
                'message': '\n'.join([summary, *problems]), 'sticky': bool(problems),
                'next': {'type': 'ir.actions.client', 'tag': 'reload'}}}

    def _enqueue(self, recipients, review):
        # Render only the subject/body. Ignore template recipients, CC, reports,
        # attachments, and all untrusted defaults in the caller's context.
        clean = {'allowed_company_ids': self.company_id.ids}
        template = self.env.ref(PREFIX + 'mail_drawing_issue').with_context(clean)
        if template.model != RECIPIENT:
            raise ValidationError('Restore the drawing recipient email template.')
        subjects = template._render_field('subject', recipients.ids)
        bodies = template._render_field('body_html', recipients.ids)
        sender = self.company_id.email_formatted or self.env.user.email_formatted
        if not sender:
            raise ValidationError('Configure an email address on the issuing company or sender.')
        mails = self.env['mail.mail'].sudo().with_context(clean).create([
            {'subject': subjects[r.id], 'body_html': bodies[r.id], 'email_to': email_normalize(r.email_snapshot),
             'email_from': sender, 'state': 'outgoing', 'auto_delete': False} for r in recipients])
        for r, mail in zip(recipients, mails):
            if mail.state != 'outgoing' or not mail.body_html:
                raise ValidationError('The email could not be queued.')
            self.env[EVENT]._record(r, r.assignment_ids, 'queued', mail_id=mail.id,
                attempt_number=r.latest_attempt_id.attempt_number + 1,
                queued_at=fields.Datetime.now(), email_snapshot=r.email_snapshot, message_identifier=mail.message_id,
                body_checksum=sha256(mail.body_html.encode()).hexdigest(), evidence_reference=review)

    def _cancel(self, reason):
        with self.env.cr.savepoint():
            super()._cancel(reason)
            queued = self.delivery_ids.sudo().filtered(lambda e: e.event_type == 'queued')
            queued.mail_id.filtered(lambda m: m.state == 'outgoing').cancel()


class DrawingMail(models.Model):
    _inherit = 'mail.mail'

    def _drawing_events(self):
        return self.env[EVENT].sudo().search([('mail_id', 'in', self.ids)]) if self else self.env[EVENT]

    def send(self, *args, **kwargs):
        # Native send writes a provisional exception before contacting SMTP.
        # Only postprocess has the final outcome, including connection failures.
        if not self._drawing_events():
            return super().send(*args, **kwargs)
        return super(DrawingMail, self.with_context(_gt_transport=_TRANSPORT)).send(*args, **kwargs)

    def copy(self, default=None):
        if self._drawing_events():
            raise AccessError('Use Drawing Control to retry a protected email.')
        return super().copy(default)

    def _prepare_outgoing_list(self, *args, **kwargs):
        event = self._drawing_events()
        if event:
            rec = event.transmittal_recipient_id
            if (event.event_type != 'queued' or rec.transmittal_id.state != 'issued' or rec._email_problem()
                    or self.email_to != email_normalize(event.email_snapshot) or self.email_cc or self.recipient_ids
                    or self.recipient_cc_ids or self.attachment_ids or sha256(self.body_html.encode()).hexdigest() != event.body_checksum):
                raise ValidationError('Drawing email eligibility or content changed. Review the issue.')
        return super()._prepare_outgoing_list(*args, **kwargs)

    def _postprocess_sent_message(self, success_pids, success_emails, failure_reason=False, failure_type=None):
        for event in self._drawing_events():
            mail = event.mail_id
            if mail.state == 'sent' and success_emails:
                event._finish('sent')
            elif mail.state == 'exception':
                event._finish('failed', failure_type or mail.failure_type, failure_reason)
            else:
                event._finish('unknown')
        return super()._postprocess_sent_message(success_pids, success_emails, failure_reason, failure_type)

    def write(self, vals):
        events = self._drawing_events() if vals and self.env.context.get('_gt_transport') is not _TRANSPORT else None
        if events and (vals != {'state': 'cancel'} or any(e.event_type != 'queued' for e in events)):
            raise AccessError('Use Drawing Control to retry a protected email.')
        result = super().write(vals)
        if events:
            events._finish('cancelled')
        return result

    def unlink(self):
        events = self._drawing_events()
        result = super().unlink()
        events._finish('unknown')
        return result


class DrawingMailMessage(models.Model):
    _inherit = 'mail.message'

    def unlink(self):
        # Deleting the delegated parent cascades in PostgreSQL, bypassing
        # mail.mail.unlink. Capture only linked queued attempts before unlink.
        events = self.env[EVENT].sudo().search([
            ('event_type', '=', 'queued'), ('mail_id.mail_message_id', 'in', self.ids)])
        result = super().unlink()
        events._finish('unknown')
        return result
