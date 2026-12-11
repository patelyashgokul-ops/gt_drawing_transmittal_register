import base64
from odoo import Command
from odoo.tests.common import TransactionCase


def valid_pdf():
    """Deterministic one-page PDF with a real cross-reference table."""
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Contents 4 0 R >>',
               b'<< /Length 0 >>\nstream\n\nendstream']
    data = b'%PDF-1.4\n'
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += str(number).encode() + b' 0 obj\n' + obj + b'\nendobj\n'
    startxref = len(data)
    data += b'xref\n0 5\n0000000000 65535 f \n'
    data += b''.join(('%010d 00000 n \n' % offset).encode() for offset in offsets)
    data += b'trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n' + str(startxref).encode() + b'\n%%EOF\n'
    return base64.b64encode(data).decode()


PDF = valid_pdf()
PREFIX = 'gt_drawing_transmittal_register.'


class DrawingCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.a = cls.env['res.company'].create({'name': 'DTR Company A'})
        cls.b = cls.env['res.company'].create({'name': 'DTR Company B'})
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.a.id, cls.b.id]))
        cls.viewer = cls.make_user('viewer', PREFIX + 'group_drawing_viewer')
        cls.controller = cls.make_user('controller', PREFIX + 'group_document_controller')
        cls.manager = cls.make_user('manager', PREFIX + 'group_drawing_manager')
        cls.outsider = cls.make_user('outsider', PREFIX + 'group_document_controller')
        cls.pm = cls.make_user('project_manager', 'project.group_project_manager')
        cls.portal = cls.make_user('portal', 'base.group_portal')
        authorized = [cls.viewer.id, cls.controller.id, cls.manager.id, cls.pm.id]
        cls.p1 = cls.env['project.project'].create({'name': 'DTR A1', 'company_id': cls.a.id,
            'privacy_visibility': 'employees', 'drawing_user_ids': [Command.set(authorized)]})
        cls.p2 = cls.env['project.project'].create({'name': 'DTR A2', 'company_id': cls.a.id,
            'privacy_visibility': 'employees', 'drawing_user_ids': [Command.set(authorized)]})
        cls.pb = cls.env['project.project'].create({'name': 'DTR B1', 'company_id': cls.b.id,
            'privacy_visibility': 'employees', 'drawing_user_ids': [Command.set(authorized)]})
        cls.discipline = cls.env['gt.drawing.discipline'].create({'name': 'Structural', 'code': 'STR', 'company_id': cls.a.id})

    @classmethod
    def make_user(cls, name, group):
        return cls.env['res.users'].with_context(no_reset_password=True).create({'name': 'DTR ' + name,
            'login': 'dtr_test_' + name, 'company_id': cls.a.id, 'company_ids': [Command.set([cls.a.id, cls.b.id])],
            'group_ids': [Command.set([cls.env.ref(group).id])]})

    def model_as(self, model, user=None):
        return self.env[model].with_user(user or self.controller).with_context(allowed_company_ids=[self.a.id])

    def drawing(self, **extra):
        return self.model_as('gt.drawing.register').create(dict({'drawing_number': 'A-001', 'name': 'Foundation',
            'project_id': self.p1.id, 'company_id': self.a.id, 'discipline_id': self.discipline.id}, **extra))

    def revision(self, drawing=None, **extra):
        return self.model_as('gt.drawing.revision').create(dict({'drawing_id': (drawing or self.drawing()).id,
            'revision_code': 'A', 'file_data': PDF, 'file_name': 'drawing.pdf'}, **extra))

    def approved(self, revision=None):
        revision = revision or self.revision()
        revision.action_submit()
        revision.with_user(self.manager).action_approve()
        return revision

    def published(self, revision=None):
        revision = self.approved(revision)
        revision.with_user(self.manager).action_publish()
        return revision

    def attachment(self, revision):
        return self.env['ir.attachment'].sudo().search([('res_model', '=', revision._name), ('res_id', '=', revision.id), ('res_field', '=', 'file_data')])
