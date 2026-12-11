from odoo.exceptions import AccessError
from odoo.tests import tagged
from .common import DrawingCase, PDF


@tagged('post_install', '-at_install')
class TestDrawingSecurity(DrawingCase):
    def test_t31_viewer_readonly(self):
        revision = self.published()
        revision.with_user(self.viewer).check_access('read')
        for record, vals in ((revision, {'file_name': 'new.pdf'}), (revision.drawing_id, {'name': 'new'})):
            with self.assertRaises(AccessError), self.cr.savepoint():
                record.with_user(self.viewer).write(vals)

    def test_t32_project_denied(self):
        revision = self.published()
        for record in (revision, revision.drawing_id):
            with self.assertRaises(AccessError):
                record.with_user(self.outsider).check_access('read')
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.model_as('gt.drawing.register', self.outsider).create({'drawing_number': 'X', 'name': 'X', 'project_id': self.p1.id, 'company_id': self.a.id})

    def test_t33_company_denied(self):
        revision = self.published()
        with self.assertRaises(AccessError):
            revision.with_user(self.manager).with_context(allowed_company_ids=[self.b.id]).check_access('read')

    def test_t34_download_denied(self):
        revision = self.published()
        attachment = self.attachment(revision)
        for user in (self.outsider, self.portal):
            binary = self.model_as('ir.binary', user)
            for model, record_id, field in ((revision._name, revision.id, 'file_data'), ('ir.attachment', attachment.id, 'raw')):
                with self.assertRaises(AccessError):
                    binary._find_record(res_model=model, res_id=record_id, field=field, access_token='forged')
            with self.assertRaises(AccessError):
                attachment.with_user(user).check_access('read')

    def test_t35_portal_denied(self):
        revision = self.published()
        for model in ('gt.drawing.register', 'gt.drawing.revision', 'gt.drawing.discipline'):
            with self.assertRaises(AccessError):
                self.model_as(model, self.portal).search([])
        with self.assertRaises(AccessError):
            revision.with_user(self.portal).read(['file_data'])

    def test_t36_project_action_count(self):
        self.published()
        project = self.p1.with_user(self.viewer)
        self.assertEqual(project.drawing_count, 1)
        self.assertEqual(project.action_open_drawings()['domain'], [('project_id', '=', project.id)])
        self.assertEqual(self.p1.with_user(self.outsider).drawing_count, 0)
        with self.assertRaises(AccessError):
            self.p1.with_user(self.outsider).action_open_drawings()

    def test_draft_file_visibility_and_alternate_upload(self):
        revision = self.revision()
        with self.assertRaises(AccessError):
            revision.with_user(self.viewer).read(['file_data'])
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.model_as('ir.attachment').create({'name': 'alternate.pdf', 'datas': PDF, 'res_model': revision._name,
                'res_id': revision.id, 'res_field': 'file_data'})
        import base64
        from odoo.tools.binary import BinaryBytes
        unrelated = self.model_as('ir.attachment').create({'name': 'ordinary.txt', 'raw': BinaryBytes(base64.b64decode(PDF))})
        unrelated.write({'name': 'renamed.txt'})
        unrelated.unlink()

    def test_project_authorization_cannot_self_grant(self):
        from odoo import Command
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.p1.with_user(self.outsider).write({'drawing_user_ids': [Command.link(self.outsider.id)]})

    def test_authorized_binary_download_and_no_tokens(self):
        revision = self.published()
        attachment = self.attachment(revision)
        binary = self.model_as('ir.binary', self.viewer)
        result = binary._find_record(res_model=revision._name, res_id=revision.id, field='file_data')
        self.assertEqual(result.file_data.to_base64(), PDF)
        result = binary._find_record(res_model='ir.attachment', res_id=attachment.id, field='raw')
        self.assertEqual(result.id, attachment.id)
        with self.assertRaises(AccessError), self.cr.savepoint():
            attachment.with_user(self.manager).generate_access_token()
