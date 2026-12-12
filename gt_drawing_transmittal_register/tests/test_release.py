from datetime import timedelta
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common_communication import PortalCase
from .common_matrix import MatrixCase


@tagged('post_install', '-at_install', 'drawing_release')
class TestRelease(MatrixCase, PortalCase):
    def test_p6_eight_positions(self):
        project = self.p2
        project.name = 'Commercial Building Construction'
        self.pb.name = 'Industrial Plant Construction'
        drawings = self.model_as('gt.drawing.register')
        for number, title in [('STR-001', 'Structural Foundation'), ('ARC-001', 'Ground Floor Layout'),
                              ('ELE-001', 'Electrical Layout')]:
            drawing = self.drawing(project_id=project.id, drawing_number=number, name=title,
                                   responsible_user_id=self.controller.id)
            self.published(self.revision(drawing, revision_code='R01'))
            drawings |= drawing
        structural = drawings[0]
        original = structural.current_revision_id
        people = []
        scopes = [drawings[:2], drawings, drawings[:2], drawings[2:]]
        for i, name in enumerate(['Architect', 'Site Engineer', 'Civil Contractor', 'Electrical Contractor']):
            partner = self.env['res.partner'].create(dict(name=name, email=f'office{i}@example.test'))
            people.append(self.account(partner))
            self.distribution(project_id=project.id, partner_id=partner.id, distribution_scope='drawings',
                              drawing_ids=[Command.set(scopes[i].ids)])

        def check(**expected):
            data = self.model_as('gt.drawing.dashboard').dashboard({'project': project.id})
            actual = {**data['counts'], 'coverage': data['coverage'], 'completion': data['completion']}
            self.assertEqual({k: actual[k] for k in expected}, expected)

        check(published=3, positions=8, missing=8)
        issue = self.issued(drawings=drawings, project_id=project.id)
        self.assertEqual((issue.drawing_count, issue.recipient_count, issue.assignment_count), (3, 4, 8))
        check(covered=8, coverage='100.00%')
        issue.action_send_transmittal()
        self.assertEqual(len(issue.delivery_ids.sudo().mail_id), 4)
        for i, person in enumerate(people):
            rec = issue.recipient_ids.filtered(lambda r: r.partner_id == person.partner_id)
            self.assertEqual(set(rec.assignment_ids.drawing_id.ids), set(scopes[i].ids))
            mail = rec.delivery_ids.sudo().mail_id
            for drawing in drawings:
                self.assertEqual(drawing.drawing_number in mail.body_html, drawing in scopes[i])
            self.transport(mail, 'connect' if i == 3 else None)
        check(failed=1, done=0)
        for i, person in enumerate(people[:2]):
            self.login_as(person)
            rows = issue.assignment_ids.filtered(lambda a: a.partner_id == person.partner_id)
            if i:
                rows = rows.filtered(lambda a: a.drawing_id == structural)
            self.assertEqual(self.post(issue, rows).status_code, 303)
        check(done=3, pending=5, completion='37.50%')
        receipts = issue.assignment_ids.acknowledgement_ids
        second = self.published(self.revision(structural, revision_code='R02'))
        self.assertEqual(original.state, 'superseded')
        check(outdated=3, covered=5, coverage='62.50%')
        preview = self.preview(structural)
        preview.write(dict(acknowledgement_required=True, acknowledgement_due_date=self.today))
        replacement = self.generate(preview)
        self.assertEqual((replacement.drawing_count, replacement.recipient_count, replacement.assignment_count),
                         (1, 3, 3))
        check(outdated=3, covered=5)
        self.issue(replacement)
        check(outdated=0, covered=8, coverage='100.00%', pending=8)
        self.assertEqual(receipts, issue.assignment_ids.acknowledgement_ids)
        self.login_as(people[0])
        mine = replacement.assignment_ids.filtered(lambda a: a.partner_id == people[0].partner_id)
        self.assertEqual(self.post(replacement, mine, single=True).status_code, 303)
        future = self.today + timedelta(days=9)
        prefix = 'odoo.addons.gt_drawing_transmittal_register.models.'
        with patch(prefix + 'recipient_status.today', return_value=future), \
             patch(prefix + 'drawing_dashboard.today', return_value=future):
            status = self.env['gt.drawing.recipient.status']
            domain = [('project_id', '=', project.id), ('state', '=', 'open'), ('followup_type', '=', 'overdue')]
            status._refresh(drawings)
            check(overdue=7, pending=7, done=4)
            follow = self.model_as('gt.drawing.followup')
            activities = follow.search(domain).activity_id
            self.assertEqual(len(activities), 7)
            status._refresh(drawings)
            self.assertEqual(follow.search(domain).activity_id, activities)
        other = self.env['res.partner'].create(dict(name='Site Inspector'))
        self.distribution(project_id=project.id, partner_id=other.id, distribution_scope='drawings',
                          drawing_ids=[Command.set(structural.ids)])
        draft = self.generate(self.preview(structural))
        draft.action_review_revisions()
        self.published(self.revision(structural, revision_code='R03'))
        with self.assertRaises(ValidationError):
            draft.action_issue()
        self.assertEqual(draft.line_ids.revision_id, second)
        self.cancel(issue)
        check(covered=0, pending=2)
        self.assertEqual(receipts, issue.assignment_ids.acknowledgement_ids)
        self.assertEqual(issue.assignment_count, 8)
        with self.assertRaises(ValidationError):
            issue.action_send_transmittal()
        arc = issue.assignment_ids.filtered(lambda a: a.partner_id == people[0].partner_id
                                            and a.drawing_id == drawings[1])
        self.assertEqual(self.url_open(self.download(arc)).status_code, 404)
