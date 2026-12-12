from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import email_normalize
from .drawing_distribution import ROLES, require_controller
from .drawing_transmittal import PURPOSES


class TransmittalChild(models.AbstractModel):
    _name = 'gt.drawing.transmittal.child'
    _description = 'Protected Transmittal Detail'
    _check_company_auto = True

    transmittal_id = fields.Many2one('gt.drawing.transmittal', required=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='transmittal_id.company_id', store=True, index=True)
    project_id = fields.Many2one(related='transmittal_id.project_id', store=True, index=True)

    def _server_fields(self):
        return {'company_id', 'project_id', 'issued_at'} | {name for name in self._fields if name.endswith('_snapshot')}

    def _clean_create_context(self):
        return {key: value for key, value in self.env.context.items()
                if not (key.startswith('default_') and key[8:] in self._server_fields())}

    @api.model_create_multi
    def create(self, vals_list):
        require_controller(self.env)
        parents = self.env['gt.drawing.transmittal'].browse(sorted({
            vals.get('transmittal_id') or self.env.context.get('default_transmittal_id') for vals in vals_list} - {None, False}))
        parents._draft()
        if any(self._server_fields() & vals.keys() for vals in vals_list):
            raise AccessError('Snapshots and ownership metadata are server controlled.')
        records = super(TransmittalChild, self.with_context(self._clean_create_context())).create(vals_list)
        records.transmittal_id._draft()
        records.transmittal_id._mark_review()
        return records.with_env(self.env)

    def write(self, vals):
        require_controller(self.env)
        self.check_access('write')
        self.transmittal_id._draft()
        if (self._server_fields() | {'transmittal_id'}) & vals.keys():
            raise AccessError('Detail ownership and snapshots cannot be reassigned.')
        result = super().write(vals)
        self.transmittal_id.assignment_ids._validate_assignment()
        self.transmittal_id._mark_review()
        return result

    def unlink(self):
        require_controller(self.env)
        self.check_access('unlink')
        self.transmittal_id._draft()
        parents = self.transmittal_id
        result = super().unlink()
        parents._mark_review()
        return result

    def copy(self, default=None):
        raise AccessError('Use the transmittal Duplicate as Draft action.')


class TransmittalLine(models.Model):
    _name = 'gt.drawing.transmittal.line'
    _description = 'Transmittal Drawing Revision'
    _inherit = 'gt.drawing.transmittal.child'
    _order = 'sequence, id'
    _rec_name = 'drawing_id'

    sequence = fields.Integer(default=10)
    drawing_id = fields.Many2one('gt.drawing.register', required=True, ondelete='restrict', check_company=True, index=True,
                                 domain="[('project_id', '=', project_id), ('company_id', '=', company_id)]")
    revision_id = fields.Many2one('gt.drawing.revision', required=True, ondelete='restrict', check_company=True,
                                  domain="[('drawing_id', '=', drawing_id), ('state', '=', 'published')]")
    drawing_number_snapshot = fields.Char(readonly=True)
    drawing_title_snapshot = fields.Char(readonly=True)
    discipline_snapshot = fields.Char(readonly=True)
    revision_code_snapshot = fields.Char(readonly=True)
    revision_sequence_snapshot = fields.Integer(readonly=True)
    revision_date_snapshot = fields.Date(readonly=True)
    file_name_snapshot = fields.Char(readonly=True)
    file_checksum_snapshot = fields.Char(readonly=True)
    file_size_snapshot = fields.Integer(readonly=True)
    issue_purpose = fields.Selection(PURPOSES)
    remarks = fields.Text()
    stale = fields.Boolean(compute='_compute_stale')
    _drawing_unique = models.Constraint('UNIQUE(transmittal_id, drawing_id)', 'Each drawing may appear only once per transmittal.')

    @api.depends('revision_id', 'drawing_id.current_revision_id', 'revision_id.state', 'transmittal_id.state')
    def _compute_stale(self):
        for line in self:
            line.stale = line.transmittal_id.state == 'draft' and (line.revision_id != line.drawing_id.current_revision_id or line.revision_id.state != 'published')

    @api.onchange('drawing_id')
    def _onchange_drawing(self):
        self.revision_id = self.drawing_id.current_revision_id

    @api.constrains('drawing_id', 'revision_id', 'transmittal_id')
    def _validate_current(self):
        self.drawing_id.check_access('read')
        self.revision_id.check_access('read')
        for line in self:
            if line.drawing_id.project_id != line.project_id or line.drawing_id.company_id != line.company_id or line.revision_id.drawing_id != line.drawing_id:
                raise ValidationError('The revision must belong to this drawing, project and company.')
            if line.transmittal_id.state == 'draft' and (not line.drawing_id.active or line.revision_id.state != 'published' or line.revision_id != line.drawing_id.current_revision_id):
                raise ValidationError('Selected revision is no longer current and published. Refresh draft revisions and review before issuance.')

    def _freeze(self):
        for line in self:
            revision, drawing = line.revision_id, line.drawing_id
            super(TransmittalChild, line).write({
                'issue_purpose': line.issue_purpose or line.transmittal_id.issue_purpose,
                'drawing_number_snapshot': drawing.drawing_number, 'drawing_title_snapshot': drawing.name,
                'discipline_snapshot': drawing.discipline_id.name, 'revision_code_snapshot': revision.revision_code,
                'revision_sequence_snapshot': revision.revision_sequence, 'revision_date_snapshot': revision.revision_date,
                'file_name_snapshot': revision.file_name, 'file_checksum_snapshot': revision.file_checksum,
                'file_size_snapshot': revision.file_size})

    def unlink(self):
        self.transmittal_id._draft()
        self.env['gt.drawing.transmittal.assignment'].search([('transmittal_line_id', 'in', self.ids)]).unlink()
        return super().unlink()


class TransmittalRecipient(models.Model):
    _name = 'gt.drawing.transmittal.recipient'
    _description = 'Transmittal Recipient'
    _inherit = 'gt.drawing.transmittal.child'
    _rec_name = 'partner_id'

    distribution_id = fields.Many2one('gt.drawing.distribution', required=True, ondelete='restrict', check_company=True,
                                      domain="[('project_id', '=', project_id), ('company_id', '=', company_id)]")
    partner_id = fields.Many2one('res.partner', required=True, ondelete='restrict', check_company=True, index=True, readonly=True)
    recipient_name_snapshot = fields.Char(readonly=True)
    organization_name_snapshot = fields.Char(readonly=True)
    email_snapshot = fields.Char(readonly=True)
    recipient_role_snapshot = fields.Selection(ROLES, readonly=True)
    issued_at = fields.Datetime(readonly=True)
    assignment_ids = fields.One2many('gt.drawing.transmittal.assignment', 'transmittal_recipient_id')
    drawing_count = fields.Integer(compute='_compute_recipient')
    email_ready = fields.Boolean(compute='_compute_recipient')
    email = fields.Char(compute='_compute_recipient')
    recipient_role = fields.Selection(ROLES, compute='_compute_recipient')
    notes = fields.Text()
    _partner_unique = models.Constraint('UNIQUE(transmittal_id, partner_id)', 'Contact is already included in this transmittal.')

    def _server_fields(self):
        return super()._server_fields() | {'partner_id'}

    @api.model_create_multi
    def create(self, vals_list):
        if any('partner_id' in vals for vals in vals_list):
            raise AccessError('Recipient identity comes from the exact distribution contact.')
        # Parent create must still perform every guard. Supply identity only
        # through the ORM default, which is derived here from a checked relation.
        result = self.browse()
        with self.env.cr.savepoint():
            for original in vals_list:
                distribution = self.env['gt.drawing.distribution'].browse(original.get('distribution_id') or self.env.context.get('default_distribution_id'))
                distribution.check_access('read')
                vals = dict(original)
                require_controller(self.env)
                parent = self.env['gt.drawing.transmittal'].browse(vals.get('transmittal_id') or self.env.context.get('default_transmittal_id'))
                parent._draft()
                if self._server_fields() & vals.keys():
                    raise AccessError('Recipient snapshots are server controlled.')
                vals['partner_id'] = distribution.partner_id.id
                record = super(TransmittalChild, self.with_context(self._clean_create_context())).create(vals)
                record._validate_recipient()
                parent._mark_review()
                result |= record
        return result.with_env(self.env)

    def write(self, vals):
        if 'distribution_id' in vals:
            raise AccessError('Remove and add the recipient to select another distribution contact.')
        return super().write(vals)

    @api.depends('assignment_ids', 'distribution_id.email', 'distribution_id.recipient_role', 'partner_id.email',
                 'email_snapshot', 'recipient_role_snapshot', 'transmittal_id.state', 'issued_at')
    def _compute_recipient(self):
        for recipient in self:
            recipient.drawing_count = len(recipient.assignment_ids)
            email = recipient.email_snapshot if recipient.issued_at else recipient.distribution_id.email or recipient.partner_id.email
            recipient.email_ready = bool(email_normalize(email)) if email else False
            recipient.email = email
            recipient.recipient_role = recipient.recipient_role_snapshot if recipient.issued_at else recipient.distribution_id.recipient_role

    @api.constrains('distribution_id', 'partner_id', 'transmittal_id')
    def _validate_recipient(self):
        self.distribution_id.check_access('read')
        for recipient in self:
            distribution = recipient.distribution_id
            if distribution.partner_id != recipient.partner_id or distribution.project_id != recipient.project_id or distribution.company_id != recipient.company_id:
                raise ValidationError('Recipient must be the exact distribution contact for this company and project.')
            if recipient.transmittal_id.state == 'draft' and not any(distribution._allows(line.drawing_id) for line in recipient.transmittal_id.line_ids):
                raise ValidationError('Recipient distribution is inactive, expired or does not authorize any selected drawing.')

    def _freeze(self, now):
        for recipient in self:
            partner = recipient.partner_id
            super(TransmittalChild, recipient).write({
                'recipient_name_snapshot': partner.name,
                'organization_name_snapshot': partner.commercial_partner_id.name,
                'email_snapshot': recipient.distribution_id.email or partner.email,
                'recipient_role_snapshot': recipient.distribution_id.recipient_role, 'issued_at': now})

    def unlink(self):
        self.transmittal_id._draft()
        self.assignment_ids.unlink()
        return super().unlink()


class TransmittalAssignment(models.Model):
    _name = 'gt.drawing.transmittal.assignment'
    _description = 'Exact Recipient Revision Assignment'
    _inherit = 'gt.drawing.transmittal.child'

    transmittal_line_id = fields.Many2one('gt.drawing.transmittal.line', required=True, ondelete='restrict', index=True,
                                         domain="[('transmittal_id', '=', transmittal_id)]")
    transmittal_recipient_id = fields.Many2one('gt.drawing.transmittal.recipient', required=True, ondelete='restrict', index=True,
                                              domain="[('transmittal_id', '=', transmittal_id)]")
    drawing_id = fields.Many2one(related='transmittal_line_id.drawing_id', store=True, index=True)
    revision_id = fields.Many2one(related='transmittal_line_id.revision_id', store=True, index=True)
    partner_id = fields.Many2one(related='transmittal_recipient_id.partner_id', store=True, index=True)
    issued_at = fields.Datetime(readonly=True)
    issue_order = fields.Integer(readonly=True, copy=False,
        help='Formal issue order for overlapping drawings issued in the same second.')
    _pair_unique = models.Constraint('UNIQUE(transmittal_recipient_id, transmittal_line_id)', 'This recipient is already assigned this drawing line.')

    def _server_fields(self):
        return super()._server_fields() | {'drawing_id', 'revision_id', 'partner_id', 'issue_order'}

    @api.constrains('transmittal_id', 'transmittal_line_id', 'transmittal_recipient_id')
    def _validate_assignment(self):
        self.transmittal_line_id.check_access('read')
        self.transmittal_recipient_id.check_access('read')
        for assignment in self:
            line, recipient = assignment.transmittal_line_id, assignment.transmittal_recipient_id
            if line.transmittal_id != assignment.transmittal_id or recipient.transmittal_id != assignment.transmittal_id:
                raise ValidationError('Assignments must use a line and recipient from the same transmittal.')
            if line.company_id != assignment.company_id or recipient.company_id != assignment.company_id or line.project_id != assignment.project_id or recipient.project_id != assignment.project_id:
                raise ValidationError('Assignment ownership must match its parent.')
            if line.revision_id.drawing_id != line.drawing_id:
                raise ValidationError('Assignment revision does not belong to its drawing.')
            if assignment.transmittal_id.state == 'draft' and not recipient.distribution_id._allows(line.drawing_id):
                raise ValidationError('This recipient is not authorized for the selected drawing.')
