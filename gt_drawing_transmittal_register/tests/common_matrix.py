from .common_communication import CommunicationCase
from ..models.recipient_status import FOLLOW, HISTORY, STATUS, WIZ


class MatrixCase(CommunicationCase):
    def positions(self, drawings=None):
        return self.model_as(STATUS).search([('drawing_id', 'in', (drawings or self.d1).ids)])

    def preview(self, source=None):
        action = (source or self.d1).action_prepare_redistribution()
        return self.model_as(WIZ).browse(action['res_id'])

    def generate(self, wizard=None):
        action = (wizard or self.preview()).action_create_redistribution()
        return self.model_as('gt.drawing.transmittal').browse(action['res_id'])

    def open_items(self, kind=None):
        domain = [('drawing_id', '=', self.d1.id), ('state', '=', 'open')]
        return self.model_as(FOLLOW).search(domain + ([('followup_type', '=', kind)] if kind else []))

    def origin(self, header):
        return self.model_as(HISTORY).search([('generated_transmittal_id', '=', header.id)])

