"""Integration hooks and access-filtered smart button aggregations."""
from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .communication import ACK, EVENT, HEADER, PREFIX, PENDING, ASSIGN
from .communication_actions import open_history
from .drawing_distribution import require_controller
from .recipient_status import BATCH, DETAIL, DIST, DRAWING, FOLLOW, HISTORY, REVISION, STATUS, WIZ


def refresh_scope(env, domain):
    # Bulk changes beyond one interactive batch are caught by the daily sweep.
    drawings = env[DRAWING].sudo().with_context(active_test=False).search(domain, limit=BATCH + 1)
    if len(drawings) <= BATCH:
        env[STATUS]._refresh(drawings)


class Distribution(models.Model):
    _inherit = DIST

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        refresh_scope(self.env, [('project_id', 'in', records.project_id.ids)])
        return records

    def write(self, vals):
        result = super().write(vals)
        refresh_scope(self.env, [('project_id', 'in', self.project_id.ids)])
        return result

    def unlink(self):
        projects = self.project_id.ids
        result = super().unlink()
        refresh_scope(self.env, [('project_id', 'in', projects)])
        return result


class Contact(models.Model):
    _inherit = 'res.partner'

    def write(self, vals):
        result = super().write(vals)
        if {'active', 'company_id', 'name'} & vals.keys() and self.env.registry.ready:
            refresh_scope(self.env, [('project_id.distribution_ids.partner_id', 'in', self.ids)])
        return result


class Owner(models.Model):
    _inherit = 'res.users'

    def write(self, vals):
        result = super().write(vals)
        if {'active', 'group_ids', 'company_ids'} & vals.keys() and self.env.registry.ready:
            refresh_scope(self.env, ['|', '|', ('responsible_user_id', 'in', self.ids),
                ('project_id.user_id', 'in', self.ids), ('project_id.distribution_ids.responsible_user_id', 'in', self.ids)])
        return result


class Acknowledgement(models.Model):
    _inherit = ACK

    def _append(self, values):
        result = super()._append(values)
        self.env[STATUS]._refresh(result.sudo().drawing_id)
        return result


class Event(models.Model):
    _inherit = EVENT

    def _append(self, values):
        result = super()._append(values)
        self.env[STATUS]._refresh(result.sudo().assignment_ids.drawing_id)
        return result

    def _finish(self, status, failure_type=None, reason=None):
        result = super()._finish(status, failure_type, reason)
        self.env[STATUS]._refresh(self.sudo().assignment_ids.drawing_id)
        return result


def positions(field, flag):
    return STATUS, field, [(flag, '=', True)], '__count'


# One specification drives both grouped counts and their drill-down domains.
STATS = {
    DRAWING: {
        'outdated_count': (STATUS, 'drawing_id', [('outdated_exposure', '=', True), ('is_required_recipient', '=', True)], '__count'),
        'missing_count': positions('drawing_id', 'missing_distribution'),
        'current_ack_count': positions('drawing_id', 'current_revision_acknowledged'),
        'redistribution_count': positions('drawing_id', 'redistribution_required'),
        'history_count': (DETAIL, 'drawing_id', [], '__count'),
    },
    REVISION: {
        'issued_recipient_count': positions('current_revision_id', 'current_revision_issued'),
        'pending_distribution_count': positions('current_revision_id', 'redistribution_required'),
        'pending_receipt_count': (ASSIGN, 'revision_id', PENDING, '__count'),
        'history_count': (DETAIL, 'target_revision_id', [], '__count'),
    },
    'project.project': {
        'outdated_count': (STATUS, 'project_id', [('outdated_exposure', '=', True), ('is_required_recipient', '=', True)], '__count'),
        'missing_count': positions('project_id', 'missing_distribution'),
        'overdue_receipt_count': (ASSIGN, 'project_id', PENDING + [('overdue', '=', True)], '__count'),
        'open_followup_count': (FOLLOW, 'project_id', [('state', '=', 'open')], '__count'),
        'redistributed_count': (DETAIL, 'project_id', [('generated_assignment_id.issued_at', '!=', False)], 'drawing_id:count_distinct'),
    },
    HEADER: {
        'origin_count': (HISTORY, 'generated_transmittal_id', [], '__count'),
        'related_followup_count': (FOLLOW, 'transmittal_id', [], '__count'),
    },
}


def metrics(records, key):
    model, link, domain, aggregate = STATS[records._name][key]
    if key == 'overdue_receipt_count':
        from .communication import overdue_domain
        domain = list(overdue_domain(records.env.companies))
    return model, link, domain + [(link, 'in', records.ids)], aggregate


def statistics(records):
    for key in STATS[records._name]:
        model, link, domain, aggregate = metrics(records, key)
        target = records.env[model]
        counts = dict(target._read_group(domain, [link], [aggregate])) if target.has_access('read') else {}
        for record in records:
            record[key] = counts.get(record, 0)


def drilldown(self):
    self.ensure_one()
    self.check_access('read')
    key = self.env.context.get('drawing_metric')
    if key not in STATS[self._name]:
        raise ValidationError('Select a distribution metric.')
    model, link, domain, aggregate = metrics(self, key)
    if self._name == 'project.project':
        self._check_drawing_access()
    action = open_history(self, model, domain)
    if key == 'redistributed_count':
        action['context'] = {'group_by': 'drawing_id'}
    return action


class Drawing(models.Model):
    _inherit = DRAWING

    status_ids = fields.One2many(STATUS, 'drawing_id')
    target_history_ids = fields.One2many(DETAIL, 'drawing_id')
    outdated_count = fields.Integer(compute='_distribution_stats')
    missing_count = fields.Integer(compute='_distribution_stats')
    current_ack_count = fields.Integer(compute='_distribution_stats')
    redistribution_count = fields.Integer(compute='_distribution_stats')
    history_count = fields.Integer(compute='_distribution_stats')

    @api.depends_context('uid', 'allowed_company_ids')
    @api.depends('status_ids.last_evaluated_at', 'target_history_ids')
    def _distribution_stats(self):
        statistics(self)

    action_distribution_metric = drilldown

    @api.model_create_multi
    def create(self, vals_list):
        drawings = super().create(vals_list)
        if len(drawings) <= BATCH:
            self.env[STATUS]._refresh(drawings)
        return drawings

    def write(self, vals):
        result = super().write(vals)
        if {'discipline_id', 'project_id', 'company_id', 'active', 'responsible_user_id', 'drawing_number'} & vals.keys():
            self.env[STATUS]._refresh(self)
        return result

    def action_prepare_redistribution(self):
        return self.env[WIZ]._preview(self)


class Revision(models.Model):
    _inherit = REVISION

    issued_recipient_count = fields.Integer(compute='_distribution_stats')
    pending_distribution_count = fields.Integer(compute='_distribution_stats')
    pending_receipt_count = fields.Integer(compute='_distribution_stats')
    history_count = fields.Integer(compute='_distribution_stats')

    @api.depends_context('uid', 'allowed_company_ids')
    @api.depends('drawing_id.status_ids.last_evaluated_at', 'drawing_id.target_history_ids')
    def _distribution_stats(self):
        statistics(self)

    action_distribution_metric = drilldown

    def action_prepare_redistribution(self):
        self.check_access('read')
        if any(r.state != 'published' or r != r.drawing_id.current_revision_id for r in self):
            raise ValidationError('Select only current published revisions.')
        return self.env[WIZ]._preview(self)


class Project(models.Model):
    _inherit = 'project.project'

    outdated_count = fields.Integer(compute='_distribution_stats')
    missing_count = fields.Integer(compute='_distribution_stats')
    overdue_receipt_count = fields.Integer(compute='_distribution_stats')
    open_followup_count = fields.Integer(compute='_distribution_stats')
    redistributed_count = fields.Integer(compute='_distribution_stats')

    @api.depends_context('uid', 'allowed_company_ids')
    @api.depends('drawing_ids.status_ids.last_evaluated_at', 'drawing_user_ids', 'user_id')
    def _distribution_stats(self):
        statistics(self)

    action_distribution_metric = drilldown

    def write(self, vals):
        result = super().write(vals)
        if {'active', 'drawing_user_ids', 'user_id'} & vals.keys():
            refresh_scope(self.env, [('project_id', 'in', self.ids)])
        return result

    def action_prepare_redistribution(self):
        return self.env[WIZ]._preview(self)

    def action_reconcile_distribution(self):
        self.ensure_one()
        require_controller(self.env)
        self._check_drawing_access()
        drawings = self.env[DRAWING].with_context(active_test=False)
        cursor = 0
        while batch := drawings.search([('id', '>', cursor), ('project_id', '=', self.id)], order='id', limit=BATCH):
            self.env[STATUS]._refresh(batch)
            cursor = batch[-1].id
        return open_history(self, STATUS, [('project_id', '=', self.id)])


class Header(models.Model):
    _inherit = HEADER

    origin_count = fields.Integer(compute='_distribution_stats')
    related_followup_count = fields.Integer(compute='_distribution_stats')

    @api.depends_context('uid', 'allowed_company_ids')
    @api.depends('state', 'assignment_ids.drawing_id.status_ids.last_evaluated_at')
    def _distribution_stats(self):
        statistics(self)

    action_distribution_metric = drilldown

