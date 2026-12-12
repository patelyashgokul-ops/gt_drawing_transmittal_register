from odoo import Command
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common_communication import PortalCase, ROOT


@tagged('post_install', '-at_install', 'drawing_phase3')
class TestPortalSecurity(PortalCase):
    def test_same_issue_scope_counters_and_evidence(self):
        self.distribution(partner_id=self.portal.partner_id.id)
        h = self.issued()
        mine = h.assignment_ids.filtered(lambda row: row.partner_id == self.contact)
        theirs = h.assignment_ids - mine
        self.login_as()

        def counter():
            response = self.url_open('/my/counters', json={'jsonrpc': '2.0', 'method': 'call', 'id': 1,
                'params': {'counters': {'drawing_issue_count': 'service_category'}}})
            return response.json()['result']['drawing_issue_count']

        self.assertEqual(counter(), 1)
        self.assertEqual(self.url_open(self.download(theirs[0])).status_code, 404)
        self.assertEqual(self.post(h, mine | theirs).status_code, 404)
        self.assertFalse(h.acknowledgement_ids)
        self.assertEqual(self.post(h, mine[0], single=True, assignment=str(theirs[0].id)).status_code, 404)
        self.wizard(h, transmittal_recipient_id=mine.transmittal_recipient_id.id,
                    assignment_ids=[Command.set(mine[0].ids)]).action_confirm()
        ack = mine[0].acknowledgement_ids
        file = self.env['ir.attachment'].search([('res_model', '=', ack._name), ('res_id', '=', ack.id),
                                                ('res_field', '=', 'evidence_file')])
        self.assertTrue(file)
        for url in (f'/web/content/{file.id}', f'/web/content/{ack._name}/{ack.id}/evidence_file'):
            self.assertIn(self.url_open(url).status_code, (403, 404))
        self.assertIn('Manually recorded acknowledgement', self.url_open(self.detail(h)).text)
        self.login_as(self.portal)
        self.assertNotIn('Manually recorded acknowledgement', self.url_open(self.detail(h)).text)
        self.login_as(self.make_user('unassigned', 'base.group_portal'))
        self.assertEqual(counter(), 0)

    def test_t329_t332_t339_t344_t345_t390_t392_identity(self):
        org = self.env['res.partner'].create({'name': 'One organization', 'is_company': True})
        self.contact.parent_id = org
        self.portal.partner_id.parent_id = org
        h = self.issued(internal_notes='Internal secret')
        row = h.assignment_ids[0]
        draft = self.transmittal()
        newer = self.revision(self.d1, revision_code='UNISSUED')
        url = self.download(row)
        self.authenticate(None, None)
        self.assertNotEqual(self.url_open(url, allow_redirects=False).status_code, 200)
        self.login_as(self.portal)
        self.assertEqual(self.contact.commercial_partner_id, self.portal.partner_id.commercial_partner_id)
        self.assertNotIn(h.name, self.url_open(ROOT).text)
        for path in (self.detail(h), url):
            self.assertEqual(self.url_open(path).status_code, 404)
        self.login_as()
        self.assertEqual(self.url_open(self.detail(draft)).status_code, 404)
        self.assertNotIn('UNISSUED', self.url_open(self.detail(h)).text)
        for rev in (newer, self.r1):
            attachment = self.attachment(rev)
            self.assertFalse(attachment.public or attachment.access_token)
            for path in (f'/web/content/{attachment.id}', f'/web/content/{rev._name}/{rev.id}/file_data'):
                self.assertIn(self.url_open(path).status_code, (403, 404))
        for path in (url + '?partner_id=1', url + '?revision_id=%s' % newer.id,
                     url.replace(self.detail(h), self.detail(draft))):
            self.assertEqual(self.url_open(path).status_code, 404)
        self.client.write({'company_ids': [Command.set(self.b.ids)], 'company_id': self.b.id})
        self.login_as()
        self.assertNotIn(h.name, self.url_open(ROOT).text)
        self.assertEqual(self.url_open(self.detail(h)).status_code, 404)
        self.assertEqual(self.url_open(url).status_code, 404)

    @mute_logger('odoo.http.dispatcher', 'odoo.http.router')
    def test_t361_t362_t381_t385_atomic_and_csrf(self):
        h = self.issued()
        another = self.issued()
        self.login_as()
        url = self.detail(h) + '/acknowledge'
        self.assertIn(self.url_open(url).status_code, (404, 405))
        self.assertIn(self.url_open(url, data={'confirm': 'yes', 'assignment': h.assignment_ids[0].id}).status_code, (400, 403))
        for values in [{'partner_id': self.contact.id}, {'acknowledged_at': '2000-01-01'},
                       {'recipient_statement': 'forged'}, {'confirm': 'no'}, {'assignment': 'invalid'},
                       {'assignment': [h.assignment_ids[0].id, another.assignment_ids[0].id]}]:
            self.assertEqual(self.post(h, h.assignment_ids, **values).status_code, 404)
            self.assertFalse(h.acknowledgement_ids or another.acknowledgement_ids)

    def test_t346_t348_t363_t365_history(self):
        h = self.issued()
        row = h.assignment_ids.filtered(lambda a: a.revision_id == self.r1)
        self.login_as()
        self.dist.active = False
        with self.cr.savepoint() as sp:
            self.cr.execute('DELETE FROM ir_attachment WHERE id=%s', [self.attachment(self.r1).id])
            self.assertEqual(self.url_open(self.download(row)).status_code, 404)
            sp.rollback()
        current = self.next_published()
        self.assertEqual(self.url_open(self.download(row)).status_code, 404)
        self.assertIn('superseded', self.url_open(self.detail(h)).text)
        self.assertEqual(self.post(h, row).status_code, 303)
        self.assertTrue(row.acknowledgement_ids.superseded_at_acknowledgement)
        self.assertFalse(current.acknowledgement_ids)
        self.cancel(h)
        other = h.assignment_ids - row
        self.assertEqual(self.url_open(self.download(other)).status_code, 404)
        self.assertEqual(self.post(h, other).status_code, 404)
        self.assertIn('Cancelled', self.url_open(self.detail(h)).text)
        self.assertIn(h.name, self.url_open(ROOT + '?filterby=cancelled').text)

    def test_t340_t409_pagination(self):
        issues = [self.issued() for _ in range(21)]
        self.login_as()
        first = self.url_open(ROOT).text
        second = self.url_open(ROOT + '/page/2').text
        self.assertEqual(sum(h.name in first for h in issues), 20)
        self.assertIn(issues[0].name, second)
        self.assertEqual(sum(h.name in second for h in issues), 1)
        self.assertIn('My Drawing Transmittals', self.url_open('/my').text)
        self.login_as(self.portal)
        self.assertNotIn(issues[0].name, self.url_open(ROOT + '/page/2').text)
