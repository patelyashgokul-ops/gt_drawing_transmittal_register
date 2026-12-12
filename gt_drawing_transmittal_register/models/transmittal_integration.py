from odoo import api, fields, models
from odoo.exceptions import ValidationError
from .drawing_distribution import require_controller, lock_records


def window(model, domain, project):
    return {'type': 'ir.actions.act_window', 'name': project.env[model]._description,
            'res_model': model, 'view_mode': 'list,form', 'domain': domain,
            'context': {'default_project_id': project.id, 'default_company_id': project.company_id.id}}


class DrawingIntegration(models.Model):
    _inherit = 'gt.drawing.register'

    distribution_ids = fields.Many2many('gt.drawing.distribution', compute='_compute_distribution', compute_sudo=False)
    required_recipient_count = fields.Integer(compute='_compute_distribution', compute_sudo=False)
    transmittal_count = fields.Integer(compute='_compute_transmittal_count', compute_sudo=False)
    transmittal_line_ids = fields.One2many('gt.drawing.transmittal.line', 'drawing_id')

    def write(self, vals):
        if {'project_id', 'company_id'} & vals.keys():
            self.check_access('write')
            self._lock()
            for drawing in self:
                if any(vals[k] != drawing[k].id for k in ('project_id', 'company_id') if k in vals) and self.env['gt.drawing.distribution'].sudo().with_context(active_test=False).search_count([('drawing_ids', 'in', drawing.ids)], limit=1):
                    raise ValidationError('Drawings selected in a distribution cannot change ownership.')
        return super().write(vals)

    def unlink(self):
        self.check_access('unlink')
        self._lock()
        if self.env['gt.drawing.distribution'].sudo().with_context(active_test=False).search_count([('drawing_ids', 'in', self.ids)], limit=1):
            raise ValidationError('Archive drawings selected in a distribution instead of deleting them.')
        return super().unlink()

    @api.depends_context('uid', 'allowed_company_ids')
    @api.depends('project_id', 'company_id', 'discipline_id', 'active',
        'project_id.distribution_ids', 'project_id.distribution_ids.active',
        'project_id.distribution_ids.distribution_scope', 'project_id.distribution_ids.drawing_ids',
        'project_id.distribution_ids.discipline_ids', 'project_id.distribution_ids.effective_from',
        'project_id.distribution_ids.effective_to', 'project_id.distribution_ids.partner_id.active',
        'project_id.distribution_ids.partner_id.company_id')
    def _compute_distribution(self):
        mapping = self.env['gt.drawing.distribution']._for_drawings(self)
        for drawing in self:
            drawing.distribution_ids = mapping.get(drawing.id, self.env['gt.drawing.distribution'])
            drawing.required_recipient_count = len(drawing.distribution_ids)

    @api.depends_context('uid', 'allowed_company_ids')
    @api.depends('transmittal_line_ids', 'transmittal_line_ids.transmittal_id.state')
    def _compute_transmittal_count(self):
        counts = dict(self.env['gt.drawing.transmittal.line']._read_group([('drawing_id', 'in', self.ids)], ['drawing_id'], ['__count']))
        for drawing in self:
            drawing.transmittal_count = counts.get(drawing, 0)

    def action_open_distribution(self):
        self.ensure_one()
        self.check_access('read')
        return window('gt.drawing.distribution', [('id', 'in', self.distribution_ids.ids)], self.project_id)

    def action_open_transmittals(self):
        self.ensure_one()
        self.check_access('read')
        return window('gt.drawing.transmittal', [('line_ids.drawing_id', '=', self.id)], self.project_id)

    def action_prepare_transmittal(self):
        require_controller(self.env)
        self.check_access('read')
        self.project_id._check_drawing_access()
        if not self or len(self.project_id) != 1 or len(self.company_id) != 1:
            raise ValidationError('Select drawings from one project and company.')
        return {'type': 'ir.actions.act_window', 'name': 'Prepare Transmittal',
                'res_model': 'gt.drawing.prepare.transmittal.wizard', 'view_mode': 'form', 'target': 'new',
                'context': {'active_model': self._name, 'active_ids': self.ids,
                    'default_project_id': self.project_id.id, 'default_company_id': self.company_id.id,
                    'default_drawing_ids': [(6, 0, self.ids)]}}


class ProjectIntegration(models.Model):
    _inherit = 'project.project'

    transmittal_count = fields.Integer(compute='_compute_distribution_counts', compute_sudo=False)
    distribution_contact_count = fields.Integer(compute='_compute_distribution_counts', compute_sudo=False)
    distribution_ids = fields.One2many('gt.drawing.distribution', 'project_id')
    transmittal_ids = fields.One2many('gt.drawing.transmittal', 'project_id')

    @api.depends_context('uid', 'allowed_company_ids')
    @api.depends('transmittal_ids', 'transmittal_ids.state', 'distribution_ids', 'distribution_ids.active',
        'distribution_ids.effective_from', 'distribution_ids.effective_to', 'distribution_ids.partner_id.active',
        'drawing_user_ids', 'user_id')
    def _compute_distribution_counts(self):
        transmittal = self.env['gt.drawing.transmittal']
        distribution = self.env['gt.drawing.distribution']
        transmittals = dict(transmittal._read_group([('project_id', 'in', self.ids)], ['project_id'], ['__count'])) if transmittal.has_access('read') else {}
        contacts = dict(distribution._read_group(distribution._eligible_domain(self), ['project_id'], ['__count'])) if distribution.has_access('read') else {}
        for project in self:
            project.transmittal_count = transmittals.get(project, 0)
            project.distribution_contact_count = contacts.get(project, 0)

    def action_open_transmittals(self):
        self.ensure_one()
        self._check_drawing_access()
        return window('gt.drawing.transmittal', [('project_id', '=', self.id)], self)

    def action_open_distribution(self):
        self.ensure_one()
        self._check_drawing_access()
        return window('gt.drawing.distribution', [('project_id', '=', self.id)], self)

    def _check_distribution_ownership(self):
        for project in self:
            for model in ('gt.drawing.distribution', 'gt.drawing.transmittal'):
                if self.env[model].sudo().with_context(active_test=False).search_count([
                        ('project_id', '=', project.id), ('company_id', '!=', project.company_id.id)], limit=1):
                    raise ValidationError('Project company cannot change controlled distribution or transmittal ownership.')

    def write(self, vals):
        if 'company_id' in vals:
            self._lock_drawing_ownership()
            for project in self:
                if vals['company_id'] != project.company_id.id:
                    for model in ('gt.drawing.distribution', 'gt.drawing.transmittal'):
                        if self.env[model].sudo().with_context(active_test=False).search_count([('project_id', '=', project.id)], limit=1):
                            raise ValidationError('A project with distribution or transmittal history cannot change company.')
        return super().write(vals)

    @api.depends('account_id.company_id', 'partner_id.company_id')
    def _compute_company_id(self):
        super()._compute_company_id()
        self.filtered(lambda p: isinstance(p.id, int))._check_distribution_ownership()


class PartnerIntegration(models.Model):
    _inherit = 'res.partner'

    def write(self, vals):
        if 'company_id' in vals:
            lock_records(self)
            # Existence-only elevation protects hidden history without disclosing it.
            for partner in self:
                if vals['company_id'] and self.env['gt.drawing.distribution'].sudo().with_context(active_test=False).search_count([
                        ('partner_id', '=', partner.id), ('company_id', '!=', vals['company_id'])], limit=1):
                    raise ValidationError('A distribution contact cannot move to an incompatible company.')
        return super().write(vals)


class PartnerMergeIntegration(models.TransientModel):
    _inherit = 'base.partner.merge.automatic.wizard'

    def _update_foreign_keys(self, src_partners, dst_partner):
        lock_records(src_partners | dst_partner)
        if self.env['gt.drawing.distribution'].sudo().with_context(active_test=False).search_count([
                ('partner_id', 'in', (src_partners | dst_partner).ids)], limit=1):
            raise ValidationError('Archive distribution contacts instead of merging their exact individual identities.')
        return super()._update_foreign_keys(src_partners, dst_partner)


class DisciplineIntegration(models.Model):
    _inherit = 'gt.drawing.discipline'

    def write(self, vals):
        if 'company_id' in vals:
            self._lock_drawing_ownership()
            for discipline in self:
                if vals['company_id'] != discipline.company_id.id and self.env['gt.drawing.distribution'].sudo().with_context(active_test=False).search_count([
                        ('discipline_ids', 'in', discipline.ids)], limit=1):
                    raise ValidationError('A distribution discipline cannot change company.')
        return super().write(vals)

    def unlink(self):
        self.check_access('unlink')
        self._lock_drawing_ownership()
        if self.env['gt.drawing.distribution'].sudo().with_context(active_test=False).search_count([('discipline_ids', 'in', self.ids)], limit=1):
            raise ValidationError('Archive disciplines selected in a distribution instead of deleting them.')
        return super().unlink()


class CompanyIntegration(models.Model):
    _inherit = 'res.company'

    def _ensure_transmittal_sequences(self):
        # Used during module data loading and standard company creation only.
        for company in self or self.sudo().search([]):
            sequence = self.env['ir.sequence'].sudo().with_context(active_test=False)
            if not sequence.search_count([('code', '=', 'gt.drawing.transmittal'), ('company_id', '=', company.id)], limit=1):
                sequence.create({'name': 'Drawing Transmittal', 'code': 'gt.drawing.transmittal',
                    'company_id': company.id, 'prefix': 'TRN/%(year)s/', 'padding': 5, 'implementation': 'standard'})

    @api.model_create_multi
    def create(self, vals_list):
        companies = super().create(vals_list)
        companies._ensure_transmittal_sequences()
        return companies
