from collections import defaultdict
import logging
from psycopg2.extensions import TransactionRollbackError

from markupsafe import Markup
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .communication import ASSIGN
from .recipient_status import BATCH, DRAWING, FOLLOW, REVISION, STATUS

_logger = logging.getLogger(__name__)
TYPES = [('missing', 'Initial Distribution Required'), ('outdated', 'Drawing Redistribution Required'),
         ('delivery', 'Review Drawing Delivery'), ('overdue', 'Overdue Drawing Acknowledgement')]


class DrawingFollowup(models.Model):
    _name = FOLLOW
    _description = 'Drawing Follow-up'
    _inherit = ['gt.drawing.controlled', 'mail.thread', 'mail.activity.mixin']
    _rec_name = 'followup_type'
    _order = 'state, due_date, id'
    _open_key = models.UniqueIndex("(business_key) WHERE state = 'open'")

    business_key = fields.Char(required=True)
    drawing_id = fields.Many2one(DRAWING, required=True, ondelete='restrict', index=True)
    revision_id = fields.Many2one(REVISION, required=True, ondelete='restrict', index=True)
    partner_id = fields.Many2one('res.partner', required=True, ondelete='restrict')
    recipient_status_id = fields.Many2one(STATUS, index=True)
    assignment_id = fields.Many2one(ASSIGN, ondelete='restrict', index=True)
    transmittal_id = fields.Many2one(related='assignment_id.transmittal_id', store=True, index=True)
    followup_type = fields.Selection(TYPES, required=True)
    responsible_user_id = fields.Many2one('res.users', string='Follow-up Owner', index=True)
    due_date = fields.Date(required=True)
    state = fields.Selection([('open', 'Open'), ('resolved', 'Resolved')], default='open', index=True)
    activity_id = fields.Many2one('mail.activity', ondelete='set null')
    resolved_at = fields.Datetime()
    resolution_reason = fields.Char()

    def message_subscribe(self, partner_ids=None, subtype_ids=None):
        # Prevent activity creation from subscribing owners to future updates.
        return True

    def _reconcile(self, drawings, statuses, obligations):
        existing = {r.business_key: r for r in self.search([('drawing_id', 'in', drawings.ids), ('state', '=', 'open')])}
        create, keep = [], []
        for s in statuses:
            for kind, revision, assignment, due in obligations[s.drawing_id.id, s.partner_id.id]:
                key = f'{kind}/{assignment}' if kind == 'overdue' else f'{kind}/{revision}/{s.partner_id.id}'
                values = dict(recipient_status_id=s.id, responsible_user_id=s.responsible_user_id.id, assignment_id=assignment)
                item = existing.pop(key, None)
                if item:
                    if any(item[k].id != v for k, v in values.items()):
                        item._change(values)
                    keep.append(item.id)
                else:
                    create.append(dict(values, company_id=s.company_id.id, project_id=s.project_id.id,
                        drawing_id=s.drawing_id.id, revision_id=revision, partner_id=s.partner_id.id,
                        due_date=due, followup_type=kind, business_key=key))
        close = defaultdict(list)
        for item in existing.values():
            if item.followup_type == 'overdue':
                reason = 'Assignment acknowledged' if item.assignment_id.acknowledgement_ids else 'Issue cancelled'
            elif not item.recipient_status_id.is_required_recipient:
                reason = 'Recipient no longer required'
            elif item.revision_id != item.drawing_id.current_revision_id:
                reason = 'Target superseded'
            elif item.followup_type == 'delivery':
                reason = ('Issue cancelled' if item.assignment_id.transmittal_id.state == 'cancelled'
                          else 'Communication evidence recorded')
            else:
                reason = 'Current issue recorded' if item.recipient_status_id.current_revision_issued else 'Distribution position changed'
            close[reason].append(item.id)
        for reason, ids in close.items():
            items = self.browse(ids)
            items.activity_id.filtered('active').unlink()
            items._change(dict(state='resolved', resolved_at=fields.Datetime.now(), resolution_reason=reason))
        if create:
            keep.extend(self._insert(create).ids)
        self.browse(keep)._remind()

    def _remind(self):
        if not self:
            return
        activity = self.env['mail.activity'].with_context(mail_activity_quick_update=True)
        model_id = self.env['ir.model']._get_id(FOLLOW)
        kind = self.env.ref('mail.mail_activity_data_todo')
        values, targets = [], []
        for item in self:
            old, user = item.activity_id, item.responsible_user_id
            if old.active and old.user_id != user:
                old.unlink()
                old = activity
            if not user:
                continue
            note = Markup('<p>%s · %s / %s</p><p>%s</p>') % (
                item.project_id.name, item.drawing_id.drawing_number, item.revision_id.revision_code, item.partner_id.name)
            if old.active:
                if old.note != note or old.date_deadline != item.due_date:
                    old.write(dict(note=note, date_deadline=item.due_date))
                continue
            targets.append(item)
            values.append(dict(user_id=user.id, res_model_id=model_id, res_id=item.id,
                summary=dict(TYPES)[item.followup_type], activity_type_id=kind.id, note=note,
                date_deadline=item.due_date, automated=True))
        if values:
            for item, reminder in zip(targets, activity.create(values)):
                item._change({'activity_id': reminder.id})


class Activity(models.Model):
    _inherit = 'mail.activity'

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            target = self.env['ir.model']._get_id(FOLLOW)
            defaults = self.env.context
            if any(v.get('res_model_id', defaults.get('default_res_model_id')) == target
                   or v.get('res_model', defaults.get('default_res_model')) == FOLLOW for v in vals_list):
                raise AccessError('Drawing Control schedules follow-up reminders.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and (vals.get('res_model') == FOLLOW or
                ('res_model_id' in vals and vals['res_model_id'] == self.env['ir.model']._get_id(FOLLOW))):
            raise AccessError('Cannot move another activity to a controlled follow-up.')
        if {'user_id', 'res_model_id', 'res_id', 'res_model', 'activity_type_id', 'date_deadline'} & vals.keys() or vals.get('active'):
            if any(a.res_model == FOLLOW for a in self.sudo()) and not self.env.su:
                raise AccessError('Drawing reminders follow the authorized business owner and deadline.')
        return super().write(vals)


class Reconciliation(models.Model):
    _inherit = STATUS

    @api.model
    def _reconcile_batch(self, drawings):
        failed = []
        try:
            with self.env.cr.savepoint():
                self._refresh(drawings)
        except TransactionRollbackError:
            # A repeatable-read snapshot cannot be repaired with a savepoint.
            raise
        except Exception:
            # Retry by drawing so one invalid configuration cannot starve the rest.
            for drawing in drawings:
                try:
                    with self.env.cr.savepoint():
                        self._refresh(drawing)
                except TransactionRollbackError:
                    raise
                except Exception:
                    failed.append(drawing.id)
                    _logger.exception('Drawing reconciliation failed for drawing %s', drawing.id)
        return failed

    @api.model
    def _cron_distribution(self):
        if not self.env.su:
            raise AccessError('Only the internal drawing reconciliation job may run this sweep.')
        store = self.env['ir.config_parameter']
        key = 'gt_drawing_transmittal_register.sweep_cursor'
        cursor = int(store.get_str(key, '0'))
        model = self.env[DRAWING].with_context(active_test=False)
        drawings = model.search([('id', '>', cursor)], order='id', limit=BATCH + 1)
        batch = drawings[:BATCH]
        failed = self._reconcile_batch(batch)
        more = len(drawings) > BATCH
        store.set_str(key, str(batch[-1].id if more else 0))
        if self.env.context.get('ir_cron_progress_id'):
            self.env['ir.cron']._commit_progress(len(batch) - len(failed), remaining=int(more))
        if failed:
            raise UserError('Drawing reconciliation failed for IDs %s. See server log.' % failed)
        return len(batch)


