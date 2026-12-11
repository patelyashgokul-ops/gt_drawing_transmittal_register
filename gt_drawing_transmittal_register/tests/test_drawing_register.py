from odoo.exceptions import AccessError, ValidationError
from psycopg2 import IntegrityError
from odoo.tests import tagged
from .common import DrawingCase


@tagged('post_install', '-at_install')
class TestDrawingRegister(DrawingCase):
    def test_computed_project_company_cannot_drift_from_history(self):
        revision = self.published()
        plan = self.env['account.analytic.plan'].create({'name': 'Drawing ownership plan'})
        account = self.env['account.analytic.account'].create({'name': 'Other company account',
            'plan_id': plan.id, 'company_id': self.b.id})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.p1.write({'account_id': account.id})
            self.p1.flush_recordset(['company_id'])
        self.assertEqual(self.p1.company_id, revision.company_id)
        unrelated = self.env['project.project'].create({'name': 'Project without drawing history', 'company_id': self.a.id})
        unrelated.write({'account_id': account.id})
        unrelated.flush_recordset(['company_id'])
        self.assertEqual(unrelated.company_id, self.b)

    def test_context_discipline_code_cannot_bypass_normalization(self):
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.env['gt.drawing.discipline'].with_context(default_code=' str ').create({
                'name': 'Context duplicate', 'company_id': self.a.id})

    def test_t02_creation(self):
        drawing = self.drawing()
        self.assertEqual(drawing.project_id, self.p1)
        self.assertEqual(drawing.company_id, self.a)

    def test_t03_missing_number(self):
        for value in (False, '', '   '):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.drawing(drawing_number=value)

    def test_t04_duplicate_number(self):
        self.drawing()
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.drawing()

    def test_t05_normalized_duplicate(self):
        self.drawing(drawing_number=' a-001 ')
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.drawing(drawing_number='A-001')

    def test_t06_separate_project(self):
        one = self.drawing()
        two = self.drawing(project_id=self.p2.id)
        self.assertNotEqual(one, two)

    def test_t07_company_mismatch(self):
        with self.assertRaises((AccessError, ValidationError)), self.cr.savepoint():
            self.drawing(company_id=self.b.id)

    def test_t08_discipline_mismatch(self):
        discipline = self.env['gt.drawing.discipline'].create({'name': 'Other', 'code': 'STR', 'company_id': self.b.id})
        with self.assertRaises((AccessError, ValidationError)), self.cr.savepoint():
            self.drawing(discipline_id=discipline.id)

    def test_discipline_normalization_and_history(self):
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.env['gt.drawing.discipline'].create({'name': 'Duplicate', 'code': ' str ', 'company_id': self.a.id})
        self.drawing()
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.discipline.unlink()
        self.discipline.active = False
        self.assertFalse(self.discipline.active)

    def test_t28_current_pointer(self):
        drawing = self.drawing()
        for context in ({}, {'tracking_disable': True, '_gt_file_cap': True}):
            with self.assertRaises(AccessError), self.cr.savepoint():
                drawing.with_context(**context).write({'current_revision_id': False})

    def test_historical_ownership(self):
        revision = self.revision()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            revision.drawing_id.write({'project_id': self.p2.id})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.p1.write({'company_id': self.b.id})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            revision.drawing_id.with_user(self.manager).unlink()

    def test_shared_project_rejected(self):
        project = self.env['project.project'].create({'name': 'Shared', 'company_id': False, 'user_id': self.manager.id})
        with self.assertRaises((AccessError, ValidationError)), self.cr.savepoint():
            self.drawing(project_id=project.id)

    def test_archive_authorization(self):
        drawing = self.drawing()
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.drawing(drawing_number='ARCHIVED', active=False)
        for value in (0, None, ''):
            with self.assertRaises(AccessError), self.cr.savepoint():
                self.drawing(drawing_number='ARCHIVED-COERCION', active=value)
        from_context = self.model_as('gt.drawing.register').with_context(default_active=False).create({
            'drawing_number': 'CONTEXT', 'name': 'Context', 'project_id': self.p1.id, 'company_id': self.a.id})
        self.assertTrue(from_context.active)
        with self.assertRaises(AccessError), self.cr.savepoint():
            drawing.action_archive()
        drawing.with_user(self.manager).action_archive()
        self.assertFalse(drawing.active)

    def test_onchange_and_ui_contract(self):
        from lxml import etree
        drawing = self.model_as('gt.drawing.register').new({'project_id': self.p1.id})
        drawing._onchange_project_id()
        self.assertEqual(drawing.company_id, self.a)
        for model in ('gt.drawing.register', 'gt.drawing.revision'):
            for user in (self.viewer, self.controller, self.manager, self.pm):
                for kind in ('list', 'form', 'search'):
                    result = self.model_as(model, user).get_view(view_type=kind)
                    self.assertIn('<' + kind, result['arch'])
        for user in (self.viewer, self.controller, self.manager, self.pm):
            model = self.model_as('gt.drawing.revision', user)
            form = etree.fromstring(model.get_view(view_type='form')['arch'].encode())
            for action in ('action_approve', 'action_reject', 'action_publish'):
                self.assertEqual(bool(form.xpath("//button[@name='%s']" % action)), user == self.manager)
            self.assertEqual(bool(form.xpath("//button[@name='action_submit']")), user in (self.controller, self.manager))
            if user in (self.viewer, self.pm):
                self.assertEqual(form.get('edit'), 'False')
                self.assertEqual(form.get('create'), 'False')
            binary = form.xpath("//field[@name='file_data']")[0]
            self.assertEqual(binary.get('readonly'), "state != 'draft'")
        fields = self.model_as('gt.drawing.register').fields_get()
        for name in ('drawing_number', 'name', 'project_id', 'company_id'):
            self.assertTrue(fields[name]['required'])
        self.assertIn('company_id', fields['discipline_id']['domain'])
        self.assertTrue(fields['current_revision_id']['readonly'])
        for action, model in (('action_drawings', 'gt.drawing.register'), ('action_revisions', 'gt.drawing.revision'), ('action_disciplines', 'gt.drawing.discipline')):
            self.assertEqual(self.env.ref('gt_drawing_transmittal_register.' + action).res_model, model)
