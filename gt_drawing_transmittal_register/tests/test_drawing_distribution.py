from datetime import timedelta
from psycopg2 import IntegrityError
from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from .common_transmittal import TransmittalCase


@tagged('post_install', '-at_install')
class TestDrawingDistribution(TransmittalCase):
    def test_t201_creation(self):
        self.assertEqual(self.dist.project_id, self.p1)

    def test_t202_duplicate(self):
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.distribution()

    def test_t203_all_scope(self):
        self.assertEqual(self.d1.required_recipient_count, 1)
        self.assertIn(self.dist, self.env['gt.drawing.distribution']._for_drawings(self.d2)[self.d2.id])

    def test_t204_discipline_scope(self):
        self.dist.write({'distribution_scope': 'disciplines', 'discipline_ids': [Command.set(self.discipline.ids)]})
        self.assertTrue(self.dist._allows(self.d1))
        self.d2.write({'discipline_id': False})
        self.assertFalse(self.dist._allows(self.d2))

    def test_t205_selected_scope(self):
        self.dist.write({'distribution_scope': 'drawings', 'drawing_ids': [Command.set(self.d1.ids)]})
        self.assertTrue(self.dist._allows(self.d1))
        self.assertFalse(self.dist._allows(self.d2))

    def test_t206_empty_scope(self):
        for scope in ('disciplines', 'drawings'):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.dist.write({'distribution_scope': scope})

    def test_t207_dates(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.dist.write({'effective_from': '2026-12-12', 'effective_to': '2026-01-01'})

    def test_t208_expired(self):
        self.dist.write({'effective_to': fields.Date.today() - timedelta(days=1)})
        self.assertFalse(self.env['gt.drawing.distribution']._for_drawings(self.d1)[self.d1.id])

    def test_t209_archived(self):
        self.dist.write({'active': False})
        self.assertFalse(self.env['gt.drawing.distribution']._for_drawings(self.d1)[self.d1.id])

    def test_t210_cross_project(self):
        drawing = self.drawing(drawing_number='OTHER', project_id=self.p2.id)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.dist.write({'drawing_ids': [Command.set(drawing.ids)]})

    def test_t211_cross_company_contact(self):
        partner = self.env['res.partner'].create({'name': 'B contact', 'company_id': self.b.id})
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.distribution(partner_id=partner.id)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.model_as('gt.drawing.distribution').with_context(allowed_company_ids=[self.a.id, self.b.id]).create({
                'project_id': self.p1.id, 'company_id': self.a.id, 'partner_id': partner.id})

    def test_t212_history(self):
        record = self.issue()
        snapshot = record.recipient_ids.email_snapshot
        self.dist.write({'active': False, 'email': 'new@example.test', 'recipient_role': 'client'})
        self.assertEqual(record.recipient_ids.email_snapshot, snapshot)
        self.assertEqual(len(record.assignment_ids), 2)

    def test_distribution_retention_and_ownership(self):
        self.dist.write({'distribution_scope': 'disciplines', 'discipline_ids': [Command.set(self.discipline.ids)]})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.discipline.unlink()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.contact.write({'company_id': self.b.id})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env['base.partner.merge.automatic.wizard']._update_foreign_keys(self.contact, self.env['res.partner'].create({'name': 'Merge target'}))

    def test_effective_future_and_contact_archive(self):
        self.dist.write({'effective_from': fields.Date.today() + timedelta(days=1)})
        self.assertFalse(self.dist._allows(self.d1))
        self.dist.write({'effective_from': False})
        self.assertTrue(self.dist._allows(self.d1))
        self.contact.active = False
        self.assertFalse(self.dist._allows(self.d1))

    def test_recipient_count_invalidates_after_scope_changes(self):
        self.assertEqual(self.d1.required_recipient_count, 1)
        self.dist.write({'distribution_scope': 'drawings', 'drawing_ids': [Command.set(self.d2.ids)]})
        self.assertEqual(self.d1.required_recipient_count, 0)
        self.assertEqual(self.d2.required_recipient_count, 1)
        self.dist.write({'active': False})
        self.assertEqual(self.d2.required_recipient_count, 0)

    def test_audit_phase2_only_project_ownership(self):
        plan = self.env['account.analytic.plan'].create({'name': 'Phase2-only ownership plan'})
        account = self.env['account.analytic.account'].create({
            'name': 'Other company account', 'plan_id': plan.id, 'company_id': self.b.id})
        for model in ('gt.drawing.distribution', 'gt.drawing.transmittal'):
            project = self.env['project.project'].create({
                'name': 'Phase2-only ' + model, 'company_id': self.a.id,
                'privacy_visibility': 'employees', 'drawing_user_ids': [Command.set(self.controller.ids)]})
            values = {'project_id': project.id, 'company_id': self.a.id}
            values.update({'partner_id': self.contact.id} if model.endswith('distribution') else {'subject': 'Header without drawing history'})
            record = self.model_as(model).create(values)
            self.assertFalse(project.drawing_ids)
            with self.assertRaises(ValidationError), self.cr.savepoint():
                project.write({'company_id': self.b.id})
            with self.assertRaises(ValidationError), self.cr.savepoint():
                project.write({'account_id': account.id})
                project.flush_recordset(['company_id'])
            self.assertEqual(project.company_id, self.a)
            self.assertEqual(record.company_id, self.a)
