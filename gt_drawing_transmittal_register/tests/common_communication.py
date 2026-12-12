from unittest.mock import MagicMock, patch

from odoo import Command, fields
from odoo.tests.common import HttpCase
from .common import PDF
from .common_transmittal import TransmittalCase

ROOT = '/my/drawing-transmittals'
WIZ = 'gt.drawing.acknowledge.wizard'
EVENT = 'gt.drawing.delivery.event'
ACK = 'gt.drawing.acknowledgement'


class CommunicationCase(TransmittalCase):
    def setUp(self):
        super().setUp()
        self.a.email = 'office@example.test'
        self.client = self.account(self.contact)
        self.today = fields.Date.today()

    def account(self, partner):
        return self.env['res.users'].with_context(no_reset_password=True).create({
            'name': partner.name, 'login': partner.email, 'partner_id': partner.id, 'email': partner.email,
            'company_id': self.a.id, 'company_ids': [Command.set(self.a.ids)],
            'group_ids': [Command.set([self.env.ref('base.group_portal').id])]})

    def issued(self, **values):
        return self.issue(self.transmittal(**dict({'acknowledgement_required': True,
            'acknowledgement_due_date': self.today}, **values)))

    def portal_ack(self, rows, user=None):
        rows = rows.with_user(user or self.client).sudo()
        return rows._acknowledge(rows.transmittal_recipient_id)

    def wizard(self, h, mode='ack', user=None, **values):
        return self.model_as(WIZ, user or self.manager).create(dict({
            'mode': mode, 'transmittal_id': h.id, 'transmittal_recipient_id': h.recipient_ids[0].id,
            'assignment_ids': [Command.set(h.assignment_ids.ids)], 'acknowledgement_date': self.today,
            'delivery_method': 'handover', 'delivery_date': self.today,
            'evidence_file': PDF, 'evidence_file_name': 'receipt.pdf'}, **values))

    def transport(self, mail, failure=None):
        server = type(self.env['ir.mail_server'])
        with patch.object(server, '_connect__', return_value=MagicMock(),
                          side_effect=OSError('connection refused') if failure == 'connect' else None), \
             patch.object(server, 'send_email', return_value='<accepted@example.test>',
                          side_effect=TimeoutError('unknown outcome') if failure == 'timeout' else None) as send:
            # Exercise the native send loop with both network boundaries mocked.
            with patch.object(server, '_disable_send', return_value=False):
                mail.send()
            self.assertEqual(send.call_count, int(failure != 'connect'), mail.failure_reason)


class PortalCase(CommunicationCase, HttpCase):
    def url_open(self, url, *args, **kwargs):
        kwargs.setdefault('timeout', 60)
        return super().url_open(url, *args, **kwargs)

    def login_as(self, account=None):
        self.authenticate((account or self.client).login, 'test')

    def detail(self, h):
        return f'{ROOT}/{h.id}'

    def download(self, row):
        return f'{self.detail(row.transmittal_id)}/{row.id}/download'

    def csrf(self, h):
        from lxml import html
        response = self.url_open(self.detail(h))
        self.assertEqual(response.status_code, 200)
        return html.fromstring(response.content).xpath('//input[@name="csrf_token"]/@value')[0]

    def post(self, h, rows, single=False, **extra):
        url = self.detail(h) + (f'/{rows.id}' if single else '') + '/acknowledge'
        data = dict({'assignment': [str(i) for i in rows.ids], 'csrf_token': self.csrf(h), 'confirm': 'yes'}, **extra)
        return self.url_open(url, data=data, allow_redirects=False)
