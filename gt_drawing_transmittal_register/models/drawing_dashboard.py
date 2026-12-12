"""Read-only control center. Each metric owns its authorized drill-down set."""
from collections import defaultdict
from datetime import date, timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import date_utils

from .communication import PREFIX, today
from .recipient_status import (
    ACK, ASSIGN, CONTROLLER, DETAIL, DRAWING, EVENT, FOLLOW, HEADER, HISTORY, REVISION, STATUS,
)

VIEWER = PREFIX + 'group_drawing_viewer'
KEYS = ('company', 'project', 'discipline', 'drawing', 'recipient', 'owner')


def percent(count, total):
    return f'{100 * count / total:.2f}%' if total else 'N/A'


def projects_for(env, companies):
    domain = [('company_id', 'in', companies.ids)]
    if not env.su:
        domain += ['|', ('drawing_user_ids', 'in', [env.uid]), ('user_id', '=', env.uid)]
    return env['project.project'].with_context(active_test=False).search(domain)


def period(filters):
    key = filters.get('period', 'all')
    if key != 'custom' and ('start' in filters or 'end' in filters):
        raise ValidationError('Use Custom date range to specify activity dates.')
    if key == 'all':
        return None, None
    now = fields.Datetime.now().date()
    if key == 'last':
        now = now.replace(day=1) - timedelta(days=1)
        key = 'month'
    if key in ('month', 'quarter', 'year'):
        return date_utils.start_of(now, key), date_utils.end_of(now, key)
    if key == 'custom':
        try:
            start, end = [date.fromisoformat(filters[k]) for k in ('start', 'end')]
            if start <= end:
                return start, end
        except (KeyError, ValueError, TypeError):
            pass
    raise ValidationError('Select a valid activity date range.')


def age(assignment, dates):
    header = assignment.transmittal_id
    due = header.acknowledgement_due_date
    if due and header.state == 'issued' and header.acknowledgement_required and not assignment.acknowledgement_ids:
        return max(0, (dates[header.company_id.id] - due).days)
    return 0


class ControlCenter(models.AbstractModel):
    _name = 'gt.drawing.dashboard'
    _description = 'Drawing Control Center'

    @api.model
    def dashboard(self, filters, drill=None):
        env = self.env
        if not env.user._is_internal() or not env.user.has_group(VIEWER):
            raise AccessError('Drawing access is required.')
        if not isinstance(filters, dict) or set(filters).difference(KEYS, ('period', 'start', 'end')):
            raise ValidationError('Invalid dashboard filters.')
        start, end = period(filters)
        controller = env.user.has_group(CONTROLLER)
        options = {}

        def choose(key, records):
            options[key] = [(r.id, r.display_name) for r in records]
            selected = filters.get(key)
            if selected is None:
                return records
            if type(selected) is not int or selected not in records.ids:
                raise AccessError('The selected scope is unavailable.')
            return records.browse(selected)

        companies = choose('company', env.companies)
        projects = choose('project', projects_for(env, companies))
        base = [('project_id', 'in', projects.ids), ('company_id', 'in', companies.ids)]
        drawings = env[DRAWING].with_context(active_test=False).search(base)
        statuses = env[STATUS].search_fetch(base, [
            'drawing_id', 'partner_id', 'discipline_id', 'project_id', 'is_required_recipient',
            'current_revision_id', 'current_revision_issued', 'current_revision_acknowledged',
            'missing_distribution', 'outdated_exposure', 'pending_acknowledgement',
            'delivery_followup_required', 'last_evaluated_at',
        ], order='id')
        choose('discipline', drawings.discipline_id)
        choose('drawing', drawings)
        choose('recipient', statuses.partner_id)
        choose('owner', drawings.responsible_user_id)
        for key, field in [('discipline', 'discipline_id'), ('drawing', 'id'), ('owner', 'responsible_user_id')]:
            if filters.get(key):
                drawings = drawings.filtered_domain([(field, '=', filters[key])])
        if filters.get('recipient'):
            statuses = statuses.filtered_domain([('partner_id', '=', filters['recipient'])])
            drawings &= statuses.drawing_id
        ids = set(drawings.ids)
        statuses = statuses.filtered(lambda s: s.drawing_id.id in ids)
        scope = [('drawing_id', 'in', drawings.ids)]
        if filters.get('recipient'):
            scope.append(('partner_id', '=', filters['recipient']))
        assignments = env[ASSIGN].search_fetch(scope, ['transmittal_id'], order='id')
        headers = env[HEADER].search_fetch([('id', 'in', assignments.transmittal_id.ids)], [
            'state', 'company_id', 'acknowledgement_required', 'acknowledgement_due_date',
            'issued_at', 'cancelled_at',
        ], order='id')
        issued = headers.filtered(lambda h: h.state == 'issued')
        receipts = env[ACK].search_fetch([('assignment_id', 'in', assignments.ids)],
                                        ['assignment_id', 'recorded_at'], order='id')
        dates = {c.id: today(c) for c in companies}
        # A deadline belongs to a header. Compute the interval once per
        # issue, then partition exact assignments using the receipt index.
        deadlines = {h.id: max(0, (dates[h.company_id.id] - h.acknowledgement_due_date).days)
                     if h.acknowledgement_due_date else 0 for h in issued if h.acknowledgement_required}
        required = assignments.filtered(lambda a: a.transmittal_id.id in deadlines)
        done = required & receipts.assignment_id
        pending = required - done
        days = {a.id: deadlines[a.transmittal_id.id] for a in pending}
        overdue = pending.filtered(lambda a: days[a.id])
        active = drawings.filtered('active')
        published = active.filtered('current_revision_id')
        published_ids = set(published.ids)
        positions = statuses.filtered(lambda s: s.is_required_recipient and s.drawing_id.id in published_ids
                                       and s.current_revision_id == s.drawing_id.current_revision_id)
        covered = positions.filtered('current_revision_issued')
        gaps = positions - covered
        missing = gaps.filtered('missing_distribution')
        outdated = gaps.filtered('outdated_exposure')
        acknowledged = covered.filtered('current_revision_acknowledged')
        waiting = (covered - acknowledged).filtered('pending_acknowledgement')
        failed_events = env[EVENT].search([('assignment_ids', 'in', assignments.ids), ('failed_at', '!=', False)])
        failed_keys = {(a.drawing_id.id, a.partner_id.id, a.revision_id.id)
                       for a in failed_events.assignment_ids if a.transmittal_id.state == 'issued'}
        failed = covered.filtered(lambda s: s.delivery_followup_required and
                                  (s.drawing_id.id, s.partner_id.id, s.current_revision_id.id) in failed_keys)
        sets = dict(registered=active, archived=drawings-active, published=published, issued=issued,
                    positions=positions, covered=covered, outdated=outdated, missing=missing,
                    other=gaps-outdated-missing, gaps=gaps, acknowledged=acknowledged, waiting=waiting,
                    optional=covered-acknowledged-waiting, failed=failed, required=required, done=done,
                    pending=pending, timely=pending-overdue, overdue=overdue,
                    unassigned=env[FOLLOW].search(scope + [('state', '=', 'open'), ('responsible_user_id', '=', False)]))
        for low, high in [(1, 7), (8, 14), (15, 30), (31, 9999999)]:
            sets[f'age{low}'] = pending.filtered(lambda a: low <= days[a.id] <= high)
        if controller:
            detail = env[DETAIL].search(scope)
            history = detail.redistribution_id
            sets['drafts'] = history.generated_transmittal_id.filtered(lambda h: h.state == 'draft')
            sets['stale'] = sets['drafts'].filtered(lambda h: any(
                a.revision_id != a.drawing_id.current_revision_id for a in h.assignment_ids))

        def breakdown(records, field, names):
            result = []
            buckets = {name: sets[name].grouped(field) for name in names}
            for group in records.grouped(field):
                keys = []
                for name in names:
                    key = f'{field}/{group.id}/{name}'
                    sets[key] = buckets[name].get(group, sets[name].browse())
                    keys.append(key)
                result.append((group.display_name or 'Unclassified', keys))
            return result

        exceptions = breakdown(gaps, 'project_id', ['outdated', 'missing', 'other'])
        disciplines = breakdown(active, 'discipline_id', ['registered', 'published', 'positions', 'covered', 'gaps'])
        revisions = env[REVISION].search_fetch([('drawing_id', 'in', drawings.ids), ('published_at', '!=', False)],
                                               ['published_at'], order='id')
        months = defaultdict(dict)
        recent = []

        def events(rows, stamp, title, actor, series=None):
            by_month = defaultdict(list)
            for row in rows:
                when = row[stamp]
                if when and (not start or start <= when.date() <= end):
                    by_month[when.strftime('%Y-%m')].append(row.id)
            if series:
                for month, values in by_month.items():
                    key = month + '/' + series
                    months[month][series] = key
                    sets[key] = rows.browse(values)
            if title:
                candidates = rows.search([('id', 'in', [i for group in by_month.values() for i in group])],
                                         order=stamp + ' desc, id desc', limit=10)
                for row in candidates:
                    key = f'{stamp}/{row.id}'
                    sets[key] = row
                    label = title if isinstance(title, str) else title(row)
                    source = row.transmittal_id if row._name in (ACK, EVENT) else row
                    recent.append(dict(time=str(row[stamp]), label=label, project=row.project_id.name,
                                       ref=source.display_name, actor=row[actor].name if actor else '', key=key))

        events(revisions, 'published_at', 'Published', 'published_by_id', 'published')
        events(headers, 'issued_at', 'Issued', 'issued_by_id', 'issued')
        events(headers, 'cancelled_at', 'Cancelled', 'cancelled_by_id')
        events(receipts, 'recorded_at', lambda a: 'Portal receipt' if a.acknowledgement_method == 'portal'
               else 'Manual receipt', 'recorded_by_user_id', 'receipts')
        events(failed_events, 'failed_at', 'Email failed', None)
        if controller:
            events(history, 'prepared_at', 'Redistribution prepared', 'prepared_by_id')
            events(history.generated_transmittal_id, 'issued_at', None, None, 'redistributed')
        if drill is not None:
            if not isinstance(drill, str) or drill not in sets:
                raise AccessError('Refresh the dashboard and select an available metric.')
            rows = sets[drill]
            rows.check_access('read')
            return dict(type='ir.actions.act_window', name=rows._description, res_model=rows._name,
                        views=[(False, 'list'), (False, 'form')], domain=[('id', 'in', rows.ids)],
                        context=dict(active_test=False, create=False))
        peaks = {series: max((len(sets[row[series]]) for row in months.values() if series in row), default=0)
                 for series in ('published', 'issued', 'receipts', 'redistributed')}
        return dict(options=options, counts={k: len(v) for k, v in sets.items()}, peaks=peaks,
                    coverage=percent(len(covered), len(positions)), completion=percent(len(done), len(required)),
                    refreshed=str(fields.Datetime.now()), oldest=str(min(filter(bool, statuses.mapped('last_evaluated_at')), default='—')),
                    projects=exceptions, disciplines=disciplines, controller=controller,
                    months=sorted(months.items(), reverse=True),
                    recent=sorted(recent, key=lambda e: e['time'], reverse=True)[:10])


class Project(models.Model):
    _inherit = 'project.project'

    def action_control_center(self):
        self.ensure_one()
        self._check_drawing_access()
        self.env[DRAWING].check_access('read')
        return dict(type='ir.actions.client', tag='gt_drawing.center', name='Drawing Control Center',
                    params=dict(project=self.id, company=self.company_id.id))

    def action_project_revisions(self):
        self.ensure_one()
        self._check_drawing_access()
        self.env[REVISION].check_access('read')
        return dict(type='ir.actions.act_window', name='Drawing Revisions', res_model=REVISION,
                    views=[(False, 'list'), (False, 'form')], domain=[('project_id', '=', self.id)],
                    context=dict(default_project_id=self.id, default_company_id=self.company_id.id))
