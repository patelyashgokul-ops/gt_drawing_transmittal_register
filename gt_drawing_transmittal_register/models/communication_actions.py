from odoo import api, fields, models

from .communication import ACK, ASSIGN, EVENT, HEADER, PENDING, PREFIX

ISSUED = [('issued_at', '!=', False)]


def open_history(record, model, domain):
    record.ensure_one()
    record.check_access('read')
    record.env[model].check_access('read')
    return {'type': 'ir.actions.act_window', 'name': record.env[model]._description, 'res_model': model,
            'view_mode': 'list' if model == ASSIGN else 'list,form', 'domain': domain}


class Header(models.Model):
    _inherit = HEADER

    def action_delivery_history(self):
        return open_history(self, EVENT, [('transmittal_id', '=', self.id)])

    def action_acknowledgements(self):
        return open_history(self, ACK, [('transmittal_id', '=', self.id)])

    def action_pending(self):
        return open_history(self, ASSIGN, PENDING + [('transmittal_id', '=', self.id)])


class Drawing(models.Model):
    _inherit = 'gt.drawing.register'

    issued_assignment_count = fields.Integer(compute='_issue_stats')
    acknowledgement_count = fields.Integer(compute='_issue_stats')
    issue_assignment_ids = fields.One2many(ASSIGN, 'drawing_id', readonly=True)

    @api.depends_context('uid', 'allowed_company_ids')
    @api.depends('issue_assignment_ids.issued_at', 'issue_assignment_ids.acknowledgement_ids')
    def _issue_stats(self):
        counts = dict(self.env[ASSIGN]._read_group(ISSUED + [('drawing_id', 'in', self.ids)], ['drawing_id'], ['__count']))
        receipts = dict(self.env[ACK]._read_group([('drawing_id', 'in', self.ids)], ['drawing_id'], ['__count']))
        for drawing in self:
            drawing.issued_assignment_count = counts.get(drawing, 0)
            drawing.acknowledgement_count = receipts.get(drawing, 0)

    def action_issued_assignments(self):
        return open_history(self, ASSIGN, ISSUED + [('drawing_id', '=', self.id)])

    def action_acknowledgements(self):
        return open_history(self, ACK, [('drawing_id', '=', self.id)])


class Revision(models.Model):
    _inherit = 'gt.drawing.revision'

    acknowledgement_ids = fields.One2many(ACK, 'revision_id', readonly=True)


class Project(models.Model):
    _inherit = 'project.project'

    pending_drawing_count = fields.Integer(compute='_pending_drawing', groups=PREFIX + 'group_drawing_viewer')

    @api.depends_context('uid', 'allowed_company_ids')
    @api.depends('transmittal_ids.state', 'transmittal_ids.assignment_ids.acknowledgement_ids', 'drawing_user_ids', 'user_id')
    def _pending_drawing(self):
        counts = dict(self.env[ASSIGN]._read_group(PENDING + [('project_id', 'in', self.ids)], ['project_id'], ['__count']))
        for project in self:
            project.pending_drawing_count = counts.get(project, 0)

    def action_pending_drawings(self):
        self._check_drawing_access()
        return open_history(self, ASSIGN, PENDING + [('project_id', '=', self.id)])
