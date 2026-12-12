from odoo import api, Command, fields, models
from odoo.exceptions import AccessError, ValidationError
from .drawing_distribution import require_controller, lock_records

PURPOSES = [('information', 'For Information'), ('review', 'For Review'), ('approval', 'For Approval'),
            ('construction', 'For Construction'), ('coordination', 'For Coordination'),
            ('as_built', 'As-Built'), ('tender', 'Tender'), ('other', 'Other')]
CONTROLLED = {'name', 'state', 'prepared_by_id', 'issued_by_id', 'issued_at', 'cancelled_by_id',
              'cancelled_at', 'cancellation_reason', 'review_required'}


class DrawingTransmittal(models.Model):
    _name = 'gt.drawing.transmittal'
    _description = 'Drawing Transmittal'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _check_company_auto = True
    _order = 'id desc'

    name = fields.Char(default='Draft', readonly=True, copy=False, index=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company, ondelete='restrict', index=True)
    project_id = fields.Many2one('project.project', required=True, check_company=True, ondelete='restrict', index=True,
                                 domain="[('company_id', '=', company_id)]")
    subject = fields.Char(required=True, tracking=True)
    issue_date = fields.Date(default=fields.Date.context_today)
    issue_purpose = fields.Selection(PURPOSES, required=True, default='information')
    state = fields.Selection([('draft', 'Draft'), ('issued', 'Issued'), ('cancelled', 'Cancelled')], default='draft', readonly=True, copy=False, index=True, tracking=True)
    prepared_by_id = fields.Many2one('res.users', readonly=True, copy=False, ondelete='restrict')
    issued_by_id = fields.Many2one('res.users', readonly=True, copy=False, ondelete='restrict')
    issued_at = fields.Datetime(readonly=True, copy=False)
    cancelled_by_id = fields.Many2one('res.users', readonly=True, copy=False, ondelete='restrict')
    cancelled_at = fields.Datetime(readonly=True, copy=False)
    cancellation_reason = fields.Text(readonly=True, copy=False)
    line_ids = fields.One2many('gt.drawing.transmittal.line', 'transmittal_id', copy=False)
    recipient_ids = fields.One2many('gt.drawing.transmittal.recipient', 'transmittal_id', copy=False)
    assignment_ids = fields.One2many('gt.drawing.transmittal.assignment', 'transmittal_id', copy=False)
    drawing_count = fields.Integer(compute='_compute_counts')
    recipient_count = fields.Integer(compute='_compute_counts')
    assignment_count = fields.Integer(compute='_compute_counts')
    acknowledgement_required = fields.Boolean()
    acknowledgement_due_date = fields.Date()
    remarks = fields.Text()
    internal_notes = fields.Text(groups='gt_drawing_transmittal_register.group_document_controller')
    review_required = fields.Boolean(default=True, readonly=True, copy=False)
    _issued_number = models.UniqueIndex("(company_id, name) WHERE name != 'Draft'")

    @api.depends('line_ids', 'recipient_ids', 'assignment_ids')
    def _compute_counts(self):
        for record in self:
            record.drawing_count = len(record.line_ids)
            record.recipient_count = len(record.recipient_ids)
            record.assignment_count = len(record.assignment_ids)

    @api.onchange('project_id')
    def _onchange_project(self):
        if self.project_id:
            self.company_id = self.project_id.company_id

    @api.constrains('company_id', 'project_id', 'subject', 'acknowledgement_due_date', 'issue_date')
    def _validate_header(self):
        for record in self:
            record.project_id._check_drawing_access()
            if record.company_id != record.project_id.company_id:
                raise ValidationError('Transmittal project must belong to its company.')
            if not (record.subject or '').strip():
                raise ValidationError('A subject is required.')
            if record.acknowledgement_due_date and record.issue_date and record.acknowledgement_due_date < record.issue_date:
                raise ValidationError('Acknowledgement due date must not precede the issue date.')

    @api.model_create_multi
    def create(self, vals_list):
        require_controller(self.env)
        secured = []
        for original in vals_list:
            if CONTROLLED & original.keys():
                raise AccessError('Transmittal identity and lifecycle are server controlled.')
            vals = dict(original)
            project = self.env['project.project'].browse(vals.get('project_id') or self.env.context.get('default_project_id'))
            project._check_drawing_access()
            project._lock_drawing_ownership()
            vals.update(name='Draft', state='draft', prepared_by_id=self.env.uid, issued_by_id=False, issued_at=False,
                        cancelled_by_id=False, cancelled_at=False, cancellation_reason=False, review_required=True)
            secured.append(vals)
        records = super().create(secured)
        for record in records:
            record._message_log(body='Draft transmittal created; review drawings and recipient assignments before issuance.')
        return records

    def _lock(self):
        require_controller(self.env)
        self.check_access('write')
        lock_records(self)
        self.project_id._check_drawing_access()

    def _draft(self):
        self._lock()
        if any(r.state != 'draft' for r in self):
            raise ValidationError('Only draft transmittals can be edited.')

    def _mark_review(self):
        super().write({'review_required': True})

    def write(self, vals):
        self._draft()
        if CONTROLLED & vals.keys():
            raise AccessError('Use the controlled transmittal lifecycle actions.')
        if {'project_id', 'company_id'} & vals.keys():
            raise AccessError('Transmittal ownership is permanent; prepare a new draft for another project.')
        return super().write(vals)

    def unlink(self):
        self._draft()
        # Explicitly invoke child guards rather than relying on SQL cascades.
        self.assignment_ids.unlink()
        self.recipient_ids.unlink()
        self.line_ids.unlink()
        return super().unlink()

    def copy(self, default=None):
        raise AccessError('Use Duplicate as Draft to recalculate current revisions and eligibility.')

    def action_prepare_recipients(self):
        self.ensure_one()
        with self.env.cr.savepoint():
            self._draft()
            self.assignment_ids.unlink()
            self.recipient_ids.unlink()
            eligible = self.env['gt.drawing.distribution']._for_drawings(self.line_ids.drawing_id)
            distributions = self.env['gt.drawing.distribution'].browse(sorted({r.id for values in eligible.values() for r in values}))
            recipients = {}
            for distribution in distributions:
                recipient = self.env['gt.drawing.transmittal.recipient'].create({
                    'transmittal_id': self.id, 'distribution_id': distribution.id})
                recipients[distribution.id] = recipient
            values = [{'transmittal_id': self.id, 'transmittal_line_id': line.id,
                       'transmittal_recipient_id': recipients[distribution.id].id}
                      for line in self.line_ids for distribution in eligible.get(line.drawing_id.id, [])]
            if values:
                self.env['gt.drawing.transmittal.assignment'].create(values)
            super().write({'review_required': True})
            missing = self.line_ids.filtered(lambda line: not eligible.get(line.drawing_id.id))
            self._message_log(body='Recipients and scoped assignments prepared. Drawings without eligible recipients: %s.' % len(missing))
        return True

    def action_refresh_revisions(self):
        self.ensure_one()
        with self.env.cr.savepoint():
            self._draft()
            self.line_ids.drawing_id._lock()
            for line in self.line_ids:
                revision = line.drawing_id.current_revision_id
                if not revision or revision.state != 'published':
                    raise ValidationError('Every selected drawing needs a current published revision.')
                line.write({'revision_id': revision.id})
            super().write({'review_required': True})
            self._message_log(body='Draft revisions refreshed. Explicit review is required before issuance.')
        return True

    def action_review_revisions(self):
        self.ensure_one()
        self._draft()
        self.line_ids._validate_current()
        super().write({'review_required': False})
        self._message_log(body='Drawing revisions and recipient assignments explicitly reviewed.')
        return True

    def action_issue(self):
        self.ensure_one()
        with self.env.cr.savepoint():
            self._lock()
            if self.state == 'issued':
                return True
            if self.state != 'draft':
                raise ValidationError('Cancelled transmittals cannot be issued.')
            # Same ordered drawing fence as revision publication. Child changes
            # all lock the header first, so membership cannot change underneath us.
            self.line_ids.drawing_id._lock()
            distributions = self.recipient_ids.distribution_id
            lock_records(distributions)
            lock_records(distributions.partner_id)
            self.line_ids.invalidate_recordset()
            self.recipient_ids.invalidate_recordset()
            if not self.line_ids or not self.recipient_ids or not self.assignment_ids:
                raise ValidationError('Issuance requires drawings, recipients and scoped assignments.')
            if self.review_required:
                raise ValidationError('Review and confirm the selected revisions and assignments before issuance.')
            self._validate_header()
            if not self.issue_date or self.issue_date > fields.Date.context_today(self) or not self.issue_purpose:
                raise ValidationError('A valid issue purpose and an issue date no later than today are required.')
            if self.acknowledgement_required and not self.acknowledgement_due_date:
                raise ValidationError('Acknowledgement requires a due date.')
            self.line_ids._validate_current()
            for line in self.line_ids:
                line.revision_id._check_integrity()
            self.recipient_ids._validate_recipient()
            self.assignment_ids._validate_assignment()
            if set(self.assignment_ids.transmittal_line_id.ids) != set(self.line_ids.ids):
                raise ValidationError('Every drawing must have at least one intended recipient.')
            if set(self.assignment_ids.transmittal_recipient_id.ids) != set(self.recipient_ids.ids):
                raise ValidationError('Every recipient must have at least one assigned drawing.')
            sequence = self.env['ir.sequence'].sudo().search([
                ('code', '=', 'gt.drawing.transmittal'), ('company_id', '=', self.company_id.id),
                ('active', '=', True)], limit=2)
            if len(sequence) != 1:
                raise ValidationError('Configure exactly one active transmittal sequence for this company.')
            name = sequence.with_context(ir_sequence_date=self.issue_date).next_by_id(sequence_date=self.issue_date)
            if not name or name == 'Draft':
                raise ValidationError('The company transmittal sequence did not produce a formal reference.')
            now = fields.Datetime.now()
            self.line_ids._freeze()
            self.recipient_ids._freeze(now)
            from .drawing_transmittal_children import TransmittalChild
            # Odoo timestamps have second precision. Assignment IDs reflect
            # draft creation order. The ordered drawing locks serialize issues.
            previous = self.assignment_ids.search([
                ('drawing_id', 'in', self.line_ids.drawing_id.ids), ('issued_at', '=', now)],
                order='issue_order desc nulls last', limit=1)
            super(TransmittalChild, self.assignment_ids).write({
                'issued_at': now, 'issue_order': (previous.issue_order or 0) + 1})
            super().write({'name': name, 'issued_by_id': self.env.uid, 'issued_at': now, 'state': 'issued'})
            self._message_log(body='Formal transmittal %s issued: %s drawings, %s recipients, %s assignments. Actor %s; timestamp %s. Issuance does not confirm delivery or acknowledgement.' % (
                name, self.drawing_count, self.recipient_count, self.assignment_count, self.env.uid, now))
        return True

    def action_cancel(self):
        self.ensure_one()
        require_controller(self.env, manager=True)
        self._lock()
        if self.state not in ('draft', 'issued'):
            raise ValidationError('This transmittal is already cancelled.')
        return {'type': 'ir.actions.act_window', 'res_model': 'gt.drawing.cancel.transmittal.wizard',
                'name': 'Cancel Transmittal', 'view_mode': 'form', 'target': 'new',
                'context': {'default_transmittal_id': self.id}}

    def _cancel(self, reason):
        self.ensure_one()
        require_controller(self.env, manager=True)
        self._lock()
        if self.state not in ('draft', 'issued') or not (reason or '').strip():
            raise ValidationError('A reason and a draft or issued transmittal are required.')
        previous = self.state
        now = fields.Datetime.now()
        super().write({'state': 'cancelled', 'cancellation_reason': reason.strip(),
                       'cancelled_by_id': self.env.uid, 'cancelled_at': now})
        self._message_log(body='Transmittal cancelled from %s by user %s at %s. Reason: %s. Cancellation does not recall copies already received.' % (previous, self.env.uid, now, reason.strip()))

    def action_duplicate_as_draft(self):
        self.ensure_one()
        require_controller(self.env)
        self.check_access('read')
        self.project_id._check_drawing_access()
        with self.env.cr.savepoint():
            drawings = self.line_ids.drawing_id.filtered(lambda d: d.active and d.current_revision_id and d.current_revision_id.state == 'published')
            draft = self.create({'company_id': self.company_id.id, 'project_id': self.project_id.id,
                'subject': self.subject, 'issue_purpose': self.issue_purpose, 'remarks': self.remarks,
                'acknowledgement_required': self.acknowledgement_required,
                'line_ids': [Command.create({'drawing_id': d.id, 'revision_id': d.current_revision_id.id}) for d in drawings]})
            draft.action_prepare_recipients()
            # Preserve the original selected audience where still eligible.
            excluded = draft.recipient_ids.filtered(lambda r: r.partner_id not in self.recipient_ids.partner_id)
            excluded.assignment_ids.unlink()
            excluded.unlink()
            draft._message_log(body='Duplicated as draft from %s. Excluded drawings: %s; excluded original recipients: %s. Review required.' % (
                self.name, len(self.line_ids) - len(drawings), len(self.recipient_ids.partner_id - draft.recipient_ids.partner_id)))
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': draft.id, 'view_mode': 'form'}
