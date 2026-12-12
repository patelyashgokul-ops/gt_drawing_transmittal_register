from datetime import timedelta
from unittest.mock import patch
from psycopg2 import IntegrityError
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from .common_transmittal import TransmittalCase


@tagged('post_install', '-at_install')
class TestDrawingTransmittal(TransmittalCase):
    def test_t213_draft(self):
        record = self.transmittal(prepare=False)
        self.assertEqual(record.state, 'draft')
        self.assertEqual(record.name, 'Draft')
        self.assertFalse(record.issued_at)

    def test_t214_multiple_drawings(self):
        self.assertEqual(self.transmittal().drawing_count, 2)

    def test_t215_multiple_recipients(self):
        partner = self.env['res.partner'].create({'name': 'Second Individual'})
        self.distribution(partner_id=partner.id)
        self.assertEqual(self.transmittal().recipient_count, 2)

    def test_t216_numbering(self):
        first, second = self.issue(), self.issue()
        self.assertNotEqual(first.name, second.name)
        self.assertRegex(first.name, r'^TRN/\d{4}/\d{5,}$')
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.cr.execute('UPDATE gt_drawing_transmittal SET name = %s WHERE id = %s', [first.name, second.id])

    def test_sequence_setup_preserves_counters(self):
        self.issue()
        sequence = self.env['ir.sequence'].search([('code', '=', 'gt.drawing.transmittal'), ('company_id', '=', self.a.id)])
        before = sequence.number_next_actual
        self.a._ensure_transmittal_sequences()
        self.assertEqual(sequence.number_next_actual, before)
        self.assertEqual(self.env['ir.sequence'].search_count([('code', '=', 'gt.drawing.transmittal'), ('company_id', '=', self.a.id)]), 1)

    def test_manual_recipient_without_email(self):
        self.contact.email = False
        record = self.issue()
        self.assertFalse(record.recipient_ids.email_ready)
        self.assertFalse(record.recipient_ids.email_snapshot)

    def test_archived_sequence_not_replaced_on_upgrade_setup(self):
        sequence = self.env['ir.sequence'].search([('code', '=', 'gt.drawing.transmittal'), ('company_id', '=', self.a.id)])
        sequence.active = False
        self.a._ensure_transmittal_sequences()
        self.assertEqual(self.env['ir.sequence'].with_context(active_test=False).search_count([
            ('code', '=', 'gt.drawing.transmittal'), ('company_id', '=', self.a.id)]), 1)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.issue()

    def test_audit_archived_sequence_context_cannot_enable_numbering(self):
        sequence = self.env['ir.sequence'].search([
            ('code', '=', 'gt.drawing.transmittal'), ('company_id', '=', self.a.id)])
        sequence.active = False
        record = self.transmittal()
        record.action_review_revisions()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            record.with_context(active_test=False).action_issue()
        self.assertEqual(record.state, 'draft')
        self.assertFalse(record.issued_at)

    def test_audit_prepare_revalidates_cached_recipient_preview(self):
        wizard = self.model_as('gt.drawing.prepare.transmittal.wizard').create({
            'project_id': self.p1.id, 'company_id': self.a.id, 'subject': 'Eligibility changed after preview',
            'drawing_ids': [Command.set(self.d1.ids)], 'recipient_selection_mode': 'selected',
            'recipient_ids': [Command.set(self.dist.ids)]})
        self.assertIn(self.dist, wizard.eligible_recipient_ids)
        self.dist.write({'active': False})
        before = self.model_as('gt.drawing.transmittal').search_count([])
        with self.assertRaises(ValidationError), self.cr.savepoint():
            wizard.action_prepare()
        self.assertEqual(self.model_as('gt.drawing.transmittal').search_count([]), before)

    def test_audit_referenced_master_deletion_preserves_issue(self):
        record = self.issue()
        original = record.read(['name', 'issued_at', 'line_ids', 'recipient_ids', 'assignment_ids'])[0]
        for master in (self.dist, self.contact, self.p1):
            with self.assertRaises((IntegrityError, UserError)), self.cr.savepoint():
                master.unlink()
            self.assertEqual(master.exists(), master)
        self.assertEqual(record.read(list(original))[0], original)

    def test_prepare_selected_recipient_subset(self):
        partner = self.env['res.partner'].create({'name': 'Separate scope recipient'})
        self.distribution(partner_id=partner.id, distribution_scope='drawings', drawing_ids=[Command.set(self.d2.ids)])
        self.dist.write({'distribution_scope': 'drawings', 'drawing_ids': [Command.set(self.d1.ids)]})
        wizard = self.model_as('gt.drawing.prepare.transmittal.wizard').create({
            'project_id': self.p1.id, 'company_id': self.a.id, 'subject': 'Selected recipients',
            'drawing_ids': [Command.set((self.d1 | self.d2).ids)], 'recipient_selection_mode': 'selected',
            'recipient_ids': [Command.set(self.dist.ids)]})
        action = wizard.action_prepare()
        draft = self.model_as('gt.drawing.transmittal').browse(action['res_id'])
        self.assertEqual(draft.recipient_count, 1)
        self.assertEqual(draft.assignment_ids.drawing_id, self.d1)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.issue(draft)

    def test_t217_duplicate_drawing(self):
        record = self.transmittal()
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.model_as('gt.drawing.transmittal.line').create({'transmittal_id': record.id, 'drawing_id': self.d1.id, 'revision_id': self.r1.id})

    def test_t218_duplicate_recipient(self):
        record = self.transmittal()
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.model_as('gt.drawing.transmittal.recipient').create({'transmittal_id': record.id, 'distribution_id': self.dist.id})

    def test_t219_invalid_revision_relation(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.transmittal(prepare=False, line_ids=[Command.create({'drawing_id': self.d1.id, 'revision_id': self.r2.id})])

    def test_t220_unpublished(self):
        for state in ('draft', 'submitted', 'approved', 'rejected'):
            revision = self.revision(self.d1, revision_code=state)
            if state != 'draft':
                revision.action_submit()
                if state == 'approved':
                    revision.with_user(self.manager).action_approve()
                if state == 'rejected':
                    revision.with_user(self.manager).write({'rejection_reason': 'Unusable'})
                    revision.with_user(self.manager).action_reject()
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.transmittal(prepare=False, line_ids=[Command.create({'drawing_id': self.d1.id, 'revision_id': revision.id})])

    def test_t221_superseded(self):
        self.next_published()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.transmittal(prepare=False, line_ids=[Command.create({'drawing_id': self.d1.id, 'revision_id': self.r1.id})])

    def test_t222_missing_lines(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.issue(self.transmittal(drawings=self.d1.browse()))

    def test_t223_missing_recipients(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.issue(self.transmittal(prepare=False))

    def test_t224_missing_assignments(self):
        record = self.transmittal()
        record.assignment_ids.unlink()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.issue(record)

    def test_t225_current_selection(self):
        wizard = self.model_as('gt.drawing.prepare.transmittal.wizard').create({'company_id': self.a.id,
            'project_id': self.p1.id, 'drawing_ids': [Command.set((self.d1 | self.d2).ids)], 'subject': 'Wizard'})
        action = wizard.action_prepare()
        record = self.model_as('gt.drawing.transmittal').browse(action['res_id'])
        self.assertEqual(record.line_ids.revision_id, self.r1 | self.r2)
        self.assertEqual(record.state, 'draft')

    def test_t226_stale(self):
        record = self.transmittal()
        record.action_review_revisions()
        self.next_published()
        self.assertTrue(record.line_ids.filtered(lambda line: line.drawing_id == self.d1).stale)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            record.action_issue()
        self.assertEqual(record.state, 'draft')
        self.assertFalse(record.issued_at)

    def test_t227_refresh_review(self):
        record = self.transmittal()
        revision = self.next_published()
        record.action_refresh_revisions()
        self.assertIn(revision, record.line_ids.revision_id)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            record.action_issue()
        self.issue(record)

    def test_t228_issue(self):
        record = self.issue()
        self.assertEqual(record.state, 'issued')
        self.assertEqual(record.issued_by_id, self.controller)
        self.assertTrue(record.issued_at)

    def test_t229_snapshots(self):
        record = self.issue()
        line = record.line_ids.filtered(lambda line: line.drawing_id == self.d1)
        self.assertEqual(line.file_checksum_snapshot, self.r1.file_checksum)
        self.assertEqual(line.file_size_snapshot, self.r1.file_size)
        self.assertEqual(line.drawing_number_snapshot, self.d1.drawing_number)
        self.assertEqual(line.revision_sequence_snapshot, self.r1.revision_sequence)
        self.assertEqual(record.recipient_ids.recipient_name_snapshot, self.contact.name)

    def test_t230_new_publication_history(self):
        record = self.issue()
        self.next_published()
        self.assertIn(self.r1, record.line_ids.revision_id)
        self.assertEqual(self.r1.state, 'superseded')
        self.assertFalse(any(record.line_ids.mapped('stale')))

    def test_t240_header_immutable(self):
        record = self.issue()
        for vals in ({'subject': 'forged'}, {'name': 'forged'}, {'remarks': 'forged'}, {'acknowledgement_required': True}):
            with self.assertRaises((ValidationError, AccessError)), self.cr.savepoint():
                record.write(vals)

    def test_t244_delete_history(self):
        record = self.issue()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            record.unlink()
        self.cancel(record)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            record.unlink()

    def test_t246_relational_commands(self):
        record = self.issue()
        for field in ('line_ids', 'recipient_ids', 'assignment_ids'):
            for command in (Command.clear(), Command.delete(record[field][0].id), Command.update(record[field][0].id, {})):
                with self.assertRaises((ValidationError, AccessError)), self.cr.savepoint():
                    record.write({field: [command]})

    def test_t247_partner_snapshot(self):
        record = self.issue()
        old = record.recipient_ids.recipient_name_snapshot
        self.contact.write({'name': 'Changed identity', 'email': 'changed@example.test'})
        self.assertEqual(record.recipient_ids.recipient_name_snapshot, old)
        self.assertEqual(record.recipient_ids.email_snapshot, 'individual@example.test')

    def test_t248_drawing_title(self):
        record = self.issue()
        self.d1.write({'name': 'New title'})
        self.assertIn('Foundation', record.line_ids.mapped('drawing_title_snapshot'))

    def test_t249_revision_retention(self):
        self.issue()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.r1.unlink()

    def test_t250_project_ownership(self):
        self.issue()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.p1.write({'company_id': self.b.id})

    def test_t251_manager_cancel(self):
        record = self.cancel(self.issue())
        self.assertEqual(record.state, 'cancelled')
        self.assertEqual(record.cancelled_by_id, self.manager)

    def test_t252_reason_required(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.cancel(self.issue(), reason='   ')

    def test_t253_controller_cancel_denied(self):
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.cancel(self.issue(), user=self.controller)

    def test_t254_cancel_history(self):
        record = self.issue()
        before = record.read(['name', 'issued_at', 'issued_by_id', 'line_ids', 'recipient_ids', 'assignment_ids'])[0]
        self.cancel(record)
        self.assertEqual(before, record.read(list(before.keys()))[0])

    def test_t255_cancel_terminal(self):
        record = self.cancel(self.issue())
        with self.assertRaises(ValidationError), self.cr.savepoint():
            record.action_issue()

    def test_t256_no_return_to_draft(self):
        with self.assertRaises((ValidationError, AccessError)), self.cr.savepoint():
            self.issue().write({'state': 'draft'})

    def test_t257_to_t260_duplicate_current_eligible(self):
        record = self.issue()
        self.next_published()
        partner = self.env['res.partner'].create({'name': 'Later audience'})
        self.distribution(partner_id=partner.id)
        self.dist.write({'active': False})
        before = record.read(['name', 'issued_at', 'line_ids', 'recipient_ids', 'assignment_ids'])[0]
        action = record.action_duplicate_as_draft()
        draft = self.model_as(record._name).browse(action['res_id'])
        self.assertNotEqual(draft.id, record.id)
        self.assertEqual(draft.state, 'draft')
        self.assertEqual(draft.name, 'Draft')
        self.assertFalse(draft.issued_at)
        self.assertIn(self.d1.current_revision_id, draft.line_ids.revision_id)
        self.assertFalse(draft.recipient_ids)
        self.assertTrue(draft.review_required)
        self.assertEqual(before, record.read(list(before.keys()))[0])
        with self.assertRaises(AccessError):
            record.copy()

    def test_t261_acknowledgement_dates(self):
        record = self.transmittal(acknowledgement_required=True)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.issue(record)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            record.write({'acknowledgement_due_date': fields.Date.today() - timedelta(days=1)})
        record.write({'acknowledgement_due_date': fields.Date.today()})
        self.issue(record)

    def test_t262_issue_not_delivery(self):
        record = self.issue()
        self.assertNotIn('delivered', dict(record._fields['state'].selection))
        self.assertTrue(all(record.assignment_ids.mapped('issued_at')))
        self.assertFalse(self.env['mail.mail'].search([('model', '=', record._name), ('res_id', '=', record.id)]))

    def test_t276_failure_atomicity(self):
        record = self.transmittal()
        record.action_review_revisions()
        cls = type(record.recipient_ids)
        original = cls._freeze
        def fail_after_freeze(recipients, now):
            original(recipients, now)
            raise ValidationError('Injected failure after snapshots')
        with patch.object(cls, '_freeze', fail_after_freeze):
            with self.assertRaises(ValidationError):
                record.action_issue()
        self.assertEqual(record.state, 'draft')
        self.assertEqual(record.name, 'Draft')
        self.assertFalse(record.line_ids[0].file_checksum_snapshot)
        self.assertFalse(record.recipient_ids.issued_at)
        self.assertFalse(record.assignment_ids[0].issued_at)

    def test_t277_repeated_issue(self):
        record = self.issue()
        before = record.read(['name', 'issued_at', 'assignment_ids'])[0]
        record.action_issue()
        self.assertEqual(before, record.read(list(before.keys()))[0])

    def test_issuance_rechecks_distribution(self):
        record = self.transmittal()
        record.action_review_revisions()
        self.dist.active = False
        with self.assertRaises(ValidationError), self.cr.savepoint():
            record.action_issue()

    def test_missing_sequence(self):
        self.env['ir.sequence'].search([('code', '=', 'gt.drawing.transmittal'), ('company_id', '=', self.a.id)]).unlink()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.issue()

    def test_issuance_rechecks_file_integrity(self):
        record = self.transmittal()
        record.action_review_revisions()
        self.cr.execute('UPDATE gt_drawing_revision SET file_checksum = %s WHERE id = %s', ['corrupted', self.r1.id])
        self.r1.invalidate_recordset(['file_checksum'])
        with self.assertRaises(ValidationError), self.cr.savepoint():
            record.action_issue()
        self.assertEqual(record.state, 'draft')
        self.assertFalse(record.issued_at)
