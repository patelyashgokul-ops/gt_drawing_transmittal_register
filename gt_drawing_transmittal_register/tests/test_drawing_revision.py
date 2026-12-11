import base64
import hashlib
from unittest.mock import patch
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from psycopg2 import IntegrityError
from .common import DrawingCase, PDF


@tagged('post_install', '-at_install')
class TestDrawingRevision(DrawingCase):
    def test_context_revision_code_cannot_bypass_normalization(self):
        first = self.revision()
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.model_as('gt.drawing.revision').with_context(
                default_revision_code=' a ', default_normalized_revision_code='FORGED').create({'drawing_id': first.drawing_id.id})

    def test_empty_upload_is_rejected(self):
        from odoo.tools.binary import BinaryBytes
        drawing = self.drawing()
        for value in ('', b'', BinaryBytes(b''), {'filename': 'empty.pdf', 'content': ''}):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.revision(drawing, file_data=value, file_name='empty.pdf')

    def test_t09_multiple_revisions(self):
        first = self.revision()
        second = self.revision(first.drawing_id, revision_code='P01')
        self.assertEqual((first.revision_sequence, second.revision_sequence), (1, 2))

    def test_t10_duplicate_code(self):
        first = self.revision()
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.revision(first.drawing_id, revision_code=' a ')

    def test_t11_duplicate_sequence(self):
        first = self.revision()
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.revision(first.drawing_id, revision_code='B', revision_sequence=1)
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.revision(first.drawing_id, revision_code='C', revision_sequence=0)

    def test_t12_missing_file(self):
        revision = self.revision(file_data=False)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            revision.action_submit()

    def test_t13_unsupported_file(self):
        for name, data in [('file.exe', PDF), ('file.pdf', base64.b64encode(b'not pdf')), ('file.pdf', b'invalid-base64')]:
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.revision(file_name=name, file_data=data)

    def test_t14_size_limit(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.revision(file_data=base64.b64encode(b'%PDF-' + b'X' * (25 * 1024 * 1024)))

    def test_t15_checksum(self):
        revision = self.revision(file_name='../drawing.pdf')
        self.assertEqual(revision.file_name, 'drawing.pdf')
        self.assertEqual(revision.file_checksum, hashlib.sha256(base64.b64decode(PDF)).hexdigest())
        self.assertEqual(revision.file_size, len(base64.b64decode(PDF)))

    def test_t16_submission(self):
        revision = self.revision()
        revision.action_submit()
        self.assertEqual(revision.state, 'submitted')
        self.assertEqual(revision.submitted_by_id, self.controller)
        self.assertTrue(revision.submitted_at)

    def test_t17_unauthorized_approval(self):
        revision = self.revision()
        revision.action_submit()
        for user in (self.controller, self.viewer, self.pm):
            with self.assertRaises(AccessError), self.cr.savepoint():
                revision.with_user(user).action_approve()

    def test_t18_approval(self):
        revision = self.approved()
        self.assertEqual(revision.state, 'approved')
        self.assertEqual(revision.approved_by_id, self.manager)

    def test_t19_rejection(self):
        revision = self.revision()
        revision.action_submit()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            revision.with_user(self.manager).action_reject()
        revision.with_user(self.manager).write({'rejection_reason': 'Incorrect dimensions'})
        revision.with_user(self.manager).action_reject()
        self.assertEqual(revision.state, 'rejected')
        with self.assertRaises(ValidationError), self.cr.savepoint():
            revision.with_user(self.manager).action_publish()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            revision.write({'revision_code': 'B'})

    def test_t20_invalid_transitions(self):
        revision = self.revision()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            revision.with_user(self.manager).action_approve()
        for vals in ({'state': 'published'}, {'approved_by_id': self.manager.id}, {'file_checksum': 'forged'}):
            with self.assertRaises(AccessError), self.cr.savepoint():
                revision.write(vals)

    def test_t21_approved_content(self):
        revision = self.approved()
        for vals in ({'file_data': PDF}, {'file_name': 'other.pdf'}, {'revision_code': 'B'}, {'revision_description': 'changed'}):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                revision.write(vals)

    def test_t22_direct_attachment_write(self):
        revision = self.approved()
        attachment = self.attachment(revision)
        self.assertEqual(len(attachment), 1)
        for vals in ({'datas': PDF}, {'raw': b'%PDF-new'}, {'name': 'new.pdf'}, {'public': True},
                     {'res_model': 'res.partner', 'res_id': self.manager.partner_id.id}, {'access_token': 'public-token'}, {'res_field': False}):
            with self.assertRaises(AccessError), self.cr.savepoint():
                attachment.with_user(self.manager).with_context(_gt_file_cap=True).write(vals)

    def test_t23_direct_attachment_unlink(self):
        revision = self.approved()
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.attachment(revision).with_user(self.manager).unlink()

    def test_t24_publication(self):
        revision = self.published()
        self.assertEqual(revision.drawing_id.current_revision_id, revision)
        self.assertEqual(revision.state, 'published')
        self.assertEqual(revision.published_by_id, self.manager)

    def test_t25_t26_supersession_history(self):
        first = self.published()
        stamp = first.published_at
        second = self.published(self.revision(first.drawing_id, revision_code='B'))
        self.assertEqual(first.state, 'superseded')
        self.assertTrue(first.superseded_at)
        self.assertEqual(first.published_at, stamp)
        self.assertEqual(second.drawing_id.current_revision_id, second)
        self.assertEqual(first.file_data.to_base64(), PDF)

    def test_t27_older_publication(self):
        first = self.approved()
        self.published(self.revision(first.drawing_id, revision_code='B'))
        with self.assertRaises(ValidationError), self.cr.savepoint():
            first.with_user(self.manager).action_publish()

    def test_t29_historical_deletion(self):
        revision = self.published()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            revision.unlink()

    def test_t30_reassignment(self):
        revision = self.published()
        for vals in ({'drawing_id': revision.drawing_id.id}, {'company_id': self.b.id}, {'revision_sequence': 99}):
            with self.assertRaises(AccessError), self.cr.savepoint():
                revision.write(vals)

    def test_t37_repeated_publication(self):
        revision = self.published()
        stamp = revision.published_at
        revision.with_user(self.manager).action_publish()
        self.assertEqual(revision.published_at, stamp)
        self.assertEqual(revision.drawing_id.current_revision_id, revision)

    def test_t38_atomic_failure(self):
        first = self.published()
        second = self.approved(self.revision(first.drawing_id, revision_code='B'))
        drawing_class = type(self.env['gt.drawing.register'])
        original = drawing_class._check_company
        def fail_pointer(records, *args, **kwargs):
            if records.current_revision_id == second:
                raise ValidationError('Injected failure after pointer update')
            return original(records, *args, **kwargs)
        with patch.object(drawing_class, '_check_company', fail_pointer):
            with self.assertRaises(ValidationError):
                second.with_user(self.manager).action_publish()
        self.assertEqual(first.state, 'published')
        self.assertEqual(second.state, 'approved')
        self.assertEqual(first.drawing_id.current_revision_id, first)

    def test_context_defaults_cannot_forge_lifecycle(self):
        drawing = self.drawing()
        revision = self.model_as('gt.drawing.revision').with_context(default_state='published', default_published_by_id=self.manager.id).create({
            'drawing_id': drawing.id, 'revision_code': 'X'})
        self.assertEqual(revision.state, 'draft')
        self.assertFalse(revision.published_by_id)

    def test_supported_file_signatures_and_private_defaults(self):
        drawing = self.drawing()
        samples = [('pdf', b'%PDF-1.4\n%%EOF'), ('dwg', b'AC1032\x00drawing'),
                   ('dxf', b'0\nSECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n'),
                   ('png', b'\x89PNG\r\n\x1a\nimage'), ('jpg', b'\xff\xd8\xffimage'), ('jpeg', b'\xff\xd8\xffimage')]
        for extension, raw in samples:
            revision = self.model_as('gt.drawing.revision').with_context(default_public=True, default_access_token='forged').create({
                'drawing_id': drawing.id, 'revision_code': extension, 'file_data': base64.b64encode(raw), 'file_name': 'file.' + extension})
            attachment = self.attachment(revision)
            self.assertFalse(attachment.public)
            self.assertFalse(attachment.access_token)
            self.assertEqual(attachment.type, 'binary')

    def test_draft_replace_and_delete(self):
        revision = self.revision()
        data = base64.b64encode(b'%PDF-1.7\nreplacement\n%%EOF')
        revision.write({'file_data': data, 'file_name': 'replacement.pdf'})
        self.assertEqual(revision.file_checksum, hashlib.sha256(base64.b64decode(data)).hexdigest())
        revision.unlink()
        self.assertFalse(revision.exists())

    def test_native_binary_and_browser_upload(self):
        from odoo.tools.binary import BinaryBytes
        drawing = self.drawing()
        revision = self.model_as('gt.drawing.revision').create({'drawing_id': drawing.id, 'revision_code': 'UI',
            'file_data': {'filename': '../browser.pdf', 'content': PDF}})
        self.assertEqual(revision.file_name, 'browser.pdf')
        revision.write({'file_data': BinaryBytes(base64.b64decode(PDF), filename='native.pdf')})
        self.assertEqual(revision.file_name, 'native.pdf')
        revision.write({'file_data': {'filename': 'renamed.pdf'}})
        self.assertEqual(revision.file_name, 'renamed.pdf')
        revision._check_integrity()

    def test_checksum_rechecked_at_approval_and_publication(self):
        revision = self.revision()
        revision.action_submit()
        original = revision.file_checksum
        self.cr.execute('UPDATE gt_drawing_revision SET file_checksum = %s WHERE id = %s', ['corrupted', revision.id])
        revision.invalidate_recordset(['file_checksum'])
        with self.assertRaises(ValidationError), self.cr.savepoint():
            revision.with_user(self.manager).action_approve()
        self.cr.execute('UPDATE gt_drawing_revision SET file_checksum = %s WHERE id = %s', [original, revision.id])
        revision.invalidate_recordset(['file_checksum'])
        revision.with_user(self.manager).action_approve()
        self.cr.execute('UPDATE gt_drawing_revision SET file_checksum = %s WHERE id = %s', ['corrupted', revision.id])
        revision.invalidate_recordset(['file_checksum'])
        with self.assertRaises(ValidationError), self.cr.savepoint():
            revision.with_user(self.manager).action_publish()

    def test_transition_audit_is_internal_and_cannot_be_suppressed(self):
        revision = self.revision().with_context(tracking_disable=True, mail_notrack=True)
        revision.action_submit()
        revision.with_user(self.manager).action_approve()
        revision.with_user(self.manager).action_publish()
        messages = self.env['mail.message'].search([('model', '=', revision._name), ('res_id', '=', revision.id)])
        for body in ('Revision submitted.', 'Revision approved.', 'Revision published.'):
            logs = messages.filtered(lambda m: body in str(m.body))
            self.assertTrue(logs)
            self.assertFalse(logs.mapped('attachment_ids'))
            self.assertFalse(logs.mapped('notification_ids'))

    def test_image_storage_preserves_original_bytes(self):
        import io
        from PIL import Image
        from odoo.tools.binary import BinaryBytes
        stream = io.BytesIO()
        Image.new('RGB', (2001, 2001), color='white').save(stream, format='PNG')
        raw = stream.getvalue()
        revision = self.revision(file_data=BinaryBytes(raw), file_name='large.png')
        self.assertEqual(revision.file_data.content, raw)
        revision.action_submit()
        revision.with_user(self.manager).action_approve()
        revision.with_user(self.manager).action_publish()
        self.assertEqual(revision.file_data.content, raw)
