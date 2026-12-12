"""Derived distribution position. All writes are internal and scoped by drawing."""
from collections import defaultdict

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .communication import ACK, ASSIGN, CONTROLLER, EVENT, HEADER, today
from .communication_actions import open_history
from .drawing_distribution import require_controller

STATUS = 'gt.drawing.recipient.status'
DRAWING = 'gt.drawing.register'
REVISION = 'gt.drawing.revision'
DIST = 'gt.drawing.distribution'
FOLLOW = 'gt.drawing.followup'
HISTORY = 'gt.drawing.redistribution'
DETAIL = HISTORY + '.line'
WIZ = 'gt.drawing.redistribute.wizard'
BATCH = 40

POSITIONS = [
    ('unpublished', 'No Published Revision'), ('historical', 'Historical Recipient Exposure'),
    ('missing', 'Not Distributed'), ('cancelled', 'Current Revision Issue Cancelled'),
    ('outdated', 'Outdated Issued Revision'), ('failed', 'Current Issued — Delivery Failed'),
    ('unknown', 'Current Issued — Delivery Status Unknown'),
    ('overdue', 'Current Issued — Overdue Acknowledgement'),
    ('acknowledged', 'Current Acknowledged'), ('queued', 'Current Issued — Email Queued'),
    ('pending', 'Current Issued — Pending Acknowledgement'),
    ('none', 'Current Issued — Not Sent'), ('optional', 'Current Issued — Acknowledgement Not Required')]
COMMUNICATION = [('none', 'Not Sent'), ('queued', 'Email Queued'), ('sent', 'Accepted by Outgoing Server'),
    ('failed', 'Failed'), ('unknown', 'Status Unavailable'), ('manual', 'Manual Delivery Recorded'),
    ('confirmed', 'Delivery Confirmed'), ('download', 'Authorized Download Response')]
SUCCESS = {'sent', 'manual', 'confirmed', 'download'}


class Controlled(models.AbstractModel):
    _name = 'gt.drawing.controlled'
    _description = 'Server Maintained Drawing Records'

    company_id = fields.Many2one('res.company', required=True, index=True, ondelete='restrict')
    project_id = fields.Many2one('project.project', required=True, index=True, ondelete='restrict')

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Only the controlled drawing workflow creates these records.')

    def write(self, vals):
        raise AccessError('This record is maintained by Drawing Control.')

    def unlink(self):
        raise AccessError('This record is maintained by Drawing Control.')

    def copy(self, default=None):
        raise AccessError('Controlled records cannot be copied.')

    def _insert(self, values):
        return super(Controlled, self.sudo().with_context({'tracking_disable': True})).create(values)

    def _change(self, values):
        super(Controlled, self.sudo().with_context({'tracking_disable': True})).write(values)


def owner_for(drawing, distribution, cache):
    project, company = drawing.project_id, drawing.company_id
    for user in (distribution.responsible_user_id, drawing.responsible_user_id, project.user_id):
        if not user:
            continue
        key = (project.id, user.id)
        if key not in cache:
            candidate = project.with_user(user).with_context(allowed_company_ids=company.ids)
            cache[key] = (user.active and not user.share and company in user.company_ids
                          and user.has_group(CONTROLLER) and (user == project.user_id or user in project.drawing_user_ids)
                          and candidate.has_access('read'))
        if cache[key]:
            return user.id
    return False


def primary(required, current, issued, missing, cancelled, delivery, overdue, acknowledged, pending):
    if not current:
        return 'unpublished'
    if not required:
        return 'historical'
    if not issued:
        return 'missing' if missing else 'cancelled' if cancelled else 'outdated'
    if delivery in ('failed', 'unknown'):
        return delivery
    if overdue:
        return 'overdue'
    if acknowledged:
        return 'acknowledged'
    if delivery == 'queued':
        return delivery
    if pending:
        return 'pending'
    return 'none' if delivery == 'none' else 'optional'


class RecipientStatus(models.Model):
    _name = STATUS
    _inherit = 'gt.drawing.controlled'
    _description = 'Recipient Revision Matrix'
    _rec_name = 'drawing_id'
    _order = 'project_id, drawing_id, partner_id'
    _identity = models.Constraint('UNIQUE(company_id, drawing_id, partner_id)', 'Duplicate recipient position.')
    _gap = models.Index('(project_id, drawing_id) WHERE redistribution_required')
    _missing_lookup = models.Index('(company_id, drawing_id, project_id) WHERE missing_distribution IS TRUE')
    _outdated_lookup = models.Index('(company_id, drawing_id, project_id) WHERE outdated_exposure IS TRUE')

    drawing_id = fields.Many2one(DRAWING, index=True, required=True, ondelete='cascade')
    drawing_title = fields.Char(related='drawing_id.name')
    discipline_id = fields.Many2one(related='drawing_id.discipline_id', store=True, index=True)
    partner_id = fields.Many2one('res.partner', required=True, index=True, ondelete='cascade')
    distribution_id = fields.Many2one(DIST)
    effective_from = fields.Date(related='distribution_id.effective_from')
    current_revision_id = fields.Many2one(REVISION, index=True)
    current_revision_sequence = fields.Integer(related='current_revision_id.revision_sequence')
    last_issued_assignment_id = fields.Many2one(ASSIGN)
    last_issued_revision_id = fields.Many2one(related='last_issued_assignment_id.revision_id', string='Last Issued')
    last_issued_at = fields.Datetime(related='last_issued_assignment_id.issued_at')
    latest_effective_assignment_id = fields.Many2one(ASSIGN)
    latest_effective_issued_revision_id = fields.Many2one(related='latest_effective_assignment_id.revision_id', string='Last Valid Issue')
    latest_delivery_event_id = fields.Many2one(EVENT)
    latest_delivery_revision_id = fields.Many2one(REVISION)
    latest_acknowledgement_id = fields.Many2one(ACK)
    latest_acknowledged_revision_id = fields.Many2one(related='latest_acknowledgement_id.revision_id', string='Last Acknowledged')
    last_acknowledged_at = fields.Datetime(related='latest_acknowledgement_id.recorded_at')
    current_revision_issued = fields.Boolean()
    current_revision_delivery_status = fields.Selection(COMMUNICATION)
    current_revision_acknowledged = fields.Boolean()
    acknowledgement_required = fields.Boolean()
    acknowledgement_due_date = fields.Date()
    pending_acknowledgement = fields.Boolean()
    overdue_acknowledgement = fields.Boolean()
    days_overdue = fields.Integer()
    is_required_recipient = fields.Boolean()
    historical_exposure = fields.Boolean()
    outdated_exposure = fields.Boolean()
    missing_distribution = fields.Boolean()
    redistribution_required = fields.Boolean()
    prepared_draft_id = fields.Many2one(HEADER, groups=CONTROLLER)
    delivery_followup_required = fields.Boolean()
    acknowledgement_followup_required = fields.Boolean()
    distribution_status = fields.Selection(POSITIONS, index=True)
    exception_reason = fields.Char()
    responsible_user_id = fields.Many2one('res.users', index=True)
    last_evaluated_at = fields.Datetime()
    followup_ids = fields.One2many(FOLLOW, 'recipient_status_id')

    @api.model
    def _evaluate(self, drawing, partner, dist, issued, drafts, events, date, owners):
        current = drawing.current_revision_id
        if current and (current.state != 'published' or current.drawing_id != drawing):
            raise ValidationError('Invalid controlled current revision. Review the drawing.')
        effective = [a for a in issued if a.transmittal_id.state == 'issued']
        active = [a for a in effective if a.revision_id == current]
        cancelled = any(a.revision_id == current and a.transmittal_id.state == 'cancelled' for a in issued)
        older = any(a.revision_id.revision_sequence < current.revision_sequence for a in issued)
        gap = bool(current and dist and not active)
        required = [a for a in active if a.transmittal_id.acknowledgement_required]
        pending = [a for a in required if not a.acknowledgement_ids]
        due = min((a.transmittal_id.acknowledgement_due_date for a in pending), default=False)
        overdue = bool(due and due < date)
        acknowledged = any(a.acknowledgement_ids for a in active)
        ack = max((a.acknowledgement_ids for a in issued if a.acknowledgement_ids),
                  key=lambda r: (r.acknowledgement_date, r.recorded_at, r.id), default=self.env[ACK])
        evidence = [(e, a) for a in issued for e in events[a.id]]
        evidence.sort(key=lambda x: (x[0].closed_at or x[0].requested_at, x[0].id), reverse=True)
        latest, source = next(((e, a) for e, a in evidence if e.event_type in SUCCESS),
                              (self.env[EVENT], self.env[ASSIGN]))
        live = [(e, a) for e, a in evidence if a in active]
        success = next((e for e, a in live if e.event_type in SUCCESS), None)
        failure = next((a for e, a in live if e.event_type in ('failed', 'unknown', 'cancelled')
                        or (e.event_type == 'queued' and not e.mail_id)), None)
        delivery = success.event_type if success else live[0][0].event_type if live else 'none'
        if delivery == 'cancelled' or (delivery == 'queued' and not live[0][0].mail_id):
            delivery = 'unknown'
        problem = bool(dist and failure and not success)
        position = primary(dist, current, active, not issued, cancelled, delivery, overdue, acknowledged, pending)
        reason = dict(POSITIONS)[position]
        if problem:
            mixed = any(a.revision_id.state != 'published' for a in failure.transmittal_recipient_id.assignment_ids)
            reason = ('Mixed issue contains superseded content. Review alternative delivery or a new replacement issue.'
                      if mixed else 'Review delivery attempts before retrying. Do not duplicate the issue.')
        draft = next((a.transmittal_id.id for a in drafts if a.revision_id == current), False)
        owner = owner_for(drawing, dist, owners)
        vals = dict(company_id=drawing.company_id.id, project_id=drawing.project_id.id, drawing_id=drawing.id,
            partner_id=partner, distribution_id=dist.id, current_revision_id=current.id,
            last_issued_assignment_id=issued[0].id if issued else False,
            latest_effective_assignment_id=effective[0].id if effective else False,
            latest_delivery_event_id=latest.id, latest_delivery_revision_id=source.revision_id.id,
            latest_acknowledgement_id=ack.id, current_revision_issued=bool(active),
            current_revision_delivery_status=delivery if active else False,
            current_revision_acknowledged=acknowledged, acknowledgement_required=bool(required),
            acknowledgement_due_date=due, pending_acknowledgement=bool(pending),
            overdue_acknowledgement=overdue, days_overdue=(date - due).days if overdue else 0,
            is_required_recipient=bool(dist), historical_exposure=bool(issued and (older or cancelled or not dist)),
            outdated_exposure=bool(current and older and not active), missing_distribution=gap and not issued,
            redistribution_required=gap, prepared_draft_id=draft if gap else False,
            delivery_followup_required=problem, acknowledgement_followup_required=bool(pending),
            distribution_status=position, exception_reason=reason, responsible_user_id=owner,
            last_evaluated_at=fields.Datetime.now())
        obligations = []
        if gap:
            obligations.append(('outdated' if issued else 'missing', current.id, False, date))
        if problem:
            obligations.append(('delivery', current.id, failure.id, date))
        for a in effective:
            h = a.transmittal_id
            if h.acknowledgement_required and not a.acknowledgement_ids and h.acknowledgement_due_date < date:
                obligations.append(('overdue', a.revision_id.id, a.id, h.acknowledgement_due_date))
        return vals, obligations

    @api.model
    def _refresh(self, drawings):
        """Only trusted hooks supply IDs. No privileged records leave this method."""
        if not drawings:
            return
        drawings = drawings.sudo().with_context({'active_test': False})
        drawings._lock()
        for company, group in drawings.grouped('company_id').items():
            service = self.sudo().with_context({'allowed_company_ids': company.ids, 'active_test': False})
            for i in range(0, len(group), BATCH):
                service._batch(group[i:i+BATCH].with_env(service.env), today(company))

    def _batch(self, drawings, date):
        domain = [('drawing_id', 'in', drawings.ids)]
        eligible = self.env[DIST]._for_drawings(drawings, date)
        required = {(d.id, r.partner_id.id): r for d in drawings for r in eligible[d.id]}
        issued, drafts, events = defaultdict(list), defaultdict(list), defaultdict(list)
        rows = self.env[ASSIGN].search(domain, order='issued_at desc, issue_order desc nulls last, id desc')
        for a in rows:
            if a.transmittal_id.state == 'draft':
                drafts[a.drawing_id.id, a.partner_id.id].append(a)
            elif a.issued_at and a.transmittal_id.issued_at:
                issued[a.drawing_id.id, a.partner_id.id].append(a)
        for event in self.env[EVENT].search([('assignment_ids', 'in', rows.ids)]) if rows else []:
            for aid in event.assignment_ids.ids:
                events[aid].append(event)
        old = {(s.drawing_id.id, s.partner_id.id): s for s in self.search(domain)}
        owners, todo, create = {}, {}, []
        by_id = {d.id: d for d in drawings}
        for key in sorted(required.keys() | issued.keys()):
            vals, todo[key] = self._evaluate(by_id[key[0]], key[1], required.get(key, self.env[DIST]),
                issued[key], drafts[key], events, date, owners)
            status = old.pop(key, None)
            if status:
                status._change(vals)
            else:
                create.append(vals)
        if create:
            self._insert(create)
        if old:
            super(Controlled, self.browse([s.id for s in old.values()])).unlink()
        self.env[FOLLOW]._reconcile(drawings, self.search(domain), todo)

    def action_refresh_status(self):
        require_controller(self.env)
        self.check_access('read')
        self._refresh(self.drawing_id)
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_prepare_redistribution(self):
        return self.env[WIZ]._preview(self)

    def action_prepare_initial(self):
        self.check_access('read')
        return self.env[WIZ]._preview(self, initial=True)

    def action_open_drawing(self):
        return open_history(self, DRAWING, [('id', '=', self.drawing_id.id)]) | dict(view_mode='form', res_id=self.drawing_id.id)

    def action_last_issue(self):
        action = open_history(self, HEADER, [])
        h = self.last_issued_assignment_id.transmittal_id
        if not h:
            raise ValidationError('No formal issue recorded.')
        return action | dict(view_mode='form', res_id=h.id)

    def action_delivery(self):
        return open_history(self, EVENT, [('partner_id', '=', self.partner_id.id), ('assignment_ids.drawing_id', '=', self.drawing_id.id)])

    def action_receipts(self):
        return open_history(self, ASSIGN, [('partner_id', '=', self.partner_id.id), ('drawing_id', '=', self.drawing_id.id),
                                           ('issued_at', '!=', False)])

    def action_history(self):
        return open_history(self, DETAIL, [('partner_id', '=', self.partner_id.id), ('drawing_id', '=', self.drawing_id.id)])

