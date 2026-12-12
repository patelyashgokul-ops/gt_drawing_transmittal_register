from odoo import Command, fields
from .common import DrawingCase


class TransmittalCase(DrawingCase):
    def setUp(self):
        super().setUp()
        self.r1 = self.published()
        self.d1 = self.r1.drawing_id
        self.r2 = self.published(self.revision(self.drawing(drawing_number='B-002', name='Roof')))
        self.d2 = self.r2.drawing_id
        self.contact = self.env['res.partner'].create({'name': 'Exact Individual', 'email': 'individual@example.test'})
        self.dist = self.distribution()

    def distribution(self, **extra):
        return self.model_as('gt.drawing.distribution').create(dict({
            'company_id': self.a.id, 'project_id': self.p1.id, 'partner_id': self.contact.id}, **extra))

    def transmittal(self, drawings=None, prepare=True, **extra):
        drawings = drawings if drawings is not None else self.d1 | self.d2
        record = self.model_as('gt.drawing.transmittal').create(dict({
            'company_id': self.a.id, 'project_id': self.p1.id, 'subject': 'Formal drawing issue',
            'line_ids': [Command.create({'drawing_id': d.id, 'revision_id': d.current_revision_id.id}) for d in drawings]}, **extra))
        if prepare:
            record.action_prepare_recipients()
        return record

    def issue(self, record=None):
        record = record if record is not None else self.transmittal()
        record.action_review_revisions()
        record.action_issue()
        return record

    def next_published(self):
        return self.published(self.revision(self.d1, revision_code='B'))

    def cancel(self, record, user=None, reason='Superseded instruction'):
        wizard = self.model_as('gt.drawing.cancel.transmittal.wizard', user or self.manager).create({
            'transmittal_id': record.id, 'reason': reason})
        wizard.action_confirm()
        return record
