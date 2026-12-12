"""P5 regression on the exact phase 1–4 fixtures."""
from datetime import timedelta
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common import PREFIX
from .common_communication import PortalCase
from .common_matrix import MatrixCase
from ..models.drawing_reports import TITLES, WIZARD

CENTER = 'gt.drawing.dashboard'


@tagged('post_install', '-at_install', 'drawing_phase5')
class TestControlCenter(MatrixCase):
    def data(self, user=None, **filters):
        return self.model_as(CENTER, user).dashboard(dict(drawing=self.d1.id, **filters))

    def render(self, name, record, user=None):
        body, kind = self.model_as('ir.actions.report', user)._render_qweb_html(PREFIX + name, record.ids)
        self.assertEqual(kind, 'html')
        return body.decode()

    def test_p5_001_040_metrics(self):
        self.assertEqual(self.env.ref(PREFIX + 'action_control_center').tag, 'gt_drawing.center')
        self.assertEqual(self.data()['counts']['missing'], 1)
        self.assertEqual(self.data()['completion'], 'N/A')
        h = self.issued()
        filters = dict(company=self.a.id, project=self.p1.id, discipline=self.discipline.id,
                       recipient=self.contact.id, drawing=self.d1.id)
        data = self.model_as(CENTER).dashboard(filters)
        self.assertEqual(data['coverage'], '100.00%')
        self.assertEqual(data['completion'], '0.00%')
        for key in ['registered', 'published', 'issued', 'positions', 'covered', 'pending', 'waiting']:
            self.assertEqual(data['counts'][key], 1, key)
        self.assertEqual(sum(data['counts'][key] for key in
            ['acknowledged', 'waiting', 'optional', 'outdated', 'missing', 'other']), 1)
        self.assertTrue(data['months'] and data['recent'] and data['disciplines'])
        self.portal_ack(h.assignment_ids.filtered(lambda a: a.drawing_id == self.d1))
        self.assertEqual(self.data()['completion'], '100.00%')
        self.next_published()
        old = self.data(period='custom', start='1999-01-01', end='1999-01-31')
        self.assertFalse(old['months'])
        self.assertEqual(old['counts']['outdated'], 1)
        self.assertEqual(old['counts']['acknowledged'], 0)
        self.assertEqual(len(old['projects']), 1)
        self.generate()
        self.assertEqual(self.data()['counts']['drafts'], 1)
        for key in ('registered', 'pending', 'outdated', 'drafts', 'gaps'):
            action = self.model_as(CENTER).dashboard({'drawing': self.d1.id}, key)
            self.assertEqual(self.model_as(action['res_model']).search_count(action['domain']),
                             self.data()['counts'][key])
        self.cancel(h)
        self.assertEqual(self.data()['counts']['issued'], 0)
        self.assertTrue(self.data()['months'])

    def test_p5_041_071_reports(self):
        h = self.transmittal()
        self.assertIn('NOT ISSUED', self.render('formal', h))
        self.issue(h)
        self.next_published()
        self.generate()
        self.assertIn('A-001 / A', self.render('formal', h))
        self.assertIn('A-001', self.render('individual', h.recipient_ids, self.client))
        for key, title in TITLES.items():
            w = self.model_as(WIZARD).create(dict(report_type=key, company_id=self.a.id))
            self.assertEqual(w.action_print()['report_name'], PREFIX + 'schedule')
            self.assertIn(title.upper(), self.render('schedule', w))
        self.cancel(h)
        self.assertIn('CANCELLED', self.render('formal', h))
        w.write(dict(date_from=self.today, date_to=self.today - timedelta(days=1)))
        with self.assertRaises(ValidationError):
            w.action_print()

    def test_p5_075_098_access(self):
        h = self.issued(internal_notes='SECRET STAFF NOTES')
        for user in (self.viewer, self.pm, self.controller, self.manager):
            self.assertEqual(self.data(user)['counts']['issued'], 1)
        self.assertFalse(self.data(self.viewer)['controller'])
        self.assertFalse(self.model_as(CENTER, self.outsider).dashboard({})['recent'])
        for filters in [dict(company=self.b.id), dict(project=self.pb.id),
                        dict(recipient=self.portal.partner_id.id), dict(drawing=True)]:
            with self.assertRaises(AccessError):
                self.model_as(CENTER).dashboard(filters)
        with self.assertRaises(AccessError):
            self.model_as(CENTER, self.client).dashboard({})
        with self.assertRaises(AccessError):
            self.model_as(CENTER, self.outsider).dashboard({}, 'issued_at/' + str(h.id))
        for user in (self.portal, self.outsider, self.client):
            with self.assertRaises(AccessError):
                self.render('formal', h, user)
        with self.assertRaises(AccessError):
            self.render('individual', h.recipient_ids, self.portal)
        individual = self.render('individual', h.recipient_ids, self.client)
        self.assertNotIn('SECRET STAFF NOTES', individual)
        w = self.model_as(WIZARD).create(dict(company_id=self.a.id))
        with self.assertRaises(AccessError):
            w.with_context(active_ids=[h.id], active_model=h._name).action_print()
        with self.assertRaises(AccessError):
            self.render('schedule', w, self.viewer)

    def test_p5_filter_boundaries(self):
        self.d2.with_user(self.manager).action_archive()
        dashboard = self.model_as(CENTER)
        data = dashboard.dashboard({})
        self.assertEqual(data['counts']['archived'], 1)
        self.assertEqual(data['counts']['registered'], 1)
        self.assertEqual(dashboard.dashboard({'project': self.p2.id})['coverage'], 'N/A')
        for name in ('month', 'last', 'quarter', 'year'):
            self.assertEqual(dashboard.dashboard({'period': name})['counts']['missing'], 1)
        with self.assertRaises(ValidationError):
            dashboard.dashboard(dict(period='custom', start='2026-02-01', end='2026-01-01'))
        wizard = self.model_as(WIZARD)
        with self.assertRaises(AccessError):
            wizard.with_user(self.outsider).create(dict(drawing_ids=[Command.set(self.d1.ids)]))
        with self.assertRaises(AccessError):
            wizard.create(dict(project_ids=[Command.set(self.pb.ids)])).action_print()
        with self.assertRaises(AccessError):
            wizard.create(dict(recipient_ids=[Command.set(self.portal.partner_id.ids)])).action_print()
        with self.assertRaises(AccessError):
            wizard.create(dict(project_ids=[Command.set(self.p2.ids)], drawing_ids=[Command.set(self.d1.ids)])).action_print()
        empty = wizard.create(dict(project_ids=[Command.set(self.p2.ids)]))
        self.assertIn('0 drawings', self.render('schedule', empty))

    def test_p5_restricted_assignment_snapshot(self):
        self.dist.write(dict(distribution_scope='drawings', drawing_ids=[Command.set(self.d1.ids)]))
        self.distribution(partner_id=self.portal.partner_id.id)
        draft = self.transmittal()
        mine = draft.recipient_ids.filtered(lambda r: r.partner_id == self.contact)
        with self.assertRaises(AccessError):
            self.render('individual', mine, self.client)
        self.issue(draft)
        self.next_published()
        body = self.render('individual', mine, self.client)
        self.assertIn('A-001', body)
        self.assertNotIn('B-002', body)
        self.assertNotIn(self.portal.name, body)
        with self.assertRaises(AccessError):
            self.render('individual', draft.recipient_ids - mine, self.client)
        self.assertFalse(self.env.ref(PREFIX + 'print_individual').attachment_use)
        self.assertIn('B-002', self.render('formal', draft))

    def test_p5_099_118_contracts(self):
        for user in (self.viewer, self.controller, self.manager, self.pm):
            model = self.model_as(WIZARD, user)
            self.assertIn('action_print', model.get_view(view_type='form')['arch'])
            self.assertTrue(model.fields_get()['company_id']['required'])
            project = self.p1.with_user(user).with_context(allowed_company_ids=self.a.ids)
            self.assertEqual(project.action_control_center()['params']['project'], project.id)
            self.assertIn(('project_id', '=', project.id), project.action_project_revisions()['domain'])


@tagged('post_install', '-at_install', 'drawing_phase5')
class TestIntegrated(MatrixCase, PortalCase):
    render = TestControlCenter.render

    def test_p5_integrated(self):
        self.p1.name = 'Commercial Building Construction'
        self.pb.name = 'Industrial Plant Expansion'
        drawing = self.drawing(drawing_number='STR-001', name='Structural Foundation',
                               responsible_user_id=self.controller.id)
        self.published(self.revision(drawing, revision_code='R01'))
        people = [self.client]
        self.contact.name = 'Architect'
        for i, name in enumerate(['Site Engineer', 'Civil Contractor', 'Structural Consultant']):
            partner = self.env['res.partner'].create(dict(name=name, email=f'person{i}@example.test'))
            people.append(self.account(partner))
            self.distribution(partner_id=partner.id)

        def counts(**expected):
            result = self.model_as(CENTER).dashboard({'drawing': drawing.id, 'owner': self.controller.id})
            self.assertEqual({k: result['counts'][k] for k in expected}, expected)

        counts(published=1, missing=4)
        h = self.issue(self.transmittal(drawings=drawing, acknowledgement_required=True,
                                        acknowledgement_due_date=self.today))
        counts(covered=4, missing=0, issued=1, pending=4)
        h.action_send_transmittal()
        for i, event in enumerate(h.delivery_ids):
            self.transport(event.sudo().mail_id, 'connect' if i == 3 else None)
        counts(failed=1)
        for person in people[:2]:
            self.portal_ack(h.assignment_ids.filtered(lambda a: a.partner_id == person.partner_id), person)
        counts(done=2, pending=2)
        self.published(self.revision(drawing, revision_code='R02'))
        counts(outdated=4, acknowledged=0, done=2)
        w = self.preview(drawing)
        w.write(dict(acknowledgement_required=True, acknowledgement_due_date=self.today))
        new = self.generate(w)
        counts(drafts=1, gaps=4)
        self.issue(new)
        counts(covered=4, outdated=0)
        self.portal_ack(new.assignment_ids.filtered(lambda a: a.partner_id == self.contact))
        counts(acknowledged=1, done=3, pending=5)
        future = self.today + timedelta(days=9)
        with patch('odoo.addons.gt_drawing_transmittal_register.models.drawing_dashboard.today', return_value=future), \
             patch('odoo.addons.gt_drawing_transmittal_register.models.recipient_status.today', return_value=future):
            self.env['gt.drawing.recipient.status']._refresh(drawing)
            counts(overdue=5, age8=5)
            items = self.model_as('gt.drawing.followup').search([('drawing_id', '=', drawing.id), ('state', '=', 'open')])
            first = items.activity_id.ids
            self.env['gt.drawing.recipient.status']._refresh(drawing)
            self.assertEqual(len(first), 5)
            self.assertEqual(items.activity_id.ids, first)
        individual = self.render('individual', new.recipient_ids.filtered(lambda r: r.partner_id == self.contact), self.client)
        self.assertIn('R02', individual)
        self.assertNotIn('Site Engineer', individual)
        self.assertIn('R01', self.render('formal', h))
        for key in TITLES:
            report = self.model_as(WIZARD).create(dict(report_type=key, company_id=self.a.id,
                                                       drawing_ids=[(6, 0, drawing.ids)]))
            with patch('odoo.addons.gt_drawing_transmittal_register.models.drawing_reports.today', return_value=future):
                html = self.render('schedule', report)
            self.assertIn('0 positions' if key == 'gaps' else 'STR-001', html)
            if key == 'ack':
                self.assertIn('5 pending • 5 overdue', html)
                self.assertIn('37.50% complete', html)
        self.outsider.write(dict(company_id=self.b.id, company_ids=[Command.set(self.b.ids)]))
        other = self.env(user=self.outsider.id, context={'allowed_company_ids': self.b.ids})
        self.assertEqual(other[CENTER].dashboard({})['counts']['registered'], 0)
        with self.assertRaises(AccessError):
            other[CENTER].dashboard({'project': self.p1.id})
        with self.assertRaises(AccessError):
            new.with_env(other).read(['name'])
        with self.assertRaises(AccessError):
            drawing.current_revision_id.with_env(other).read(['file_data'])
        with self.assertRaises(AccessError):
            other['ir.actions.report']._render_qweb_html(PREFIX + 'formal', new.ids)
        self.login_as(self.outsider)
        self.assertEqual(self.url_open(self.detail(new)).status_code, 404)
        self.login_as(self.client)
        own = new.assignment_ids.filtered(lambda a: a.partner_id == self.contact)
        page = self.url_open(self.detail(new))
        self.assertEqual(page.status_code, 200)
        self.assertIn('STR-001', page.text)
        self.assertNotIn('Site Engineer', page.text)
        self.assertEqual(self.url_open(self.download(own)).status_code, 200)
        self.assertEqual(self.url_open(self.download((new.assignment_ids - own)[0])).status_code, 404)


@tagged('post_install', '-at_install', 'drawing_phase5')
class TestReportPortal(PortalCase):
    def test_p5_093_097_portal(self):
        self.distribution(partner_id=self.portal.partner_id.id)
        h = self.issued()
        self.login_as()
        self.assertIn('Pending drawing acknowledgements', self.url_open('/my/home').text)
        self.assertIn('Download my transmittal PDF', self.url_open(self.detail(h)).text)
        self.assertEqual(self.url_open(self.detail(h) + '/pdf?recipient_id=1').status_code, 404)
        self.post(h, h.assignment_ids.filtered(lambda a: a.partner_id == self.contact)[:1])
        self.assertIn('Receipt recorded', self.url_open(self.detail(h)).text)
        self.login_as(self.make_user('other_portal', 'base.group_portal'))
        self.assertEqual(self.url_open(self.detail(h) + '/pdf').status_code, 404)

