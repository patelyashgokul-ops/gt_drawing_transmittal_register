from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from collections import defaultdict

PREFIX = 'gt_drawing_transmittal_register.'
ROLES = [(key, label) for key, label in (
    ('client', 'Client'), ('architect', 'Architect'), ('consultant', 'Consultant'),
    ('project_manager', 'Project Manager'), ('site_engineer', 'Site Engineer'),
    ('main_contractor', 'Main Contractor'), ('subcontractor', 'Subcontractor'),
    ('supplier', 'Supplier'), ('controller', 'Document Controller'), ('other', 'Other'))]


def require_controller(env, manager=False):
    group = 'group_drawing_manager' if manager else 'group_document_controller'
    if not env.su and not env.user.has_group(PREFIX + group):
        raise AccessError('This operation requires an authorized Drawing Control role.')


def lock_records(records):
    """Fence changes under PostgreSQL REPEATABLE READ, as Phase 1 does."""
    if not records:
        return
    records.check_access('read')
    records.flush_recordset()
    # Table names come only from registered model definitions, never RPC input.
    from odoo.tools import SQL
    records.env.cr.execute(SQL('SELECT id FROM %s WHERE id IN %s ORDER BY id FOR UPDATE',
                              SQL.identifier(records._table), tuple(records.ids)))
    records.env.cr.execute(SQL('UPDATE %s SET id = id WHERE id IN %s',
                              SQL.identifier(records._table), tuple(records.ids)))
    records.invalidate_recordset()


class DrawingDistribution(models.Model):
    _name = 'gt.drawing.distribution'
    _description = 'Project Drawing Distribution'
    _inherit = ['mail.thread']
    _rec_name = 'partner_id'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company, ondelete='restrict', index=True)
    project_id = fields.Many2one('project.project', required=True, check_company=True, ondelete='restrict', index=True,
                                 domain="[('company_id', '=', company_id)]")
    partner_id = fields.Many2one('res.partner', required=True, check_company=True, ondelete='restrict', index=True,
                                 domain="[('company_id', 'in', [False, company_id]), ('active', '=', True)]")
    recipient_role = fields.Selection(ROLES, required=True, default='other', tracking=True)
    discipline_ids = fields.Many2many('gt.drawing.discipline', check_company=True, domain="[('company_id', '=', company_id)]")
    distribution_scope = fields.Selection([('all', 'All Project Drawings'), ('disciplines', 'Selected Disciplines'),
                                          ('drawings', 'Selected Drawings')], required=True, default='all', tracking=True)
    drawing_ids = fields.Many2many('gt.drawing.register', check_company=True,
                                   domain="[('project_id', '=', project_id), ('company_id', '=', company_id)]")
    responsible_user_id = fields.Many2one('res.users', check_company=True, default=lambda s: s.env.user,
                                         domain="[('share', '=', False), ('company_ids', 'in', company_id)]")
    effective_from = fields.Date(tracking=True)
    effective_to = fields.Date(tracking=True)
    email = fields.Char(help='Optional distribution email override; blank uses the exact contact email.', tracking=True)
    active = fields.Boolean(default=True, tracking=True)
    notes = fields.Text()
    _contact_unique = models.Constraint('UNIQUE(project_id, partner_id)', 'This project already has a distribution for this contact; update or reactivate it.')

    @api.onchange('project_id')
    def _onchange_project(self):
        if self.project_id:
            self.company_id = self.project_id.company_id
            self.drawing_ids = self.drawing_ids.filtered(lambda d: d.project_id == self.project_id)

    @api.constrains('company_id', 'project_id', 'partner_id', 'discipline_ids', 'drawing_ids',
                    'distribution_scope', 'effective_from', 'effective_to')
    def _validate_distribution(self):
        for record in self:
            record.project_id._check_drawing_access()
            record.discipline_ids._lock_drawing_ownership()
            record.partner_id.check_access('read')
            if record.company_id != record.project_id.company_id or (
                    record.partner_id.company_id and record.partner_id.company_id != record.company_id):
                raise ValidationError('Distribution project and contact must be company compatible.')
            if any(d.company_id != record.company_id for d in record.discipline_ids):
                raise ValidationError('Selected disciplines must belong to the company.')
            record.drawing_ids.check_access('read')
            if any(d.project_id != record.project_id or d.company_id != record.company_id for d in record.drawing_ids):
                raise ValidationError('Selected drawings must belong to this project and company.')
            if record.distribution_scope == 'disciplines' and not record.discipline_ids:
                raise ValidationError('Select at least one discipline.')
            if record.distribution_scope == 'drawings' and not record.drawing_ids:
                raise ValidationError('Select at least one drawing.')
            if record.effective_from and record.effective_to and record.effective_to < record.effective_from:
                raise ValidationError('Effective end date must not precede the start date.')

    @api.model
    def _eligible_domain(self, projects, on_date=None):
        today = on_date or fields.Date.context_today(self)
        return [('project_id', 'in', projects.ids), ('active', '=', True), ('partner_id.active', '=', True),
                '|', ('effective_from', '=', False), ('effective_from', '<=', today),
                '|', ('effective_to', '=', False), ('effective_to', '>=', today)]

    @api.model
    def _for_drawings(self, drawings, on_date=None):
        """The single required-recipient calculation, reused by every workflow."""
        drawings.check_access('read')
        if not on_date:
            from .communication import today
            return {key: values for company, group in drawings.grouped('company_id').items()
                    for key, values in self._for_drawings(group, today(company)).items()}
        records = self.search(self._eligible_domain(drawings.project_id, on_date)) if drawings else self.browse()
        records.project_id.fetch(['active'])
        records.partner_id.fetch(['company_id', 'active'])
        all_project, disciplines, selected = defaultdict(set), defaultdict(set), defaultdict(set)
        for record in records:
            if record.distribution_scope == 'all':
                all_project[record.project_id.id].add(record.id)
            elif record.distribution_scope == 'disciplines':
                for discipline in record.discipline_ids:
                    disciplines[(record.project_id.id, discipline.id)].add(record.id)
            else:
                for drawing in record.drawing_ids:
                    selected[drawing.id].add(record.id)
        return {drawing.id: self.browse(sorted(all_project[drawing.project_id.id] |
                disciplines[(drawing.project_id.id, drawing.discipline_id.id)] | selected[drawing.id]
            )).filtered(lambda r: r._allows(drawing, on_date)) for drawing in drawings}

    def _allows(self, drawing, on_date=None):
        self.ensure_one()
        from .communication import today as business_date
        today = on_date or business_date(self.company_id)
        return bool(self.project_id.active and self.active and self.partner_id.active and drawing.active and
                    self.project_id == drawing.project_id and self.company_id == drawing.company_id and
                    (not self.partner_id.company_id or self.partner_id.company_id == self.company_id) and
                    (not self.effective_from or self.effective_from <= today) and
                    (not self.effective_to or self.effective_to >= today) and
                    (self.distribution_scope == 'all' or
                     self.distribution_scope == 'disciplines' and drawing.discipline_id in self.discipline_ids or
                     self.distribution_scope == 'drawings' and drawing in self.drawing_ids))

    def _lock_owners(self, vals_list):
        defaults = self.default_get(['project_id', 'partner_id'])
        project_ids = set(self.project_id.ids)
        partner_ids = set(self.partner_id.ids)
        for vals in vals_list:
            project_ids.add(vals.get('project_id', defaults.get('project_id')))
            partner_ids.add(vals.get('partner_id', defaults.get('partner_id')))
        projects = self.env['project.project'].browse(sorted(project_ids - {None, False}))
        projects._check_drawing_access()
        projects._lock_drawing_ownership()
        self._lock_scope(vals_list)
        lock_records(self.env['res.partner'].browse(sorted(partner_ids - {None, False})))

    def _lock_scope(self, vals_list):
        defaults = self.default_get(['drawing_ids', 'discipline_ids']) if not self else {}
        for name, model in (('drawing_ids', 'gt.drawing.register'), ('discipline_ids', 'gt.drawing.discipline')):
            ids = set(self.mapped(name).ids)
            for vals in vals_list:
                for command in vals.get(name, defaults.get(name, [])) or []:
                    if command[0] == 6:
                        ids.update(command[2])
                    elif command[0] in (1, 2, 3, 4):
                        ids.add(command[1])
            records = self.env[model].browse(sorted(ids))
            records.check_access('read')
            if name == 'drawing_ids':
                records._lock()
            else:
                records._lock_drawing_ownership()

    @api.model_create_multi
    def create(self, vals_list):
        require_controller(self.env)
        self._lock_owners(vals_list)
        records = super().create(vals_list)
        for record in records:
            record._message_log(body='Distribution configuration created.')
        return records

    def write(self, vals):
        require_controller(self.env)
        self.check_access('write')
        if {'project_id', 'company_id', 'partner_id'} & vals.keys():
            raise AccessError('Distribution ownership and contact are permanent; archive and create another configuration.')
        self.project_id._lock_drawing_ownership()
        # Match issue and preparation ordering before locking distribution rows.
        self.env['gt.drawing.register'].sudo().with_context(active_test=False).search([
            ('project_id', 'in', self.project_id.ids)])._lock()
        self._lock_scope([vals])
        lock_records(self)
        result = super().write(vals)
        for record in self:
            record._message_log(body='Distribution configuration updated.')
        return result

    def unlink(self):
        require_controller(self.env)
        self.check_access('unlink')
        self.project_id._lock_drawing_ownership()
        lock_records(self)
        return super().unlink()



