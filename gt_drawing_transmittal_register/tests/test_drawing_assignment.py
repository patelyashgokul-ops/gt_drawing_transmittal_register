from psycopg2 import IntegrityError
from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from .common_transmittal import TransmittalCase


@tagged('post_install', '-at_install')
class TestDrawingAssignment(TransmittalCase):
    def mixed(self):
        partner = self.env['res.partner'].create({'name': 'Roof contractor'})
        self.dist.write({'distribution_scope': 'drawings', 'drawing_ids': [Command.set(self.d1.ids)]})
        self.distribution(partner_id=partner.id, distribution_scope='drawings', drawing_ids=[Command.set(self.d2.ids)])
        return self.transmittal()

    def test_t231_eligible(self):
        self.assertEqual(self.transmittal().assignment_count, 2)

    def test_t232_mixed_scope(self):
        record = self.mixed()
        self.assertEqual(record.recipient_count, 2)
        self.assertEqual(record.assignment_count, 2)
        self.assertTrue(all(a.transmittal_recipient_id.distribution_id._allows(a.drawing_id) for a in record.assignment_ids))
        # Required example: one recipient gets both, others get one each.
        partner = self.env['res.partner'].create({'name': 'Both drawings'})
        self.distribution(partner_id=partner.id)
        record.action_prepare_recipients()
        self.assertEqual(record.assignment_count, 4)
        self.issue(record)

    def test_t233_duplicate(self):
        assignment = self.transmittal().assignment_ids[0]
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.model_as(assignment._name).create({'transmittal_id': assignment.transmittal_id.id,
                'transmittal_line_id': assignment.transmittal_line_id.id,
                'transmittal_recipient_id': assignment.transmittal_recipient_id.id})

    def test_t234_unauthorized_scope(self):
        record = self.mixed()
        recipient = record.recipient_ids.filtered(lambda r: r.partner_id == self.contact)
        line = record.line_ids.filtered(lambda line: line.drawing_id == self.d2)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.model_as('gt.drawing.transmittal.assignment').create({'transmittal_id': record.id,
                'transmittal_line_id': line.id, 'transmittal_recipient_id': recipient.id})

    def test_t235_cross_transmittal(self):
        first, second = self.transmittal(), self.transmittal()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.model_as('gt.drawing.transmittal.assignment').create({'transmittal_id': first.id,
                'transmittal_line_id': second.line_ids[0].id, 'transmittal_recipient_id': first.recipient_ids.id})

    def test_t236_orphan(self):
        record = self.transmittal()
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.model_as('gt.drawing.transmittal.assignment').create({'transmittal_id': record.id,
                'transmittal_line_id': record.line_ids[0].id})

    def test_t237_unassigned_recipient(self):
        record = self.mixed()
        record.assignment_ids[0].unlink()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.issue(record)

    def test_t238_unassigned_drawing(self):
        record = self.transmittal()
        record.assignment_ids[0].unlink()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.issue(record)

    def test_t239_identity(self):
        record = self.issue()
        self.assertEqual(record.assignment_ids.partner_id, self.contact)
        self.assertEqual(record.assignment_ids.revision_id, self.r1 | self.r2)
        self.assertTrue(all(record.assignment_ids.mapped('issued_at')))

    def test_t241_to_t243_immutable_children(self):
        record = self.issue()
        for child, vals in ((record.line_ids[0], {'remarks': 'changed'}),
                            (record.recipient_ids, {'notes': 'changed'}),
                            (record.assignment_ids[0], {'transmittal_line_id': record.line_ids[-1].id})):
            with self.assertRaises((ValidationError, AccessError)), self.cr.savepoint():
                child.write(vals)

    def test_t245_child_deletion(self):
        record = self.issue()
        for field in ('line_ids', 'recipient_ids', 'assignment_ids'):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                record[field].unlink()

    def test_create_children_under_issued_parent_denied(self):
        record = self.issue()
        for model, vals in (
            ('gt.drawing.transmittal.line', {'drawing_id': self.d1.id, 'revision_id': self.r1.id}),
            ('gt.drawing.transmittal.recipient', {'distribution_id': self.dist.id}),
            ('gt.drawing.transmittal.assignment', {'transmittal_line_id': record.line_ids[0].id, 'transmittal_recipient_id': record.recipient_ids.id})):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.model_as(model).create(dict(vals, transmittal_id=record.id))

    def test_review_invalidated_by_assignment_edit(self):
        record = self.transmittal()
        record.action_review_revisions()
        record.assignment_ids[0].unlink()
        self.assertTrue(record.review_required)
