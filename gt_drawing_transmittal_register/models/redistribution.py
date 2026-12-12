"""Reviewed exact assignment selection and immutable preparation history."""
from odoo import api, Command, fields, models
from odoo.exceptions import AccessError, ValidationError

from .communication import ASSIGN, HEADER, RECIPIENT, today
from .drawing_distribution import lock_records, require_controller
from .drawing_transmittal import PURPOSES
from .recipient_status import DETAIL, DRAWING, HISTORY, REVISION, STATUS, WIZ

_PREVIEW = object()
_REFRESH = object()
REASONS = [('missing', 'Initial Distribution Required'), ('outdated', 'Updated Revision Distribution Required'),
           ('cancelled', 'Current Revision Issue Cancelled'), ('excluded', 'Excluded')]


class Redistribution(models.Model):
    _name = HISTORY
    _description = 'Redistribution History'
    _inherit = 'gt.drawing.controlled'
    _order = 'id desc'
    _unique_origin = models.Constraint('UNIQUE(generated_transmittal_id)', 'A draft has only one origin.')

    name = fields.Char(required=True)
    prepared_by_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    prepared_at = fields.Datetime(required=True)
    reason = fields.Text(required=True)
    line_ids = fields.One2many(DETAIL, 'redistribution_id')
    generated_transmittal_id = fields.Many2one(HEADER, ondelete='set null')
    state = fields.Selection([('prepared', 'Prepared'), ('issued', 'Issued'), ('cancelled', 'Cancelled')],
                             compute='_lifecycle', store=True, index=True)
    issued_at = fields.Datetime(related='generated_transmittal_id.issued_at')
    cancelled_at = fields.Datetime()
    cancellation_reason = fields.Text()

    @api.depends('generated_transmittal_id.state')
    def _lifecycle(self):
        for record in self:
            state = record.generated_transmittal_id.state
            record.state = 'prepared' if state == 'draft' else state or 'cancelled'

    def _capture(self, assignments, positions):
        self.ensure_one()
        values = []
        for a in assignments:
            s = positions[a.drawing_id.id, a.partner_id.id]
            if a.revision_id != s.current_revision_id or not s.redistribution_required:
                raise ValidationError('Distribution changed. Review a new preview.')
            values.append(dict(redistribution_id=self.id, company_id=self.company_id.id, project_id=self.project_id.id,
                drawing_id=a.drawing_id.id, partner_id=a.partner_id.id, generated_assignment_id=a.id,
                previous_assignment_id=s.last_issued_assignment_id.id, previous_revision_id=s.last_issued_revision_id.id,
                target_revision_id=a.revision_id.id, exception_type=s.distribution_status,
                previous_revision_code_snapshot=s.last_issued_revision_id.revision_code,
                target_revision_code_snapshot=a.revision_id.revision_code, recipient_name_snapshot=a.partner_id.name,
                reserved=True))
        if values:
            self.env[DETAIL]._insert(values)


class RedistributionLine(models.Model):
    _name = DETAIL
    _inherit = 'gt.drawing.controlled'
    _description = 'Redistribution Target History'
    _rec_name = 'drawing_id'
    _reservation = models.UniqueIndex('(company_id, drawing_id, partner_id, target_revision_id) WHERE reserved')

    redistribution_id = fields.Many2one(HISTORY, required=True, ondelete='restrict', index=True)
    drawing_id = fields.Many2one(DRAWING, required=True, ondelete='restrict', index=True)
    partner_id = fields.Many2one('res.partner', required=True, ondelete='restrict', index=True)
    previous_revision_id = fields.Many2one(REVISION, ondelete='restrict')
    target_revision_id = fields.Many2one(REVISION, required=True, ondelete='restrict', index=True)
    previous_assignment_id = fields.Many2one(ASSIGN, ondelete='restrict')
    generated_assignment_id = fields.Many2one(ASSIGN, index=True, ondelete='set null')
    exception_type = fields.Selection(REASONS, required=True)
    previous_revision_code_snapshot = fields.Char()
    target_revision_code_snapshot = fields.Char(required=True)
    recipient_name_snapshot = fields.Char(required=True)
    reserved = fields.Boolean()
    released_reason = fields.Char()

    def _release(self, reason, detach=False):
        values = dict(reserved=False, released_reason=reason)
        if detach:
            values['generated_assignment_id'] = False
        if self:
            self._change(values)


class RedistributeWizard(models.TransientModel):
    _name = WIZ
    _description = 'Review Distribution Gaps'

    company_id = fields.Many2one('res.company', required=True, readonly=True)
    project_id = fields.Many2one('project.project', required=True, readonly=True)
    line_ids = fields.One2many(WIZ + '.line', 'wizard_id')
    subject = fields.Char(required=True)
    issue_purpose = fields.Selection(PURPOSES, required=True, default='information')
    issue_date = fields.Date(required=True)
    acknowledgement_required = fields.Boolean()
    acknowledgement_due_date = fields.Date()
    remarks = fields.Text()
    drawing_count = fields.Integer(compute='_totals')
    recipient_count = fields.Integer(compute='_totals')
    assignment_count = fields.Integer(compute='_totals')
    excluded_count = fields.Integer(compute='_totals')

    @api.depends('line_ids.selected')
    def _totals(self):
        for w in self:
            selected = w.line_ids.filtered(lambda l: l.selected and l.eligible)
            w.drawing_count = len(selected.drawing_id)
            w.recipient_count = len(selected.partner_id)
            w.assignment_count = len(selected)
            w.excluded_count = len(w.line_ids) - len(selected)

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('_preview') is not _PREVIEW:
            raise AccessError('Open a distribution preview from authorized records.')
        return super().create(vals_list)

    def write(self, vals):
        self.ensure_one()
        self.check_access('write')
        if vals.keys() - {'subject', 'issue_purpose', 'issue_date', 'acknowledgement_required',
                          'acknowledgement_due_date', 'remarks', 'line_ids'}:
            raise AccessError('Preview ownership cannot change.')
        for cmd in vals.get('line_ids', []):
            if cmd[0] != Command.UPDATE or cmd[1] not in self.line_ids.ids or cmd[2].keys() - {'selected'}:
                raise AccessError('Only select existing preview lines.')
        return super().write(vals)

    @api.model
    def _preview(self, source, initial=False):
        require_controller(self.env)
        source.check_access('read')
        if source._name == 'project.project':
            source.ensure_one()
            source._check_drawing_access()
            drawings = self.env[DRAWING].search([('project_id', '=', source.id)])
        else:
            drawings = source if source._name == DRAWING else source.drawing_id
        drawings.check_access('read')
        if len(drawings.project_id) != 1 or len(drawings.company_id) != 1:
            raise ValidationError('Select drawings from one project and one company.')
        project, company = drawings.project_id, drawings.company_id
        project._check_drawing_access()
        domain = [('drawing_id', 'in', drawings.ids)]
        if source._name == STATUS:
            domain.append(('id', 'in', source.ids))
        if initial:
            domain.append(('missing_distribution', '=', True))
        self.env[STATUS]._refresh(drawings)
        positions = self.env[STATUS].search(domain)
        lines = []
        for s in positions:
            eligible = s.redistribution_required and not s.prepared_draft_id
            lines.append(Command.create(dict(status_id=s.id, drawing_id=s.drawing_id.id, partner_id=s.partner_id.id,
                previous_revision_id=s.last_issued_revision_id.id, target_revision_id=s.current_revision_id.id,
                previous_assignment_id=s.last_issued_assignment_id.id, existing_draft_id=s.prepared_draft_id.id,
                exception_type=s.distribution_status if s.redistribution_required else 'excluded',
                eligible=eligible, selected=eligible, exclusion_reason=False if eligible else
                    'Review the existing draft' if s.prepared_draft_id else s.exception_reason)))
        if not lines:
            raise ValidationError('No matching recipients. Refresh the matrix and review distribution scope.')
        wizard = self.with_context({'allowed_company_ids': company.ids, '_preview': _PREVIEW}).create(dict(
            company_id=company.id, project_id=project.id, subject='Drawing distribution — ' + project.name,
            issue_date=today(company), line_ids=lines))
        return dict(type='ir.actions.act_window', res_model=WIZ, name='Review Distribution Gaps',
                    view_mode='form', target='new', res_id=wizard.id)

    def action_create_redistribution(self):
        self.ensure_one()
        require_controller(self.env)
        self.check_access('write')
        if self.create_uid != self.env.user or self.company_id not in self.env.companies:
            raise AccessError('Use your own preview in the selected company.')
        self.project_id._check_drawing_access()
        with self.env.cr.savepoint():
            clean = self.with_context({'allowed_company_ids': self.company_id.ids})
            return clean._generate()

    def _generate(self):
        lock_records(self)
        lines = self.line_ids.filtered('selected')
        if not lines or any(not l.eligible for l in lines):
            raise ValidationError('Select eligible assignments only. Review existing drafts if listed.')
        if self.acknowledgement_required and not self.acknowledgement_due_date:
            raise ValidationError('Set an acknowledgement deadline.')
        drawings = lines.drawing_id
        drawings.check_access('read')
        if drawings.project_id != self.project_id or drawings.company_id != self.company_id:
            raise ValidationError('The selection must belong to one project and company.')
        self.project_id._lock_drawing_ownership()
        self.env[STATUS]._refresh(drawings)
        positions = lines.status_id.exists()
        positions.check_access('read')
        by_pair = {(s.drawing_id.id, s.partner_id.id): s for s in positions}
        if len(by_pair) != len(lines):
            raise ValidationError('Selection changed. Reopen the preview.')
        lock_records(positions.distribution_id)
        lock_records(positions.partner_id)
        for line in lines:
            s = by_pair.get((line.drawing_id.id, line.partner_id.id))
            if (not s or not s.redistribution_required or s.current_revision_id != line.target_revision_id
                    or s.last_issued_assignment_id != line.previous_assignment_id or s.distribution_status != line.exception_type
                    or not s.distribution_id._allows(s.drawing_id, today(self.company_id))):
                raise ValidationError('Target, issue history or eligibility changed. Reopen the preview and review.')
            if s.prepared_draft_id:
                raise ValidationError('Equivalent draft exists. Reopen the preview to review the existing draft.')
        h = self.env[HEADER].create(dict(company_id=self.company_id.id, project_id=self.project_id.id,
            subject=self.subject, issue_date=self.issue_date, issue_purpose=self.issue_purpose, remarks=self.remarks,
            acknowledgement_required=self.acknowledgement_required, acknowledgement_due_date=self.acknowledgement_due_date,
            line_ids=[Command.create(dict(drawing_id=d.id, revision_id=d.current_revision_id.id)) for d in drawings]))
        recipients = self.env[RECIPIENT].create([dict(transmittal_id=h.id, distribution_id=r.id)
                                                 for r in positions.distribution_id])
        audience = {r.partner_id.id: r.id for r in recipients}
        targets = {l.drawing_id.id: l.id for l in h.line_ids}
        assignments = self.env[ASSIGN].create([dict(transmittal_id=h.id, transmittal_line_id=targets[d],
            transmittal_recipient_id=audience[p]) for d, p in by_pair])
        origin = self.env[HISTORY]._insert(dict(name=self.subject, company_id=self.company_id.id,
            project_id=self.project_id.id, prepared_by_id=self.env.uid, prepared_at=fields.Datetime.now(),
            reason=self.remarks or self.subject, generated_transmittal_id=h.id))
        origin._capture(assignments, by_pair)
        self.env[STATUS]._refresh(drawings)
        return dict(type='ir.actions.act_window', res_model=HEADER, name='Review Draft', view_mode='form', res_id=h.id)


class WizardLine(models.TransientModel):
    _name = WIZ + '.line'
    _description = 'Proposed Distribution'

    wizard_id = fields.Many2one(WIZ, required=True, ondelete='cascade')
    status_id = fields.Many2one(STATUS, readonly=True)
    drawing_id = fields.Many2one(DRAWING, required=True, readonly=True)
    partner_id = fields.Many2one('res.partner', required=True, readonly=True)
    previous_revision_id = fields.Many2one(REVISION, readonly=True)
    previous_assignment_id = fields.Many2one(ASSIGN, readonly=True)
    target_revision_id = fields.Many2one(REVISION, readonly=True)
    existing_draft_id = fields.Many2one(HEADER, readonly=True)
    exception_type = fields.Selection(REASONS, readonly=True)
    selected = fields.Boolean()
    eligible = fields.Boolean(readonly=True)
    exclusion_reason = fields.Char(readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('_preview') is not _PREVIEW:
            raise AccessError('Only reviewed records may be selected.')
        return super().create(vals_list)

    def write(self, vals):
        self.check_access('write')
        lock_records(self.wizard_id)
        if vals.keys() - {'selected'} or (vals.get('selected') and any(not l.eligible for l in self)):
            raise AccessError('Only eligible rows can be selected.')
        return super().write(vals)


class RedistributionHeader(models.Model):
    _inherit = HEADER

    def _origins(self):
        return self.env[HISTORY].sudo().search([('generated_transmittal_id', 'in', self.ids)])

    def _validate_targets(self, origin, refresh=False):
        drawings = self.line_ids.drawing_id
        self.env[STATUS]._refresh(drawings)
        positions = {(s.drawing_id.id, s.partner_id.id): s for s in self.env[STATUS].search([
            ('drawing_id', 'in', drawings.ids), ('redistribution_required', '=', True)])}
        reserved = {l.generated_assignment_id.id: l for l in origin.line_ids.filtered('reserved')}
        if not reserved or set(reserved) != set(self.assignment_ids.ids):
            raise ValidationError('Review the remaining assignments or prepare a new distribution.')
        for a in self.assignment_ids:
            line = reserved[a.id]
            s = positions.get((a.drawing_id.id, a.partner_id.id))
            if (not s or line.partner_id != a.partner_id or line.drawing_id != a.drawing_id
                    or line.target_revision_id != a.revision_id):
                raise ValidationError('Target already covered or ineligible. Review the remaining distribution gaps.')
            if refresh and s.prepared_draft_id and s.prepared_draft_id != self:
                raise ValidationError('Review the existing draft for the current revision.')
        return positions

    def action_refresh_revisions(self):
        self.ensure_one()
        with self.env.cr.savepoint():
            self._draft()
            origin = self._origins()
            if not origin:
                return super().action_refresh_revisions()
            positions = self._validate_targets(origin, refresh=True)
            changed = self.assignment_ids.filtered(lambda a: a.revision_id != a.drawing_id.current_revision_id)
            origin.line_ids.filtered(lambda l: l.reserved and l.generated_assignment_id in changed)._release(
                'Revision refreshed', detach=True)
            result = super(RedistributionHeader, self.with_context(_refresh_revision=_REFRESH)).action_refresh_revisions()
            origin._capture(changed, positions)
            self.env[STATUS]._refresh(self.line_ids.drawing_id)
            return result

    def action_prepare_recipients(self):
        self.ensure_one()
        self._draft()
        if self._origins():
            raise ValidationError('Keep the reviewed selection or prepare another distribution preview.')
        return super().action_prepare_recipients()

    def action_issue(self):
        self.ensure_one()
        with self.env.cr.savepoint():
            self._lock()
            origin = self._origins()
            if self.state == 'draft' and origin:
                self._validate_targets(origin)
            result = super().action_issue()
            origin.line_ids.filtered('reserved')._release('Issued')
            self.env[STATUS]._refresh(self.line_ids.drawing_id)
            return result

    def _cancel(self, reason):
        with self.env.cr.savepoint():
            self._lock()
            self.line_ids.drawing_id._lock()
            super()._cancel(reason)
            origin = self._origins()
            if origin:
                origin.line_ids.filtered('reserved')._release('Cancelled')
                origin._change(dict(cancelled_at=self.cancelled_at, cancellation_reason=self.cancellation_reason))
            self.env[STATUS]._refresh(self.line_ids.drawing_id)

    def unlink(self):
        with self.env.cr.savepoint():
            self._draft()
            origin = self._origins()
            if origin:
                origin.line_ids.filtered('reserved')._release('Draft removed', detach=True)
                origin._change(dict(generated_transmittal_id=False, cancelled_at=fields.Datetime.now(),
                                    cancellation_reason='Draft removed'))
            return super().unlink()


class RedistributionTarget(models.Model):
    _inherit = 'gt.drawing.transmittal.line'

    def write(self, vals):
        if {'revision_id', 'drawing_id'} & vals.keys():
            self.transmittal_id._draft()
            if self.transmittal_id._origins() and self.env.context.get('_refresh_revision') is not _REFRESH:
                raise AccessError('Use Refresh Revisions to update a redistribution target.')
        result = super().write(vals)
        if 'revision_id' in vals and self.env.context.get('_refresh_revision') is not _REFRESH:
            self.env[STATUS]._refresh(self.drawing_id)
        return result


class RedistributionAssignment(models.Model):
    _inherit = ASSIGN

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            rows = super().create(vals_list)
            if rows.transmittal_id._origins():
                raise AccessError('Additional pairs need a new distribution preview.')
            rows.drawing_id._lock()
            # Manual drafts participate in the same duplicate check.
            if len(rows) <= 80:
                self.env[STATUS]._refresh(rows.drawing_id)
            return rows

    def write(self, vals):
        self.transmittal_id._draft()
        if self.transmittal_id._origins():
            raise AccessError('Redistribution assignment identity cannot be edited.')
        drawings = self.drawing_id
        result = super().write(vals)
        self.env[STATUS]._refresh(drawings | self.drawing_id)
        return result

    def unlink(self):
        with self.env.cr.savepoint():
            self.transmittal_id._draft()
            drawings = self.drawing_id
            drawings._lock()
            self.env[DETAIL].sudo().search([('generated_assignment_id', 'in', self.ids),
                ('reserved', '=', True)])._release('Assignment removed', detach=True)
            result = super().unlink()
            self.env[STATUS]._refresh(drawings)
            return result




