"""Build printable tables from authorized records, never from report request data."""
from collections import Counter

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .communication import ASSIGN, CONTROLLER, HEADER, PREFIX, RECIPIENT, today
from .drawing_dashboard import VIEWER, age, percent, projects_for
from .recipient_status import DETAIL, DRAWING, POSITIONS, REVISION, STATUS

WIZARD = 'gt.drawing.report.wizard'
TITLES = dict(register='Drawing Register', revision='Drawing Revision History',
              matrix='Recipient Revision Matrix', gaps='Drawing Redistribution Requirements',
              ack='Drawing Acknowledgement Status', history='Drawing Redistribution History')
LIMIT = 1000
NOTICE = ('Acknowledgement confirms recorded receipt of the specified drawing revision. '
          'It does not constitute engineering or design approval.')


def label(record, key):
    return dict(record._fields[key]._description_selection(record.env)).get(record[key], '—')


def check_size(rows):
    if len(rows) > LIMIT:
        raise ValidationError('Limit the report to 1,000 rows. Narrow the project, drawing or recipient selection.')
    return rows


def document(company, title, scope, sections, summary, ref=''):
    return dict(brand=company.name, address=company.partner_id.contact_address, logo=company.logo,
                footer=company.report_footer, title=title.upper(), scope=scope, sections=sections,
                summary=summary, reference=ref, generated=str(fields.Datetime.now()))


def one(env, model, ids):
    if not ids or len(ids) != 1 or type(ids[0]) is not int or not 0 < ids[0] <= 2147483647:
        raise AccessError('Select one authorized document.')
    row = env[model].browse(ids)
    if model == RECIPIENT and env.user._is_portal():
        if not row._portal_matches():
            raise AccessError('This issue is unavailable.')
        return row.sudo()
    if not env.user._is_internal() or not env.user.has_group(VIEWER):
        raise AccessError('Drawing access is required.')
    row.check_access('read')
    if not row.exists() or row.company_id not in env.companies:
        raise AccessError('Select an authorized company.')
    if model == WIZARD and row.create_uid != env.user:
        raise AccessError('Open your own report selection.')
    if model != WIZARD:
        row.project_id._check_drawing_access()
    return row


def transmittal(h, recipient=None):
    formal = bool(h.issued_at)
    if recipient:
        recipient.assignment_ids._check_issue(recipient, history=True)
        lines = recipient.assignment_ids.transmittal_line_id
    else:
        lines = h.line_ids
    state = 'CANCELLED' if h.state == 'cancelled' else 'ISSUED' if formal else 'DRAFT — NOT ISSUED'
    scope = [state, h.project_id.name, h.subject, f'Issue date {h.issue_date}', label(h, 'issue_purpose')]
    if formal:
        scope.append(f'Issued {h.issued_at} UTC')
    if recipient:
        scope.extend([recipient.recipient_name_snapshot, recipient.organization_name_snapshot])
    else:
        scope.append(f'Prepared by {h.prepared_by_id.name}')
        if formal:
            scope.append(f'Issued by {h.issued_by_id.name}')
        if h.cancelled_at:
            scope.extend([str(h.cancelled_at), h.cancellation_reason])
    if h.acknowledgement_required:
        scope.append(f'Acknowledgement required by {h.acknowledgement_due_date}. '
                     'For active issues, confirm assigned revisions in My Drawing Transmittals.')
    else:
        scope.append('Acknowledgement not required')
    rows = []
    for i, line in enumerate(check_size(lines), 1):
        if formal:
            info = [line.drawing_number_snapshot, line.drawing_title_snapshot, line.discipline_snapshot,
                    line.revision_code_snapshot, line.revision_date_snapshot, line.file_name_snapshot]
        else:
            d, r = line.drawing_id, line.revision_id
            info = [d.drawing_number, d.name, d.discipline_id.name, r.revision_code, r.revision_date, r.file_name]
        rows.append([i, *info, label(line, 'issue_purpose')])
    sections = [('Assigned drawings' if recipient else 'Drawing schedule',
                 ['No.', 'Drawing', 'Title', 'Discipline', 'Revision', 'Rev. date', 'File', 'Purpose'], rows)]
    if not recipient:
        check_size(h.assignment_ids)
        contacts = []
        for r in h.recipient_ids:
            names = [r.recipient_name_snapshot, r.organization_name_snapshot] if formal else [
                r.partner_id.name, r.partner_id.commercial_partner_id.name]
            assignments = ', '.join(f'{a.drawing_number} / {a.revision_code}' if formal else
                                    f'{a.drawing_id.drawing_number} / {a.revision_id.revision_code}' for a in r.assignment_ids)
            contacts.append([*names, label(r, 'recipient_role'), len(r.assignment_ids), assignments])
        sections.append(('Distribution', ['Recipient', 'Organization', 'Role', 'Count', 'Drawing / revision'], contacts))
    return document(h.company_id, 'Drawing Transmittal', ' • '.join(filter(bool, scope)), sections,
                    f'{len(rows)} drawings • {h.remarks or ""}  {NOTICE}', h.name if formal else state)


class Formal(models.AbstractModel):
    _name = 'report.gt_drawing_transmittal_register.formal'
    _description = 'Formal Drawing Transmittal'

    def _get_report_values(self, docids, data=None):
        return transmittal(one(self.env, HEADER, docids))


class Individual(models.AbstractModel):
    _name = 'report.gt_drawing_transmittal_register.individual'
    _description = 'Individual Drawing Transmittal'

    def _get_report_values(self, docids, data=None):
        recipient = one(self.env, RECIPIENT, docids)
        return transmittal(recipient.transmittal_id, recipient)


class Schedule(models.AbstractModel):
    _name = 'report.gt_drawing_transmittal_register.schedule'
    _description = 'Drawing Control Reports'

    def _get_report_values(self, docids, data=None):
        return one(self.env, WIZARD, docids)._document()


class ReportWizard(models.TransientModel):
    _name = WIZARD
    _description = 'Print Drawing Reports'

    report_type = fields.Selection(list(TITLES.items()), required=True, default='register')
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    project_ids = fields.Many2many('project.project')
    discipline_ids = fields.Many2many('gt.drawing.discipline')
    drawing_ids = fields.Many2many(DRAWING)
    drawing_type = fields.Selection(selection=lambda self: self.env[DRAWING]._fields['drawing_type']._description_selection(self.env))
    recipient_ids = fields.Many2many('res.partner')
    responsible_user_id = fields.Many2one('res.users')
    date_from = fields.Date()
    date_to = fields.Date()
    distribution_status = fields.Selection(POSITIONS)
    acknowledgement_status = fields.Selection([('pending', 'Pending'), ('done', 'Acknowledged'), ('none', 'Not Required')])
    include_archived = fields.Boolean()
    include_cancelled = fields.Boolean()
    group_by = fields.Selection([('project_id', 'Project'), ('discipline_id', 'Discipline'),
                                 ('drawing_id', 'Drawing'), ('partner_id', 'Recipient')], default='project_id', required=True)
    available_projects = fields.Many2many('project.project', compute='_options')
    available_contacts = fields.Many2many('res.partner', compute='_options')

    def _check_links(self, vals):
        # Validate the original IDs before record rules can hide a selected
        # relation and turn a restricted selection into an empty filter.
        for key in ('project_ids', 'discipline_ids', 'drawing_ids', 'recipient_ids'):
            model = self.env[self._fields[key].comodel_name].with_context(active_test=False)
            for command in vals.get(key) or []:
                if not isinstance(command, (tuple, list)) or not command:
                    raise ValidationError('Use the report selection fields.')
                if command[0] in (Command.CLEAR, Command.UNLINK):
                    continue
                if command[0] not in (Command.LINK, Command.SET):
                    raise AccessError('Select existing records for printing.')
                ids = command[2] if command[0] == Command.SET else [command[1]]
                if any(type(i) is not int or not 0 < i <= 2147483647 for i in ids):
                    raise AccessError('Invalid report selection.')
                if model.search_count([('id', 'in', ids)]) != len(set(ids)):
                    raise AccessError('The selection is unavailable.')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_links(vals)
        return super().create(vals_list)

    def write(self, vals):
        self._check_links(vals)
        return super().write(vals)

    @api.depends('company_id', 'project_ids')
    def _options(self):
        for w in self:
            projects = projects_for(w.env, w.company_id & w.env.companies)
            w.available_projects = projects
            w.available_contacts = w.env[STATUS].search([
                ('project_id', 'in', ((w.project_ids or projects) & projects).ids)]).partner_id

    @api.onchange('company_id')
    def _reset_company(self):
        self.project_ids = self.discipline_ids = self.drawing_ids = self.recipient_ids = False
        self.responsible_user_id = False

    @api.onchange('project_ids', 'discipline_ids')
    def _reset_scope(self):
        self.drawing_ids = self.recipient_ids = False

    def action_print(self):
        one(self.env, WIZARD, self.ids)._validate()
        return self.env.ref(PREFIX + 'print_schedule').report_action(self)

    def _validate(self):
        if self.env.context.get('active_ids') and (self.env.context.get('active_model') != WIZARD
                or self.env.context['active_ids'] != self.ids):
            raise AccessError('Open Print Reports from Drawing Control.')
        if self.report_type in ('history', 'ack') and self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValidationError('The end date must be on or after the start date.')
        if self.report_type == 'history':
            self.env[DETAIL].check_access('read')
        if self.project_ids - self.available_projects or self.recipient_ids - self.available_contacts:
            raise AccessError('Choose authorized projects and recipients.')
        projects = self.project_ids or self.available_projects
        domain = [('company_id', '=', self.company_id.id), ('project_id', 'in', projects.ids)]
        model = self.env[DRAWING].with_context(active_test=not self.include_archived)
        for values, key in [(self.discipline_ids, 'discipline_id'), (self.responsible_user_id, 'responsible_user_id')]:
            if values:
                values.check_access('read')
                if values - model.search(domain).mapped(key):
                    raise ValidationError('Choose disciplines and owners within the report scope.')
                domain.append((key, 'in', values.ids))
        if self.report_type == 'register' and self.drawing_type:
            domain.append(('drawing_type', '=', self.drawing_type))
        if self.drawing_ids:
            domain.append(('id', 'in', self.drawing_ids.ids))
            if model.search_count(domain) != len(self.drawing_ids):
                raise AccessError('Choose drawings within the authorized scope.')
        drawings = model.search(domain)
        if self.recipient_ids and self.report_type not in ('register', 'revision'):
            partners = self.env[STATUS].search([('drawing_id', 'in', drawings.ids),
                                                ('partner_id', 'in', self.recipient_ids.ids)]).partner_id
            if self.recipient_ids - partners:
                raise ValidationError('Choose recipients associated with the selected drawings.')
        return drawings

    def _document(self):
        drawings = self._validate()
        kind = self.report_type
        scope = [self.company_id.name, 'Including archived' if self.include_archived else 'Active drawings']
        for records in [self.project_ids, self.discipline_ids, self.drawing_ids, self.responsible_user_id]:
            scope.extend(records.mapped('display_name'))
        domain = [('drawing_id', 'in', drawings.ids)]
        if kind not in ('register', 'revision') and self.recipient_ids:
            domain.append(('partner_id', 'in', self.recipient_ids.ids))
            scope.extend(self.recipient_ids.mapped('display_name'))
        if kind == 'register' and self.drawing_type:
            scope.append(label(self, 'drawing_type'))
        if kind in ('matrix', 'gaps') and self.distribution_status:
            domain.append(('distribution_status', '=', self.distribution_status))
            scope.append(label(self, 'distribution_status'))
        if kind in ('ack', 'history'):
            field = 'transmittal_id.issue_date' if kind == 'ack' else 'redistribution_id.prepared_at'
            scope.append('Issue dates' if kind == 'ack' else 'Preparation dates UTC')
            if self.date_from:
                domain.append((field, '>=', self.date_from))
                scope.append(f'From {self.date_from}')
            if self.date_to:
                domain.append((field, '<=', self.date_to if kind == 'ack' else fields.Date.end_of(
                    fields.Datetime.to_datetime(self.date_to), 'day')))
                scope.append(f'To {self.date_to}')
            scope.append('Including cancellations' if self.include_cancelled else 'Excluding cancellations')
            if not self.include_cancelled:
                domain.append(('transmittal_id.state' if kind == 'ack' else 'redistribution_id.state', '!=', 'cancelled'))
        if kind == 'ack' and self.acknowledgement_status:
            scope.append(label(self, 'acknowledgement_status'))
            domain.append(('transmittal_id.acknowledgement_required', '=', self.acknowledgement_status != 'none'))
            if self.acknowledgement_status != 'none':
                domain.append(('acknowledgement_ids', '!=' if self.acknowledgement_status == 'done' else '=', False))
        sections, summary = getattr(self, '_rows_' + kind)(drawings, domain)
        return document(self.company_id, TITLES[kind], ' • '.join(scope), sections, summary)

    def _rows_register(self, drawings, domain):
        check_size(drawings)
        positions = self.env[STATUS].search(domain + [('is_required_recipient', '=', True)])
        required = Counter(s.drawing_id.id for s in positions)
        covered = Counter(s.drawing_id.id for s in positions if s.current_revision_issued)
        counts = dict(self.env[REVISION]._read_group(domain, ['drawing_id'], ['__count']))
        rows = [[d.drawing_number, d.name, d.discipline_id.name, label(d, 'drawing_type'),
                 d.current_revision_id.revision_code or 'Unpublished', d.current_revision_id.published_at,
                 d.responsible_user_id.name, counts.get(d, 0), required[d.id], covered[d.id]] for d in drawings]
        return [('Register', ['Drawing', 'Title', 'Discipline', 'Type', 'Current', 'Published', 'Owner',
                              'Revisions', 'Required', 'Covered'], rows)], (
            f'{len(rows)} drawings • {sum(counts.values())} visible revisions • {sum(covered.values())} covered of {len(positions)} required')

    def _rows_revision(self, drawings, domain):
        revisions = check_size(self.env[REVISION].search(domain, order='drawing_id, revision_sequence', limit=LIMIT+1))
        sections = []
        for d, group in revisions.grouped('drawing_id').items():
            title = f'{d.project_id.name} • {d.drawing_number} {d.name} • {d.discipline_id.name} • Current {d.current_revision_id.revision_code or "unpublished"}'
            rows = [[r.revision_code, r.revision_sequence, r.revision_date, r.revision_description,
                     label(r, 'state'), r.submitted_at, r.approved_by_id.name, r.approved_at,
                     r.published_by_id.name, r.published_at, r.superseded_at, r.rejection_reason] for r in group]
            sections.append((title, ['Revision', 'Seq.', 'Date', 'Description', 'State', 'Submitted', 'Approver',
                                     'Approved', 'Publisher', 'Published', 'Superseded', 'Rejection'], rows))
        return sections, f'{len(revisions)} visible revisions'

    def _rows_matrix(self, drawings, domain):
        statuses = check_size(self.env[STATUS].search(domain, limit=LIMIT+1))
        sections = []
        for active, records in statuses.grouped('is_required_recipient').items():
            for group, items in records.grouped(self.group_by).items():
                title = ('Required' if active else 'Historical') + ' • ' + (group.display_name or 'Unclassified')
                rows = [[s.project_id.name, s.drawing_id.drawing_number, s.current_revision_id.revision_code,
                         s.partner_id.name, s.last_issued_revision_id.revision_code,
                         s.latest_effective_issued_revision_id.revision_code, s.latest_acknowledged_revision_id.revision_code,
                         'Yes' if s.current_revision_issued else 'No', label(s, 'current_revision_delivery_status'),
                         'Acknowledged' if s.current_revision_acknowledged else 'Pending' if s.pending_acknowledgement else '—',
                         s.exception_reason] for s in items]
                sections.append((title, ['Project', 'Drawing', 'Current', 'Recipient', 'Last issue', 'Last valid',
                                         'Last receipt', 'Covered', 'Delivery', 'Receipt', 'Position'], rows))
        return sections, f'{len(statuses)} positions • Current operational status'

    def _rows_gaps(self, drawings, domain):
        gaps = check_size(self.env[STATUS].search(domain + [('redistribution_required', '=', True)], limit=LIMIT+1))
        sections = []
        controller = self.env.user.has_group(CONTROLLER)
        for initial, items in gaps.grouped('missing_distribution').items():
            title = 'Initial Distribution Required' if initial else 'Updated Revision Distribution Required'
            rows = [[s.project_id.name, s.drawing_id.drawing_number, s.drawing_id.name, s.partner_id.name,
                     s.last_issued_revision_id.revision_code, s.current_revision_id.revision_code, s.exception_reason,
                     s.prepared_draft_id.display_name if controller else 'Restricted', s.responsible_user_id.name,
                     'Review draft' if controller and s.prepared_draft_id else 'Prepare issue'] for s in items]
            sections.append((title, ['Project', 'Drawing', 'Title', 'Recipient', 'Previous', 'Target', 'Reason',
                                     'Draft', 'Owner', 'Action'], rows))
        return sections, (f'{len(gaps.drawing_id)} drawings • {len(gaps.partner_id)} recipients • {len(gaps)} positions'
                          + (f' • {len(gaps.prepared_draft_id)} drafts' if controller else ''))

    def _rows_ack(self, drawings, domain):
        items = check_size(self.env[ASSIGN].search(domain + [('issued_at', '!=', False)], limit=LIMIT+1))
        dates = {self.company_id.id: today(self.company_id)}
        rows = []
        required = done = overdue = 0
        for a in items:
            h = a.transmittal_id
            days = age(a, dates)
            if h.state == 'issued' and h.acknowledgement_required:
                required += 1
                done += bool(a.acknowledgement_ids)
                overdue += bool(days)
            rows.append([h.name, h.project_id.name, a.transmittal_recipient_id.recipient_name_snapshot,
                         a.drawing_number, a.revision_code, 'Yes' if h.acknowledgement_required else 'No',
                         h.acknowledgement_due_date, 'Cancelled history' if h.state == 'cancelled' else label(a, 'acknowledgement_status'),
                         label(a, 'acknowledgement_method'), a.acknowledgement_date, days])
        return [('Issued assignments', ['Issue', 'Project', 'Recipient', 'Drawing', 'Revision', 'Required',
                 'Due', 'Status', 'Method', 'Receipt date', 'Days overdue'], rows)], (
            f'{required} required • {done} acknowledged • {required-done} pending • {overdue} overdue • {percent(done, required)} complete. {NOTICE}')

    def _rows_history(self, drawings, domain):
        items = check_size(self.env[DETAIL].search(domain, limit=LIMIT+1))
        rows = []
        for item in items:
            origin, a = item.redistribution_id, item.generated_assignment_id
            h = origin.generated_transmittal_id
            rows.append([origin.name, origin.project_id.name, origin.prepared_by_id.name, origin.prepared_at,
                         item.recipient_name_snapshot, item.drawing_id.drawing_number, item.previous_revision_code_snapshot,
                         item.target_revision_code_snapshot, origin.reason, h.name, label(origin, 'state'), origin.issued_at,
                         f'{origin.cancelled_at} {origin.cancellation_reason}' if origin.cancelled_at else item.released_reason,
                         label(a.transmittal_recipient_id, 'email_status') if a else '', label(a, 'acknowledgement_status') if a else ''])
        return [('Original targets', ['Reference', 'Project', 'Prepared by', 'Prepared', 'Recipient', 'Drawing',
                 'Previous', 'Target', 'Reason', 'Issue', 'State', 'Issued', 'Cancellation / release', 'Email', 'Receipt'], rows)], (
            f'{len(items.redistribution_id)} preparations • {len(items)} targets')

