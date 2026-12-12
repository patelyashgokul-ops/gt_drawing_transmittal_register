from hashlib import sha256

from odoo.addons.portal.controllers.portal import CustomerPortal, pager
from odoo.exceptions import UserError
from odoo.fields import Domain
from odoo.http import request, route
from odoo.http.stream import content_disposition

from ..models.communication import EVENT, PREFIX, RECIPIENT, progress_domain

ROOT = '/my/drawing-transmittals'
FILTERS = {'all': 'All Transmittals', 'pending': 'Acknowledgement Pending', 'full': 'Fully Acknowledged',
           'overdue': 'Overdue', 'cancelled': 'Cancelled History'}


class DrawingPortal(CustomerPortal):
    def _prepare_portal_counter_values(self, counter):
        if counter == 'drawing_issue_count':
            return RECIPIENT, request.env[RECIPIENT]._portal_domain(), 'sudo'
        return super()._prepare_portal_counter_values(counter)

    def _recipients(self, extra=Domain.TRUE, **options):
        model = request.env[RECIPIENT]
        return model.sudo().search(model._portal_domain() & extra, **options)

    def _recipient(self, tid):
        if not 0 < tid <= 2147483647:
            return None
        return self._recipients(Domain('transmittal_id', '=', tid), limit=1)

    @route([ROOT, ROOT + '/page/<int:page>'], type='http', auth='user', website=True, methods=['GET'])
    def drawing_list(self, page=1, filterby='all', **kw):
        if filterby not in FILTERS:
            return request.not_found()
        model = request.env[RECIPIENT]
        domain = model._portal_domain()
        if filterby == 'cancelled':
            domain &= Domain('transmittal_id.state', '=', 'cancelled')
        elif filterby != 'all':
            domain &= Domain('transmittal_id.state', '=', 'issued')
            domain &= progress_domain(filterby, request.env.user.sudo().company_ids)
        total = model.sudo().search_count(domain)
        pages = pager(url=ROOT, total=total, page=page, step=20, url_args={'filterby': filterby})
        records = model.sudo().search(domain, limit=20, offset=pages['offset'], order='issued_at desc, id desc')
        return request.render(PREFIX + 'drawing_list', dict(self._prepare_portal_layout_values(),
            page_name='drawing_list', recipients=records, filters=FILTERS, filterby=filterby, pager=pages))

    @route(ROOT + '/<int:tid>', type='http', auth='user', website=True, methods=['GET'])
    def drawing_detail(self, tid, **kw):
        rec = self._recipient(tid)
        if not rec:
            return request.not_found()
        try:
            rec.assignment_ids._check_issue(rec, history=True)
        except UserError:
            return request.not_found()
        return request.render(PREFIX + 'drawing_detail', dict(self._prepare_portal_layout_values(),
            page_name='drawing_detail', rec=rec, h=rec.transmittal_id))

    @route(ROOT + '/<int:tid>/<int:aid>/download', type='http', auth='user', methods=['GET'])
    def drawing_download(self, tid, aid, **kw):
        if kw:
            return request.not_found()
        rec = self._recipient(tid)
        row = rec and rec.assignment_ids.filtered(lambda a: a.id == aid)
        if not row or request.httprequest.method != 'GET':
            return request.not_found()
        try:
            with request.env.cr.savepoint():
                row._authorize(rec, portal=True)
                if row.historical_revision:
                    return request.not_found()
                rev = row.revision_id
                name, raw = rev._validate_file(rev.file_data, row.transmittal_line_id.file_name_snapshot)
                if sha256(raw).hexdigest() != rev.file_checksum or len(raw) != row.transmittal_line_id.file_size_snapshot:
                    return request.not_found()
                request.env[EVENT].sudo()._record(rec, row, 'download')
                return request.make_response(raw, headers=[
                    ('Content-Type', 'application/octet-stream'), ('Content-Disposition', content_disposition(name)),
                    ('Cache-Control', 'private, no-store'), ('X-Content-Type-Options', 'nosniff')])
        except (UserError, OSError, ValueError):
            return request.not_found()

    @route([ROOT + '/<int:tid>/acknowledge', ROOT + '/<int:tid>/<int:aid>/acknowledge'],
           type='http', auth='user', methods=['POST'], csrf=True)
    def drawing_ack(self, tid, aid=None, **kw):
        form = request.httprequest.form
        if (request.httprequest.args or request.httprequest.files or form.getlist('confirm') != ['yes']
                or set(form) - {'csrf_token', 'confirm', 'assignment', 'comments'}):
            return request.not_found()
        ids = form.getlist('assignment')
        comments = form.get('comments', '').strip()
        if (not ids or len(ids) != len(set(ids)) or (aid is not None and ids != [str(aid)])
                or len(comments) > 2000):
            return request.not_found()
        rec = self._recipient(tid)
        if not rec:
            return request.not_found()
        selected = set(ids)
        rows = rec.assignment_ids.filtered(lambda row: str(row.id) in selected)
        if len(rows) != len(ids):
            return request.not_found()
        try:
            rows._acknowledge(rec, comments=comments)
        except UserError:
            return request.not_found()
        return request.redirect(f'{ROOT}/{tid}', code=303)
