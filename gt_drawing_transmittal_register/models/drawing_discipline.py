from odoo import api, fields, models
from odoo.exceptions import ValidationError


class DrawingDiscipline(models.Model):
    _name = 'gt.drawing.discipline'
    _description = 'Drawing Discipline'
    _order = 'sequence, code, id'
    _check_company_auto = True

    name = fields.Char(required=True)
    code = fields.Char(required=True, index=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, ondelete='restrict')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    _code_unique = models.Constraint('UNIQUE(company_id, code)', 'Discipline code must be unique per company.')

    @api.model_create_multi
    def create(self, vals_list):
        defaults = self.default_get(['name', 'code'])
        return super().create([self._normalize(dict(defaults, **vals)) for vals in vals_list])

    def _lock_drawing_ownership(self):
        if not self:
            return
        self.check_access('read')
        self.flush_recordset(['company_id'])
        self.env.cr.execute('SELECT id FROM gt_drawing_discipline WHERE id IN %s ORDER BY id FOR UPDATE', [tuple(self.ids)])
        self.env.cr.execute('UPDATE gt_drawing_discipline SET id = id WHERE id IN %s', [tuple(self.ids)])
        self.invalidate_recordset(['company_id'])

    def write(self, vals):
        if 'company_id' in vals:
            self.check_access('write')
            self._lock_drawing_ownership()
        if 'company_id' in vals and any(r.company_id.id != vals['company_id'] for r in self):
            if self.env['gt.drawing.register'].sudo().with_context(active_test=False).search_count([('discipline_id', 'in', self.ids)], limit=1):
                raise ValidationError('A referenced discipline cannot change company.')
        return super().write(self._normalize(vals))

    @api.model
    def _normalize(self, vals):
        vals = dict(vals)
        for key in ('name', 'code'):
            if key in vals:
                vals[key] = (vals[key] or '').strip()
                if not vals[key]:
                    raise ValidationError('Discipline name and code are required.')
        if 'code' in vals:
            vals['code'] = ''.join(vals['code'].split()).upper()
        return vals
