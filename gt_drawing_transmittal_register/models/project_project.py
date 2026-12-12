from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


class ProjectProject(models.Model):
    _inherit = 'project.project'

    drawing_user_ids = fields.Many2many('res.users', 'gt_drawing_project_user_rel', 'project_id', 'user_id',
        string='Drawing Authorized Users', domain="[('share', '=', False)]", copy=False)
    drawing_count = fields.Integer(compute='_compute_drawing_count', compute_sudo=False)
    drawing_ids = fields.One2many('gt.drawing.register', 'project_id', string='Drawings', copy=False)

    def _lock_drawing_ownership(self, flush_company=True):
        if not self:
            return
        self.check_access('read')
        if flush_company:
            self.flush_recordset(['company_id'])
        # Serialize owner changes while allowing foreign-key checks from
        # publication and reminders already holding a drawing lock.
        self.env.cr.execute('SELECT id FROM project_project WHERE id IN %s ORDER BY id FOR NO KEY UPDATE', [tuple(self.ids)])
        self.env.cr.execute('UPDATE project_project SET write_date = write_date WHERE id IN %s', [tuple(self.ids)])
        if flush_company:
            self.invalidate_recordset(['company_id'])

    @api.depends('account_id.company_id', 'partner_id.company_id')
    def _compute_company_id(self):
        # Native Project can derive its company from an analytic account.
        # That computation does not pass through project.write(company_id=...).
        # Use the same ownership fence before computing, without recursively
        # flushing the very field currently being computed.
        persistent = self.filtered(lambda project: isinstance(project.id, int))
        persistent._lock_drawing_ownership(flush_company=False)
        super()._compute_company_id()
        for project in persistent:
            if self.env['gt.drawing.register'].sudo().with_context(active_test=False).search_count([
                    ('project_id', '=', project.id), ('company_id', '!=', project.company_id.id)], limit=1):
                raise ValidationError('A computed project company cannot change drawing ownership.')

    def _check_drawing_access(self):
        self.check_access('read')
        for project in self:
            if not project.company_id or project.company_id not in self.env.companies:
                raise AccessError('Drawings require a project owned by an allowed company.')
            if not self.env.su and (not self.env.user._is_internal() or (
                    self.env.user not in project.drawing_user_ids and project.user_id != self.env.user)):
                raise AccessError('You are not authorized for drawings in this project.')

    def write(self, vals):
        if 'drawing_user_ids' in vals and not self.env.su:
            self.check_access('write')
            if not self.env.user.has_group('project.group_project_manager'):
                raise AccessError('Only project administrators can assign drawing access.')
        if 'company_id' in vals:
            self.check_access('write')
            self._lock_drawing_ownership()
            # Existence-only sudo prevents a hidden drawing from losing its historical owner.
            for project in self:
                if project.company_id.id != vals['company_id'] and self.env['gt.drawing.register'].sudo().with_context(active_test=False).search_count([('project_id', '=', project.id)], limit=1):
                    raise ValidationError('A project containing drawings cannot change company.')
        return super().write(vals)

    @api.depends_context('uid', 'allowed_company_ids')
    @api.depends('drawing_ids', 'drawing_ids.active', 'drawing_user_ids', 'user_id')
    def _compute_drawing_count(self):
        drawing = self.env['gt.drawing.register']
        counts = dict(drawing._read_group([('project_id', 'in', self.ids)], ['project_id'], ['__count'])) if drawing.has_access('read') else {}
        for project in self:
            project.drawing_count = counts.get(project, 0)

    def action_open_drawings(self):
        self.ensure_one()
        self._check_drawing_access()
        self.env['gt.drawing.register'].check_access('read')
        return {'type': 'ir.actions.act_window', 'name': 'Drawings', 'res_model': 'gt.drawing.register',
                'view_mode': 'list,form', 'domain': [('project_id', '=', self.id)],
                'context': {'default_project_id': self.id, 'default_company_id': self.company_id.id}}
