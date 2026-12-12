from odoo import api, Command, fields, models
from odoo.exceptions import AccessError, ValidationError
from .drawing_distribution import require_controller
from .drawing_transmittal import PURPOSES


class PrepareTransmittal(models.TransientModel):
    _name = 'gt.drawing.prepare.transmittal.wizard'
    _description = 'Prepare Drawing Transmittal'

    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    project_id = fields.Many2one('project.project', required=True, domain="[('company_id', '=', company_id)]")
    drawing_ids = fields.Many2many('gt.drawing.register', required=True,
                                   domain="[('project_id', '=', project_id), ('company_id', '=', company_id)]")
    subject = fields.Char(required=True)
    issue_purpose = fields.Selection(PURPOSES, required=True, default='information')
    issue_date = fields.Date(default=fields.Date.context_today, required=True)
    acknowledgement_required = fields.Boolean()
    acknowledgement_due_date = fields.Date()
    recipient_selection_mode = fields.Selection([('all', 'All Eligible Required Recipients'),
        ('selected', 'Selected Eligible Recipients')], default='all', required=True)
    eligible_recipient_ids = fields.Many2many('gt.drawing.distribution', compute='_compute_eligible')
    recipient_ids = fields.Many2many('gt.drawing.distribution', 'gt_prepare_selected_distribution_rel',
                                    domain="[('id', 'in', eligible_recipient_ids)]")
    remarks = fields.Text()

    @api.model
    def default_get(self, names):
        require_controller(self.env)
        vals = super().default_get(names)
        if self.env.context.get('active_model') == 'gt.drawing.register' and self.env.context.get('active_ids'):
            drawings = self.env['gt.drawing.register'].browse(self.env.context['active_ids']).exists()
            drawings.check_access('read')
            drawings.project_id._check_drawing_access()
            if len(drawings.project_id) != 1 or len(drawings.company_id) != 1:
                raise ValidationError('Select drawings from exactly one project and company.')
            vals.update(drawing_ids=[Command.set(drawings.ids)], project_id=drawings.project_id.id,
                        company_id=drawings.company_id.id)
        return {key: value for key, value in vals.items() if key in names}

    @api.depends('drawing_ids')
    def _compute_eligible(self):
        for wizard in self:
            mapping = self.env['gt.drawing.distribution']._for_drawings(wizard.drawing_ids)
            wizard.eligible_recipient_ids = self.env['gt.drawing.distribution'].browse(sorted({r.id for values in mapping.values() for r in values}))

    @api.onchange('project_id')
    def _onchange_project(self):
        if self.project_id:
            self.company_id = self.project_id.company_id
            self.drawing_ids = self.drawing_ids.filtered(lambda d: d.project_id == self.project_id)
            self.recipient_ids = False

    def action_prepare(self):
        self.ensure_one()
        require_controller(self.env)
        self.check_access('read')
        self.project_id._check_drawing_access()
        self.drawing_ids.check_access('read')
        if not self.drawing_ids or any(d.project_id != self.project_id or d.company_id != self.company_id for d in self.drawing_ids):
            raise ValidationError('Select drawings belonging to this project and company only.')
        with self.env.cr.savepoint():
            self.drawing_ids._lock()
            if any(not d.active or not d.current_revision_id or d.current_revision_id.state != 'published' for d in self.drawing_ids):
                raise ValidationError('Every selected drawing must have a current published revision.')
            if self.recipient_selection_mode == 'selected':
                self.recipient_ids.check_access('read')
                if not self.recipient_ids or self.recipient_ids - self.eligible_recipient_ids:
                    raise ValidationError('Choose only currently eligible project distribution recipients.')
            draft = self.env['gt.drawing.transmittal'].create({
                'company_id': self.company_id.id, 'project_id': self.project_id.id, 'subject': self.subject,
                'issue_purpose': self.issue_purpose, 'issue_date': self.issue_date,
                'acknowledgement_required': self.acknowledgement_required,
                'acknowledgement_due_date': self.acknowledgement_due_date, 'remarks': self.remarks,
                'line_ids': [Command.create({'drawing_id': d.id, 'revision_id': d.current_revision_id.id}) for d in self.drawing_ids]})
            draft.action_prepare_recipients()
            if self.recipient_selection_mode == 'selected':
                excluded = draft.recipient_ids.filtered(lambda r: r.distribution_id not in self.recipient_ids)
                excluded.unlink()
            assigned = draft.assignment_ids.drawing_id
            missing = self.drawing_ids - assigned
            if missing:
                draft._message_log(body='Draft requires attention: %s selected drawings have no eligible selected recipients.' % len(missing))
        return {'type': 'ir.actions.act_window', 'res_model': draft._name, 'res_id': draft.id, 'view_mode': 'form'}


class CancelTransmittal(models.TransientModel):
    _name = 'gt.drawing.cancel.transmittal.wizard'
    _description = 'Cancel Drawing Transmittal'

    transmittal_id = fields.Many2one('gt.drawing.transmittal', required=True, ondelete='cascade')
    reason = fields.Text(required=True)

    def action_confirm(self):
        self.ensure_one()
        require_controller(self.env, manager=True)
        self.check_access('read')
        with self.env.cr.savepoint():
            self.transmittal_id._cancel(self.reason)
        return {'type': 'ir.actions.act_window_close'}
