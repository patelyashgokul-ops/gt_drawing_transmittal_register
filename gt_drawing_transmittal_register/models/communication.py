from hashlib import sha256

from odoo import api, Command, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain
from odoo.tools.binary import BinaryBytes

from .drawing_distribution import PREFIX, lock_records, require_controller
from .drawing_transmittal import PURPOSES

ACK = 'gt.drawing.acknowledgement'
EVENT = 'gt.drawing.delivery.event'
ASSIGN = 'gt.drawing.transmittal.assignment'
RECIPIENT = 'gt.drawing.transmittal.recipient'
HEADER = 'gt.drawing.transmittal'
CONTROLLER = PREFIX + 'group_document_controller'
MANAGER = PREFIX + 'group_drawing_manager'
METHODS = [('portal', 'Authenticated Portal'), ('manual', 'Manual Evidence')]
STATUS = [('none', 'Not Required'), ('pending', 'Pending'), ('partial', 'Partially Acknowledged'),
          ('full', 'Fully Acknowledged')]
PENDING = [('transmittal_id.state', '=', 'issued'), ('transmittal_id.acknowledgement_required', '=', True),
           ('issued_at', '!=', False), ('acknowledgement_ids', '=', False)]
_EVIDENCE_CAP = object()


def today(company, now=None):
    return fields.Date.context_today(company.with_context(tz=company.sudo().partner_id.tz or 'UTC'), timestamp=now)


def overdue_domain(companies):
    return Domain(PENDING) & Domain.OR(
        Domain('company_id', '=', c.id) & Domain('transmittal_id.acknowledgement_due_date', '<', today(c))
        for c in companies)


def progress_domain(status, companies):
    pending = Domain('assignment_ids', 'any', PENDING)
    done = Domain('assignment_ids', 'any', [('acknowledgement_ids', '!=', False)])
    if status == 'overdue':
        return Domain('assignment_ids', 'any', overdue_domain(companies))
    if status == 'pending':
        return pending
    if status == 'partial':
        return pending & done
    if status == 'full':
        return done & ~pending
    return Domain.TRUE


def progress(record, header):
    assignments = record.assignment_ids
    count = len(assignments.acknowledgement_ids)
    total = len(assignments) if header.issued_at and header.acknowledgement_required else 0
    record.acknowledgement_count = count
    record.acknowledgement_progress = f'{count}/{total}' if total else 'Not Required'
    record.acknowledgement_status = ('none' if not total else 'full' if count == total
                                     else 'partial' if count else 'pending')
    record.pending_count = total - count if header.state == 'issued' else 0
    record.overdue = bool(record.pending_count and header.acknowledgement_due_date < today(header.company_id))


def check_date(header, date):
    if not date or not header.issue_date <= date <= today(header.company_id):
        raise ValidationError('Choose a date from issuance through today in the issuing company time zone.')


class Evidence(models.AbstractModel):
    _name = 'gt.drawing.evidence'
    _description = 'Permanent Drawing Communication Evidence'

    transmittal_recipient_id = fields.Many2one(RECIPIENT, required=True, ondelete='restrict', index=True)
    transmittal_id = fields.Many2one(related='transmittal_recipient_id.transmittal_id', store=True, index=True)
    partner_id = fields.Many2one(related='transmittal_recipient_id.partner_id', store=True, index=True)
    company_id = fields.Many2one(related='transmittal_recipient_id.company_id', store=True, index=True)
    project_id = fields.Many2one(related='transmittal_recipient_id.project_id', store=True, index=True)
    evidence_reference = fields.Char(groups=CONTROLLER)
    evidence_file = fields.Binary(attachment=True, groups=CONTROLLER)
    evidence_file_name = fields.Char(groups=CONTROLLER)
    evidence_checksum = fields.Char(groups=CONTROLLER)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Use a controlled communication action to record evidence.')

    def _append(self, values):
        target = self.sudo().with_context({'_gt_evidence': _EVIDENCE_CAP})
        return super(Evidence, target).create(values).with_env(self.env)

    def write(self, vals):
        raise AccessError('Communication evidence cannot be edited.')

    def unlink(self):
        raise AccessError('Communication evidence cannot be deleted.')

    def copy(self, default=None):
        raise AccessError('Communication evidence cannot be duplicated.')


class Acknowledgement(models.Model):
    _name = ACK
    _inherit = 'gt.drawing.evidence'
    _description = 'Drawing Acknowledgement'
    _rec_name = 'assignment_id'
    _order = 'id desc'

    assignment_id = fields.Many2one(ASSIGN, required=True, ondelete='restrict')
    drawing_id = fields.Many2one(related='assignment_id.drawing_id', store=True, index=True)
    revision_id = fields.Many2one(related='assignment_id.revision_id', store=True, index=True)
    acknowledgement_method = fields.Selection(METHODS, required=True)
    acknowledged_at = fields.Datetime(help='Only recorded for an authenticated portal confirmation.')
    acknowledgement_date = fields.Date(required=True)
    acknowledged_by_user_id = fields.Many2one('res.users', ondelete='restrict')
    recorded_by_user_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    recorded_at = fields.Datetime(required=True)
    recipient_name_snapshot = fields.Char(required=True)
    recipient_statement = fields.Text()
    comments = fields.Text(groups=CONTROLLER)
    late_acknowledgement = fields.Boolean()
    superseded_at_acknowledgement = fields.Boolean()
    evidence_file = fields.Binary(groups=MANAGER)
    evidence_file_name = fields.Char(groups=MANAGER)
    evidence_checksum = fields.Char(groups=MANAGER)
    evidence_reference = fields.Char(groups=MANAGER)
    _unique_receipt = models.Constraint('UNIQUE(assignment_id)', 'Receipt has already been acknowledged.')


class Assignment(models.Model):
    _inherit = ASSIGN

    acknowledgement_ids = fields.One2many(ACK, 'assignment_id', readonly=True)
    acknowledgement_status = fields.Selection(STATUS[:2] + [('done', 'Acknowledged')], compute='_receipt')
    acknowledgement_method = fields.Selection(METHODS, compute='_receipt')
    acknowledgement_date = fields.Date(compute='_receipt')
    overdue = fields.Boolean(compute='_receipt')
    historical_revision = fields.Boolean(compute='_receipt')
    drawing_number = fields.Char(related='transmittal_line_id.drawing_number_snapshot')
    revision_code = fields.Char(related='transmittal_line_id.revision_code_snapshot')
    issue_date = fields.Date(related='transmittal_id.issue_date')

    @api.depends('acknowledgement_ids', 'transmittal_id.state', 'transmittal_id.acknowledgement_required',
                 'transmittal_id.acknowledgement_due_date', 'issued_at', 'revision_id.state')
    def _receipt(self):
        for row in self:
            h, ack = row.transmittal_id, row.acknowledgement_ids
            pending = bool(row.issued_at and h.acknowledgement_required and h.state == 'issued' and not ack)
            row.acknowledgement_status = 'done' if ack else 'pending' if pending else 'none'
            row.acknowledgement_method = ack.acknowledgement_method
            row.acknowledgement_date = ack.acknowledgement_date
            row.overdue = bool(pending and h.acknowledgement_due_date < today(h.company_id))
            row.historical_revision = row.revision_id.state == 'superseded'

    @api.depends('partner_id', 'drawing_id', 'revision_id', 'issued_at')
    def _compute_display_name(self):
        for row in self:
            row.display_name = '%s / %s • %s' % (row.drawing_number or row.drawing_id.drawing_number,
                row.revision_code or row.revision_id.revision_code, row.partner_id.name)

    def _statement(self):
        return 'I acknowledge receipt of Drawing %s, Revision %s, issued under Transmittal %s.' % (
            self.drawing_number, self.revision_code, self.transmittal_id.name)

    def _check_issue(self, recipient, history=False):
        recipient.ensure_one()
        h = recipient.transmittal_id
        if (not self or not h.issued_at or h.state not in (('issued', 'cancelled') if history else ('issued',))
                or not recipient.issued_at or h.project_id.company_id != h.company_id
                or recipient.project_id != h.project_id or recipient.company_id != h.company_id):
            raise ValidationError('A valid issued transmittal and its assigned revisions are required.')
        for row in self:
            line, rev, drawing = row.transmittal_line_id, row.revision_id, row.drawing_id
            if (not row.issued_at or row.transmittal_recipient_id != recipient or row.partner_id != recipient.partner_id
                    or row.transmittal_id != h or line.transmittal_id != h or row.company_id != h.company_id
                    or row.project_id != h.project_id or line.drawing_id != drawing or line.revision_id != rev
                    or drawing.company_id != h.company_id or drawing.project_id != h.project_id
                    or rev.drawing_id != drawing or rev.state not in ('published', 'superseded')
                    or rev.revision_code != line.revision_code_snapshot or rev.file_checksum != line.file_checksum_snapshot
                    or (rev.state == 'published') != (drawing.current_revision_id == rev)):
                raise ValidationError('The selection does not match the exact issued assignments.')

    def _authorize(self, recipient, portal=False):
        h = recipient.transmittal_id
        if portal:
            if not recipient._portal_matches():
                raise AccessError('Unavailable assignment.')
            lock_records(h)
        else:
            h._lock()
            self.check_access('read')
            recipient.check_access('read')
        if h.state != 'issued' or not self or self.transmittal_recipient_id != recipient:
            raise ValidationError('Select assigned drawings on one active issue for this recipient.')
        self.drawing_id._lock()
        self._check_issue(recipient)

    def _acknowledge(self, recipient, wizard=None, comments=None):
        with self.env.cr.savepoint():
            if wizard:
                require_controller(self.env, manager=True)
            self._authorize(recipient, portal=not wizard)
            h = recipient.transmittal_id
            if not h.acknowledgement_required:
                raise ValidationError('Receipt confirmation is not required for this issue.')
            now = fields.Datetime.now()
            date = wizard.acknowledgement_date if wizard else today(h.company_id, now)
            extra = {}
            if wizard:
                check_date(h, date)
                extra = wizard._evidence(required=True)
                if self.acknowledgement_ids:
                    raise ValidationError('An assignment has already been acknowledged.')
            values = []
            for row in self.filtered(lambda a: not a.acknowledgement_ids):
                values.append(dict(extra, assignment_id=row.id, transmittal_recipient_id=recipient.id,
                    acknowledgement_method='manual' if wizard else 'portal', acknowledgement_date=date,
                    recorded_at=now, recorded_by_user_id=self.env.uid,
                    acknowledged_by_user_id=False if wizard else self.env.uid,
                    acknowledged_at=False if wizard else now, recipient_name_snapshot=recipient.recipient_name_snapshot,
                    recipient_statement=False if wizard else row._statement(),
                    comments=wizard.comments if wizard else comments, late_acknowledgement=date > h.acknowledgement_due_date,
                    superseded_at_acknowledgement=row.historical_revision))
            return self.env[ACK]._append(values) if values else self.env[ACK]


class Recipient(models.Model):
    _inherit = RECIPIENT

    acknowledgement_count = fields.Integer(compute='_progress')
    acknowledgement_progress = fields.Char(compute='_progress')
    acknowledgement_status = fields.Selection(STATUS, compute='_progress')
    pending_count = fields.Integer(compute='_progress')
    overdue = fields.Boolean(compute='_progress')
    portal_readiness = fields.Selection([('available', 'Portal Account Available'), ('missing', 'Portal Account Missing'),
                                         ('inactive', 'Portal Account Inactive')], compute='_readiness')
    purpose_label = fields.Char(compute='_purpose')

    @api.depends('transmittal_id.issue_purpose')
    def _purpose(self):
        for rec in self:
            rec.purpose_label = dict(PURPOSES).get(rec.transmittal_id.issue_purpose)

    @api.depends('assignment_ids.acknowledgement_ids', 'transmittal_id.state', 'transmittal_id.issued_at',
                 'transmittal_id.acknowledgement_required', 'transmittal_id.acknowledgement_due_date')
    def _progress(self):
        for rec in self:
            progress(rec, rec.transmittal_id)

    @api.depends('partner_id.user_ids.active', 'partner_id.user_ids.company_ids', 'partner_id.user_ids.group_ids',
                 'partner_id.active', 'partner_id.is_company', 'company_id')
    def _readiness(self):
        self.check_access('read')
        for rec in self:
            partner = rec.partner_id.sudo().with_context(active_test=False)
            users = partner.user_ids.filtered(lambda u: rec.company_id in u.company_ids and u._is_portal())
            rec.portal_readiness = ('missing' if not users or partner.is_company else
                                    'available' if partner.active and any(users.mapped('active')) else 'inactive')

    @api.model
    def _portal_domain(self):
        user = self.env.user.sudo()
        partner = user.partner_id
        if not user.active or not user._is_portal() or not partner.active or partner.is_company:
            return Domain.FALSE
        companies = user.company_ids
        if partner.company_id:
            companies &= partner.company_id
        return Domain([('company_id', 'in', companies.ids), ('partner_id', '=', partner.id),
                       ('issued_at', '!=', False), ('transmittal_id.state', 'in', ['issued', 'cancelled']),
                       ('transmittal_id.issued_at', '!=', False), ('assignment_ids.issued_at', '!=', False)])

    def _portal_matches(self):
        self.ensure_one()
        return self.sudo().search_count(self._portal_domain() & Domain('id', '=', self.id), limit=1)


class Header(models.Model):
    _inherit = HEADER

    acknowledgement_ids = fields.One2many(ACK, 'transmittal_id', readonly=True)
    acknowledgement_count = fields.Integer(compute='_progress')
    acknowledgement_progress = fields.Char(compute='_progress')
    acknowledgement_status = fields.Selection(STATUS, compute='_progress')
    pending_count = fields.Integer(compute='_progress')
    overdue = fields.Boolean(compute='_progress', search='_search_overdue')

    @api.depends('assignment_ids.acknowledgement_ids', 'state', 'issued_at',
                 'acknowledgement_required', 'acknowledgement_due_date')
    def _progress(self):
        for rec in self:
            progress(rec, rec)

    def _search_overdue(self, operator, value):
        if operator != 'in':
            return NotImplemented
        return progress_domain('overdue', self.env.companies)

    def _wizard(self, mode):
        self.ensure_one()
        require_controller(self.env, manager=mode == 'ack')
        self.check_access('write')
        self.project_id._check_drawing_access()
        if self.state != 'issued':
            raise ValidationError('Select an issued, non-cancelled transmittal.')
        return {'type': 'ir.actions.act_window', 'res_model': 'gt.drawing.acknowledge.wizard',
                'name': dict(MODES)[mode], 'view_mode': 'form', 'target': 'new',
                'context': {'default_transmittal_id': self.id, 'default_mode': mode}}

    def action_manual_acknowledgement(self):
        return self._wizard('ack')

    def action_manual_delivery(self):
        return self._wizard('delivery')


MODES = [('ack', 'Record Manual Acknowledgement'), ('delivery', 'Record Manual Delivery'),
         ('send', 'Send to Selected Recipients'), ('review', 'Review Uncertain Email')]


class CommunicationWizard(models.TransientModel):
    _name = 'gt.drawing.acknowledge.wizard'
    _description = 'Record Drawing Communication'

    mode = fields.Selection(MODES, default='ack', required=True)
    transmittal_id = fields.Many2one(HEADER, required=True, domain="[('state','=','issued')]")
    transmittal_recipient_id = fields.Many2one(RECIPIENT, domain="[('transmittal_id','=',transmittal_id)]")
    recipient_ids = fields.Many2many(RECIPIENT, 'gt_ack_wizard_recipient_rel', domain="[('transmittal_id','=',transmittal_id)]")
    assignment_ids = fields.Many2many(ASSIGN, 'gt_ack_wizard_assignment_rel', domain="[('transmittal_recipient_id','=',transmittal_recipient_id)]")
    acknowledgement_date = fields.Date()
    delivery_date = fields.Date()
    delivery_method = fields.Selection([('print', 'Printed copies'), ('handover', 'In-person handover'),
        ('external', 'External communication'), ('other', 'Other offline delivery'),
        ('confirmed', 'Delivery confirmed by external evidence')])
    evidence_reference = fields.Char()
    evidence_file = fields.Binary(attachment=False)
    evidence_file_name = fields.Char()
    comments = fields.Text()

    @api.onchange('transmittal_recipient_id')
    def _clear_assignments(self):
        self.assignment_ids = [Command.clear()]

    def _evidence(self, required=False):
        reference = (self.evidence_reference or '').strip()
        values = {'evidence_reference': reference}
        if not self.evidence_file:
            if required or len(reference) < 4:
                raise ValidationError('Attach a receipt.' if required else 'Provide an evidence file or meaningful reference.')
            return values
        name, raw = self.env['gt.drawing.revision']._validate_file(self.evidence_file, self.evidence_file_name)
        if name.rsplit('.', 1)[1].lower() not in ('pdf', 'png', 'jpg', 'jpeg'):
            raise ValidationError('Attach a PDF, PNG or JPEG receipt.')
        return dict(values, evidence_file=BinaryBytes(raw, filename=name),
                    evidence_file_name=name, evidence_checksum=sha256(raw).hexdigest())

    def action_confirm(self):
        self.ensure_one()
        self.check_access('read')
        require_controller(self.env, manager=self.mode == 'ack')
        h, rec = self.transmittal_id, self.transmittal_recipient_id
        if self.mode == 'send':
            if not self.recipient_ids:
                raise ValidationError('Select recipients.')
            return h._queue(self.recipient_ids)
        if not rec or rec.transmittal_id != h:
            raise ValidationError('Select the exact recipient of this transmittal.')
        if self.mode == 'review':
            reference = (self.evidence_reference or '').strip()
            if len(reference) < 4:
                raise ValidationError('Document your review of the uncertain outcome before retrying.')
            return h._queue(rec, review=reference)
        rows = self.assignment_ids
        if self.mode == 'ack':
            rows._acknowledge(rec, wizard=self)
        else:
            rows._authorize(rec)
            check_date(h, self.delivery_date)
            if not self.delivery_method:
                raise ValidationError('Choose how the drawings were delivered.')
            self.env[EVENT]._record(rec, rows, 'confirmed' if self.delivery_method == 'confirmed' else 'manual',
                actual_date=self.delivery_date, manual_method=dict(self._fields['delivery_method'].selection)[self.delivery_method],
                notes=self.comments, **self._evidence())
        return {'type': 'ir.actions.act_window_close'}
