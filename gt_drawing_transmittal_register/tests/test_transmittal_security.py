from lxml import etree
from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from .common_transmittal import TransmittalCase
from .common import PREFIX


@tagged('post_install', '-at_install')
class TestTransmittalSecurity(TransmittalCase):
    def test_t263_viewer_issue_denied(self):
        record = self.transmittal()
        with self.assertRaises(AccessError):
            record.with_user(self.viewer).action_issue()
        with self.assertRaises(AccessError):
            record.with_user(self.pm).action_issue()

    def test_t264_project_denied(self):
        record = self.issue()
        for records in (record, record.line_ids, record.recipient_ids, record.assignment_ids, self.dist):
            with self.assertRaises(AccessError):
                records.with_user(self.outsider).check_access('read')

    def test_t265_company_denied(self):
        record = self.issue()
        for records in (record, record.line_ids, record.recipient_ids, record.assignment_ids, self.dist):
            with self.assertRaises(AccessError):
                records.with_user(self.manager).with_context(allowed_company_ids=[self.b.id]).check_access('read')

    def test_t266_portal_denied(self):
        for model in ('distribution', 'transmittal', 'transmittal.line', 'transmittal.recipient', 'transmittal.assignment',
                      'prepare.transmittal.wizard', 'cancel.transmittal.wizard'):
            with self.assertRaises(AccessError):
                self.model_as('gt.drawing.' + model, self.portal).search([])

    def test_t267_state_write(self):
        record = self.transmittal()
        with self.assertRaises(AccessError), self.cr.savepoint():
            record.write({'state': 'issued'})
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.transmittal(state='issued')

    def test_t268_public_actions(self):
        record = self.transmittal()
        for name in ('action_prepare_recipients', 'action_refresh_revisions', 'action_review_revisions', 'action_duplicate_as_draft', 'action_cancel'):
            with self.assertRaises(AccessError), self.cr.savepoint():
                getattr(record.with_user(self.outsider), name)()

    def test_t269_import_bypass(self):
        result = self.model_as('gt.drawing.transmittal').load(
            ['project_id/.id', 'company_id/.id', 'subject', 'state'],
            [[str(self.p1.id), str(self.a.id), 'Imported forged issue', 'issued']])
        self.assertFalse(result['ids'])
        self.assertTrue(result['messages'])

    def test_t270_context_bypass(self):
        record = self.model_as('gt.drawing.transmittal').with_context(
            default_state='issued', default_name='FORGED', default_issued_at='2026-01-01',
            default_review_required=False, _gt_transmittal_bypass=True).create({
                'project_id': self.p1.id, 'company_id': self.a.id, 'subject': 'Context attempt'})
        self.assertEqual(record.state, 'draft')
        self.assertEqual(record.name, 'Draft')
        self.assertFalse(record.issued_at)
        self.assertTrue(record.review_required)
        issued = self.issue()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            issued.with_context(_gt_transmittal_bypass=True).write({'subject': 'forged'})

    def test_t271_authorized_counts(self):
        self.issue()
        self.transmittal()
        self.assertEqual(self.p1.with_user(self.viewer).transmittal_count, 1)
        self.assertEqual(self.p1.with_user(self.controller).transmittal_count, 2)
        self.assertEqual(self.p1.with_user(self.outsider).transmittal_count, 0)
        self.assertEqual(self.p1.with_user(self.outsider).distribution_contact_count, 0)
        self.assertEqual(self.d1.with_user(self.viewer).transmittal_count, 1)
        self.assertEqual(self.d1.with_user(self.viewer).required_recipient_count, 1)
        with self.assertRaises(AccessError):
            self.p1.with_user(self.outsider).action_open_transmittals()

    def test_t272_wizard_active_ids(self):
        wizard = self.model_as('gt.drawing.prepare.transmittal.wizard', self.outsider)
        with self.assertRaises(AccessError):
            wizard.with_context(active_model=self.d1._name, active_ids=self.d1.ids).default_get(['drawing_ids', 'project_id', 'company_id'])
        with self.assertRaises(AccessError), self.cr.savepoint():
            wizard.create({'project_id': self.p1.id, 'company_id': self.a.id,
                'subject': 'Forged wizard', 'drawing_ids': [Command.set(self.d1.ids)]})
        wizard = wizard.create({'project_id': self.p1.id, 'company_id': self.a.id, 'subject': 'Forged empty wizard'})
        with self.assertRaises(AccessError), self.cr.savepoint():
            wizard.action_prepare()

    def test_t285_backend_view_contracts(self):
        for user in (self.viewer, self.controller, self.manager, self.pm):
            model = self.model_as('gt.drawing.transmittal', user)
            form = model.get_view(self.env.ref(PREFIX + 'view_transmittal_form').id, 'form')
            arch = etree.fromstring(form['arch'])
            buttons = set(arch.xpath('//button/@name'))
            controller = user in (self.controller, self.manager)
            self.assertEqual('action_issue' in buttons, controller)
            self.assertEqual('action_cancel' in buttons, user == self.manager)
            self.assertEqual(arch.xpath('//notebook/page/@string'), [
                'Drawings', 'Recipients', 'Distribution Assignments', 'Remarks', 'Audit Information',
                'Delivery History', 'Acknowledgements'])
            for field in ('delivery_ids', 'acknowledgement_ids'):
                self.assertTrue(arch.xpath(f"//notebook/page/field[@name='{field}'][@readonly='1']"))
            self.assertTrue(arch.xpath("//field[@name='line_ids'][@readonly=\"state != 'draft'\"]"))
            for view, kind in (('view_transmittal_list', 'list'), ('view_transmittal_search', 'search'),
                               ('view_distribution_form', 'form'), ('view_distribution_list', 'list')):
                target = model if 'transmittal' in view else self.model_as('gt.drawing.distribution', user)
                result = target.get_view(self.env.ref(PREFIX + view).id, kind)
                self.assertTrue(result['arch'])
        line = self.model_as('gt.drawing.transmittal.line').new({'drawing_id': self.d1.id})
        line._onchange_drawing()
        self.assertEqual(line.revision_id, self.r1)
        self.assertIn("('project_id', '=', project_id)", line._fields['drawing_id'].domain)
        project = self.p1.with_user(self.viewer)
        self.assertEqual(project.action_open_transmittals()['domain'], [('project_id', '=', project.id)])
        self.assertEqual(project.action_open_distribution()['context']['default_company_id'], self.a.id)
        self.assertTrue(self.env.ref(PREFIX + 'menu_transmittals').action)
        metadata = self.model_as('gt.drawing.transmittal').fields_get()
        for name in ('company_id', 'project_id', 'subject', 'issue_purpose'):
            self.assertTrue(metadata[name]['required'])
        for name in ('state', 'issued_at', 'issued_by_id', 'name'):
            self.assertTrue(metadata[name]['readonly'])

    def test_viewer_draft_hidden_cancelled_issue_visible(self):
        draft = self.transmittal()
        with self.assertRaises(AccessError):
            draft.with_user(self.viewer).check_access('read')
        issued = self.issue()
        self.cancel(issued)
        issued.with_user(self.viewer).check_access('read')
        self.cancel(draft)
        with self.assertRaises(AccessError):
            draft.with_user(self.viewer).check_access('read')

    def test_child_parent_reassignment_and_forged_snapshots(self):
        record = self.transmittal()
        other = self.transmittal()
        for records in (record.line_ids, record.recipient_ids, record.assignment_ids):
            with self.assertRaises(AccessError), self.cr.savepoint():
                records.write({'transmittal_id': other.id})
        with self.assertRaises(AccessError), self.cr.savepoint():
            record.line_ids.write({'file_checksum_snapshot': 'forged'})
        with self.assertRaises(AccessError), self.cr.savepoint():
            record.recipient_ids.write({'partner_id': self.contact.id})
