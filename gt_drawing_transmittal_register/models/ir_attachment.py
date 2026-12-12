from odoo import api, models
from odoo.exceptions import AccessError

from .drawing_revision import _FILE_CAPABILITY
from .communication import ACK, EVENT, _EVIDENCE_CAP, MANAGER, CONTROLLER

EVIDENCE = {ACK: MANAGER, EVENT: CONTROLLER}


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

    def _check_contents(self, values):
        controlled = values.get('res_model') in EVIDENCE or values.get('res_model') == 'gt.drawing.revision' or any(
            a.res_model == 'gt.drawing.revision' for a in self.sudo())
        if controlled:
            # Core normally resizes large images. Drawing files must retain
            # their exact original bytes and the checksum computed before storage.
            return super(IrAttachment, self.with_context(image_no_postprocess=True))._check_contents(values)
        return super()._check_contents(values)

    def _guard_drawing_file(self, vals=None):
        vals = vals or {}
        if any(a.res_model in EVIDENCE for a in self.sudo()):
            raise AccessError('Original evidence files are immutable.')
        if vals.get('res_model') in EVIDENCE or self.env.context.get('default_res_model') in EVIDENCE:
            if (self or self.env.context.get('_gt_evidence') is not _EVIDENCE_CAP
                    or vals.get('res_field') != 'evidence_file'):
                raise AccessError('Evidence files require a controlled recording action.')
        # Read identity only under sudo; never grant access to the linked file.
        protected = self.sudo().filtered(lambda a: a.res_model == 'gt.drawing.revision')
        entering = vals.get('res_model') == 'gt.drawing.revision'
        if not protected and not entering:
            return
        if self.env.context.get('_gt_file_cap') is not _FILE_CAPABILITY:
            raise AccessError('Drawing revision attachments can only be changed through the draft revision file field.')
        for attachment in protected:
            revision = self.env['gt.drawing.revision'].browse(attachment.res_id)
            if revision.exists() and revision.state != 'draft':
                raise AccessError('Controlled revision attachments are immutable.')
        if vals.get('public') or vals.get('access_token') or vals.get('type', 'binary') != 'binary' or vals.get('url'):
            raise AccessError('Drawing files must remain private binary attachments.')
        if entering and vals.get('res_field') != 'file_data':
            raise AccessError('Only the controlled drawing binary field may own revision attachments.')

    @api.model_create_multi
    def create(self, vals_list):
        secured = []
        for original in vals_list:
            vals = dict(original)
            self.browse()._guard_drawing_file(vals)
            if vals.get('res_model') == 'gt.drawing.revision' or vals.get('res_model') in EVIDENCE:
                vals.update(public=False, access_token=False, type='binary', url=False)
            elif self.env.context.get('default_res_model') == 'gt.drawing.revision':
                raise AccessError('Revision attachments require an explicit controlled owner.')
            secured.append(vals)
        return super().create(secured)

    def write(self, vals):
        self._guard_drawing_file(vals)
        return super().write(vals)

    def unlink(self):
        self._guard_drawing_file()
        return super().unlink()


class IrBinary(models.AbstractModel):
    _inherit = 'ir.binary'

    def _find_record(self, xmlid=None, res_model='ir.attachment', res_id=None, access_token=None, field=None):
        # Check BEFORE core token/public shortcuts and its return of a sudo record.
        record = self.env.ref(xmlid, False) if xmlid else self.env[res_model].browse(res_id) if res_id and res_model in self.env else None
        if record:
            owner = record.sudo().res_model if record._name == 'ir.attachment' else record._name
            if owner in EVIDENCE:
                if not self.env.su and not self.env.user.has_group(EVIDENCE[owner]):
                    raise AccessError('Restricted evidence.')
                target = self.env[owner].browse(record.sudo().res_id) if record._name == 'ir.attachment' else record
                target.check_access('read')
        if record and record._name == 'ir.attachment':
            meta = record.sudo()
            if meta.res_model == 'gt.drawing.revision':
                self.env['gt.drawing.revision'].browse(meta.res_id).check_access('read')
                record.check_access('read')
        elif record and record._name == 'gt.drawing.revision':
            record.check_access('read')
        return super()._find_record(xmlid, res_model, res_id, access_token, field)
