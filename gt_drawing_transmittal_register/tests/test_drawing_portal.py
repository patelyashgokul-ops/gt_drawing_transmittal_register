import base64
from odoo.tests import tagged
from .common import PDF
from .common_communication import PortalCase, ROOT


@tagged('post_install', '-at_install', 'drawing_phase3')
class TestDrawingPortal(PortalCase):
    def test_t328_t331_t341_t343_t349_t350_t408_http(self):
        h = self.issued(remarks='External <em>note</em>', internal_notes='Internal detail')
        row = h.assignment_ids[0]
        self.login_as()
        index = self.url_open(ROOT)
        self.assertEqual(index.status_code, 200)
        self.assertIn(h.name, index.text)
        self.assertIn('0/2', index.text)
        detail = self.url_open(self.detail(h))
        self.assertEqual(detail.status_code, 200)
        self.assertIn('External &lt;em&gt;', detail.text)
        self.assertNotIn('Internal detail', detail.text)
        for _ in range(2):
            response = self.url_open(self.download(row))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, base64.b64decode(PDF))
            self.assertIn('attachment', response.headers['Content-Disposition'])
            self.assertIn('drawing.pdf', response.headers['Content-Disposition'])
            self.assertIn('no-store', response.headers['Cache-Control'])
            self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(h.delivery_ids.download_assignment_id, row)
        self.assertEqual(h.delivery_ids.requested_by_id, self.client)
        self.assertFalse(h.acknowledgement_ids)
        self.assertEqual(self.post(h, row, single=True).status_code, 303)
        self.assertIn('1/2', self.url_open(self.detail(h)).text)
        self.assertEqual(self.post(h, h.assignment_ids).status_code, 303)
        self.assertIn('2/2', self.url_open(ROOT + '?filterby=full').text)
        self.assertNotIn(h.name, self.url_open(ROOT + '?filterby=pending').text)
