import base64
import binascii
import hashlib
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.binary import BinaryBytes, BinaryValue


# An in-process capability, never a serializable caller-provided bypass flag.
_FILE_CAPABILITY = object()
_GROUP = 'gt_drawing_transmittal_register.'


class DrawingRevision(models.Model):
    _name = 'gt.drawing.revision'
    _description = 'Drawing Revision'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _check_company_auto = True
    _order = 'drawing_id, revision_sequence desc, id desc'
    _rec_name = 'revision_code'

    drawing_id = fields.Many2one('gt.drawing.register', required=True, ondelete='restrict', check_company=True, index=True)
    company_id = fields.Many2one(related='drawing_id.company_id', store=True, readonly=True, index=True)
    project_id = fields.Many2one(related='drawing_id.project_id', store=True, readonly=True, index=True)
    revision_code = fields.Char(required=True)
    normalized_revision_code = fields.Char(required=True, readonly=True, copy=False)
    revision_sequence = fields.Integer(required=True, readonly=True, copy=False)
    revision_date = fields.Date(required=True, default=fields.Date.context_today)
    revision_description = fields.Text()
    issue_purpose = fields.Char(required=True, default='For review')
    file_data = fields.Binary(attachment=True, copy=False)
    file_name = fields.Char(copy=False)
    file_checksum = fields.Char(readonly=True, copy=False)
    file_size = fields.Integer(readonly=True, copy=False)
    state = fields.Selection([(s, s.title()) for s in ('draft', 'submitted', 'approved', 'published', 'superseded', 'rejected')],
        required=True, default='draft', readonly=True, copy=False, tracking=True, index=True)
    prepared_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    submitted_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    submitted_at = fields.Datetime(readonly=True, copy=False)
    approved_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    approved_at = fields.Datetime(readonly=True, copy=False)
    published_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    published_at = fields.Datetime(readonly=True, copy=False)
    rejected_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    rejected_at = fields.Datetime(readonly=True, copy=False)
    rejection_reason = fields.Text()
    superseded_at = fields.Datetime(readonly=True, copy=False)

    _code_unique = models.Constraint('UNIQUE(drawing_id, normalized_revision_code)', 'Revision code already exists for this drawing.')
    _sequence_unique = models.Constraint('UNIQUE(drawing_id, revision_sequence)', 'Revision sequence already exists for this drawing.')
    _sequence_positive = models.Constraint('CHECK(revision_sequence > 0)', 'Revision sequence must be positive.')
    _single_published = models.UniqueIndex('(drawing_id) WHERE state = \'published\'')

    def _require_role(self, manager=False):
        group = 'group_drawing_manager' if manager else 'group_document_controller'
        if not self.env.su and not self.env.user.has_group(_GROUP + group):
            raise AccessError('This operation requires the appropriate Drawing Control role.')

    @api.model
    def _check_input(self, vals):
        protected = {'state', 'company_id', 'project_id', 'normalized_revision_code', 'file_checksum', 'file_size',
            'prepared_by_id', 'submitted_by_id', 'submitted_at', 'approved_by_id', 'approved_at',
            'published_by_id', 'published_at', 'rejected_by_id', 'rejected_at', 'superseded_at'}
        if protected & vals.keys():
            raise AccessError('Lifecycle and integrity metadata are controlled by the server.')

    @api.model
    def _content_vals(self, vals, record=None):
        vals = dict(vals)
        if 'revision_code' in vals:
            code = (vals['revision_code'] or '').strip()
            if not code:
                raise ValidationError('Revision code is required.')
            vals.update(revision_code=code, normalized_revision_code=code.upper())
        if 'file_data' in vals or 'file_name' in vals:
            data = vals.get('file_data', record.with_context(bin_size=False).file_data if record else False)
            embedded_name = data.get('filename') if isinstance(data, dict) else data.filename if isinstance(data, BinaryValue) else False
            name = vals['file_name'] if 'file_name' in vals else embedded_name or (record.file_name if record else False)
            if isinstance(data, dict):
                if 'content' in data and not data['content']:
                    raise ValidationError('Drawing uploads must not be empty.')
                if 'content' not in data and not record:
                    raise ValidationError('A new file upload must contain file content.')
                data = data.get('content', record.file_data if record else False)
            if data is not False and data is not None and not data:
                raise ValidationError('Drawing uploads must not be empty.')
            if data:
                name, raw = self._validate_file(data, name)
                vals.update(file_data=BinaryBytes(raw, filename=name), file_name=name,
                            file_checksum=hashlib.sha256(raw).hexdigest(), file_size=len(raw))
            else:
                vals.update(file_checksum=False, file_size=0)
        return vals

    @api.model
    def _validate_file(self, data, name):
        name = (name or '').replace('\\', '/').split('/')[-1].strip()
        name = re.sub(r'[\x00-\x1f\x7f]', '', name)
        if not name or len(name) > 255 or '.' not in name:
            raise ValidationError('A valid filename is required.')
        ext = name.rsplit('.', 1)[-1].lower()
        if ext not in {'pdf', 'dwg', 'dxf', 'png', 'jpg', 'jpeg'}:
            raise ValidationError('Supported drawing files: PDF, DWG, DXF, PNG and JPEG.')
        # Fixed 25 MiB MVP cap. Reject encoded payloads before decoding as well.
        limit = 25 * 1024 * 1024
        if isinstance(data, BinaryValue):
            if data.size > limit:
                raise ValidationError('Drawing files may not exceed 25 MiB.')
            raw = data.content
        else:
            if not isinstance(data, (str, bytes)):
                raise ValidationError('Invalid drawing binary value.')
            if len(data) > ((limit + 2) // 3) * 4:
                raise ValidationError('Drawing files may not exceed 25 MiB.')
            try:
                raw = base64.b64decode(data, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValidationError('Invalid binary file encoding.') from exc
        if not raw or len(raw) > limit:
            raise ValidationError('Drawing files must be nonempty and at most 25 MiB.')
        valid = {'pdf': raw.startswith(b'%PDF-'), 'dwg': bool(re.match(rb'AC10[0-9]{2}', raw)),
                 'dxf': raw.startswith(b'AutoCAD Binary DXF\r\n\x1a\x00') or bool(re.match(rb'\s*0\s+SECTION\s', raw)),
                 'png': raw.startswith(b'\x89PNG\r\n\x1a\n'),
                 'jpg': raw.startswith(b'\xff\xd8\xff'), 'jpeg': raw.startswith(b'\xff\xd8\xff')}
        if not valid[ext]:
            raise ValidationError('File content does not match the filename format.')
        return name, raw

    def _check_integrity(self):
        self.ensure_one()
        data = self.with_context(bin_size=False).file_data
        if not data:
            raise ValidationError('Upload a drawing file before submission.')
        _name, raw = self._validate_file(data, self.file_name)
        if hashlib.sha256(raw).hexdigest() != self.file_checksum or len(raw) != self.file_size:
            raise ValidationError('Drawing file integrity verification failed.')

    @api.model_create_multi
    def create(self, vals_list):
        self._require_role()
        result = self.browse()
        # Serialize allocation and ownership changes on the drawing row.
        drawings = self.env['gt.drawing.register'].browse(sorted({v.get('drawing_id') or self.env.context.get('default_drawing_id') for v in vals_list}))
        drawings.check_access('write')
        drawings._lock()
        for original in vals_list:
            self._check_input(original)
            vals = dict(original)
            vals['revision_code'] = vals.get('revision_code', self.env.context.get('default_revision_code'))
            drawing = self.env['gt.drawing.register'].browse(vals.get('drawing_id') or self.env.context.get('default_drawing_id'))
            drawing.ensure_one()
            drawing.project_id._check_drawing_access()
            if not drawing.active:
                raise ValidationError('Unarchive the drawing before creating revisions.')
            last = self.sudo().search([('drawing_id', '=', drawing.id)], order='revision_sequence desc', limit=1)
            vals['revision_sequence'] = vals.get('revision_sequence', last.revision_sequence + 1)
            for key in ('submitted_by_id', 'submitted_at', 'approved_by_id', 'approved_at', 'published_by_id',
                        'published_at', 'rejected_by_id', 'rejected_at', 'superseded_at'):
                vals[key] = False
            vals.update(state='draft', prepared_by_id=self.env.uid,
                        file_data=vals.get('file_data', False))
            vals = self._content_vals(vals)
            vals.setdefault('file_name', False)
            result |= super(DrawingRevision, self.with_context(_gt_file_cap=_FILE_CAPABILITY)).create(vals)
        for record in result:
            record._message_log(body='Drawing revision created.')
        return result.with_env(self.env)

    def write(self, vals):
        self._require_role()
        self.check_access('write')
        self._check_input(vals)
        if {'drawing_id', 'revision_sequence'} & vals.keys():
            raise AccessError('Revision ownership and sequence cannot be reassigned.')
        self.mapped('drawing_id')._lock()
        self.invalidate_recordset()
        for revision in self:
            revision.project_id._check_drawing_access()
            if set(vals) == {'rejection_reason'} and revision.state == 'submitted':
                self._require_role(True)
                super(DrawingRevision, revision).write(vals)
                continue
            if revision.state != 'draft':
                raise ValidationError('Only draft revisions can be edited; create a new revision for corrections.')
            super(DrawingRevision, revision.with_context(_gt_file_cap=_FILE_CAPABILITY)).write(self._content_vals(vals, revision))
        return True

    def unlink(self):
        self._require_role()
        self.check_access('unlink')
        self.mapped('drawing_id')._lock()
        self.invalidate_recordset()
        if any(r.state != 'draft' for r in self):
            raise ValidationError('Controlled revision history cannot be deleted.')
        return super(DrawingRevision, self.with_context(_gt_file_cap=_FILE_CAPABILITY)).unlink()

    def _transition(self, source, target, manager=False):
        self.ensure_one()
        self._require_role(manager)
        self.check_access('write')
        self.drawing_id._lock()
        self.invalidate_recordset()
        self.project_id._check_drawing_access()
        if self.state != source:
            raise ValidationError('Invalid revision state transition.')
        if target in ('submitted', 'approved', 'published'):
            self._check_integrity()
        vals = {'state': target, target + '_by_id': self.env.uid, target + '_at': fields.Datetime.now()}
        super(DrawingRevision, self).write(vals)
        self._message_log(body='Revision %s.' % target)

    def action_submit(self):
        self._transition('draft', 'submitted')
        return True

    def action_approve(self):
        self._transition('submitted', 'approved', manager=True)
        return True

    def action_reject(self):
        self.ensure_one()
        if not (self.rejection_reason or '').strip():
            raise ValidationError('A rejection reason is required.')
        self._transition('submitted', 'rejected', manager=True)
        return True

    def action_publish(self):
        self.ensure_one()
        self._require_role(True)
        self.check_access('write')
        # A savepoint makes the entire publication atomic even if a caller catches errors.
        with self.env.cr.savepoint():
            drawing = self.drawing_id
            drawing.project_id._lock_drawing_ownership()
            # A failed email may include other drawings for this same contact.
            # Supersession changes their retry guidance as well. Lock the union
            # in one ordered pass before changing the published pointer.
            affected = self.env['gt.drawing.followup'].sudo().search([
                ('project_id', '=', drawing.project_id.id), ('state', '=', 'open'),
                ('followup_type', '=', 'delivery'),
                ('assignment_id.transmittal_recipient_id.assignment_ids.drawing_id', '=', drawing.id),
            ]).drawing_id
            scope = drawing | affected
            scope._lock()
            self.invalidate_recordset()
            self.project_id._check_drawing_access()
            if self.state == 'published' and drawing.current_revision_id == self:
                return True
            if not drawing.active or self.state != 'approved':
                raise ValidationError('Only approved revisions of active drawings can be published.')
            self._check_integrity()
            previous = drawing.current_revision_id
            if previous and previous.revision_sequence >= self.revision_sequence:
                raise ValidationError('An older revision cannot replace the current revision.')
            now = fields.Datetime.now()
            if previous:
                super(DrawingRevision, previous).write({'state': 'superseded', 'superseded_at': now})
                # Flush the old state before the partial unique index sees the new publication.
                previous.flush_recordset(['state'])
                previous._message_log(body='Revision superseded.')
            super(DrawingRevision, self).write({'state': 'published', 'published_by_id': self.env.uid, 'published_at': now})
            # Parent write deliberately bypasses only this module's protected-field guard.
            from .drawing_register import DrawingRegister
            super(DrawingRegister, drawing).write({'current_revision_id': self.id})
            self.env['gt.drawing.recipient.status']._refresh(scope)
            self._message_log(body='Revision published.')
        return True

    def action_create_next_revision(self):
        self.ensure_one()
        self.check_access('read')
        return self.drawing_id.action_create_next_revision()


