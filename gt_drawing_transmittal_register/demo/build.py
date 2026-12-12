"""Optional Odoo shell fixture for a disposable demonstration database only."""
import base64
from datetime import timedelta
from io import BytesIO

from odoo import Command, fields
from odoo.tools.pdf import PdfFileWriter


def build(env):
    if not env.cr.dbname.startswith('gt_dtr_p1_'):
        raise ValueError('Use an isolated gt_dtr_p1_ demonstration database.')
    name = 'Commercial Building Construction'
    if env['project.project'].search_count([('name', '=', name)]):
        raise ValueError('The demonstration project already exists.')
    company = env.company
    project = env['project.project'].create(dict(name=name, company_id=company.id, privacy_visibility='employees'))
    base = dict(company_id=company.id, project_id=project.id)
    disciplines = {code: env['gt.drawing.discipline'].create(dict(code=code, name=title, company_id=company.id))
                   for code, title in [('ARC', 'Architectural'), ('STR', 'Structural'),
                                       ('ELE', 'Electrical'), ('MEP', 'Mechanical')]}
    for i, role in enumerate(['Client Representative', 'Architect', 'Site Engineer', 'Civil Contractor',
                              'Electrical Consultant', 'Mechanical Contractor']):
        partner = env['res.partner'].create(dict(name=role, email=f'contact{i}@example.test'))
        env['gt.drawing.distribution'].create(dict(base, partner_id=partner.id))

    output = BytesIO()
    writer = PdfFileWriter()
    writer.add_blank_page(width=600, height=400)
    writer.write(output)
    pdf = base64.b64encode(output.getvalue()).decode('ascii')

    def publish(drawing, code):
        revision = env['gt.drawing.revision'].create(dict(drawing_id=drawing.id, revision_code=code,
            file_data=pdf, file_name=f'{drawing.drawing_number}-{code}.pdf', revision_description='Sample issue'))
        revision.action_submit()
        revision.action_approve()
        revision.action_publish()

    drawings = env['gt.drawing.register']
    for number, title in [('ARC-001', 'Ground Floor Layout'), ('ARC-002', 'Building Elevation'),
                          ('STR-001', 'Foundation Layout'), ('STR-002', 'Column Details'),
                          ('ELE-001', 'Electrical Layout'), ('MEP-001', 'Mechanical Services Layout')]:
        d = drawings.create(dict(base, drawing_number=number, name=title, discipline_id=disciplines[number[:3]].id))
        publish(d, 'R01')
        drawings |= d

    date = fields.Date.today()

    def issue(rows):
        h = env['gt.drawing.transmittal'].create(dict(base, subject='Coordination set', acknowledgement_required=True,
            acknowledgement_due_date=date + timedelta(days=7), line_ids=[Command.create(dict(
                drawing_id=d.id, revision_id=d.current_revision_id.id)) for d in rows]))
        h.action_prepare_recipients()
        h.action_review_revisions()
        h.action_issue()
        return h

    original = issue(drawings[:4])
    r = original.recipient_ids[0]
    env['gt.drawing.acknowledge.wizard'].create(dict(mode='ack', transmittal_id=original.id,
        transmittal_recipient_id=r.id, assignment_ids=[Command.set(r.assignment_ids[:2].ids)],
        acknowledgement_date=date, evidence_file=pdf, evidence_file_name='sample.pdf')).action_confirm()
    withdrawn = issue(drawings[4])
    env['gt.drawing.cancel.transmittal.wizard'].create(dict(transmittal_id=withdrawn.id,
        reason='Coordination hold')).action_confirm()
    publish(drawings[2], 'R02')
    preview = drawings[2].action_prepare_redistribution()
    env['gt.drawing.redistribute.wizard'].browse(preview['res_id']).action_create_redistribution()
    return project


