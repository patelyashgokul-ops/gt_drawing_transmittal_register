"""P5 regression on the exact phase 1–4 fixtures."""
from datetime import timedelta
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common import PREFIX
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

    def test_p5_099_118_contracts(self):
        for user in (self.viewer, self.controller, self.manager, self.pm):
            model = self.model_as(WIZARD, user)
            self.assertIn('action_print', model.get_view(view_type='form')['arch'])
            self.assertTrue(model.fields_get()['company_id']['required'])
            project = self.p1.with_user(user).with_context(allowed_company_ids=self.a.ids)
            self.assertEqual(project.action_control_center()['params']['project'], project.id)
            self.assertIn(('project_id', '=', project.id), project.action_project_revisions()['domain'])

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
            html = self.render('schedule', report)
            self.assertIn('0 positions' if key == 'gaps' else 'STR-001', html)

