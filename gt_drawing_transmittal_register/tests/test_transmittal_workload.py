"""Representative read/generation workload, using explicit SQL scale fixtures.

SQL clones valid ORM-created records without exercising 10,000 lifecycle actions.
No constraints are disabled. The transaction is rolled back by TransactionCase.
Lifecycle and file validation are exercised separately by the behavioral suite.
"""
import json
from pathlib import Path
from time import perf_counter
from odoo import Command
from odoo.tests import tagged
from odoo.tools import SQL
from .common_transmittal import TransmittalCase


@tagged('post_install', '-at_install')
class TestTransmittalWorkload(TransmittalCase):
    def clone_rows(self, template, overrides):
        self.env.flush_all()
        self.cr.execute(SQL('SELECT * FROM %s WHERE id = %s', SQL.identifier(template._table), template.id))
        base = self.cr.dictfetchone()
        del base['id']
        columns = list(base)
        result = []
        for offset in range(0, len(overrides), 200):
            rows = [dict(base, **values) for values in overrides[offset:offset + 200]]
            self.cr.execute(SQL('INSERT INTO %s (%s) VALUES %s RETURNING id', SQL.identifier(template._table),
                SQL(', ').join(SQL.identifier(column) for column in columns),
                SQL(', ').join(SQL('(%s)', SQL(', ').join(SQL('%s', row[column]) for column in columns)) for row in rows)))
            result.extend(row[0] for row in self.cr.fetchall())
        return template.browse(result)

    def test_t284_representative_workload(self):
        if not self.cr.dbname.startswith('gt_dtr_p1_'):
            self.skipTest('Workload fixtures require a disposable gt_dtr_p1_* database.')
        projects = self.env['project.project'].create([{'name': 'Workload %s' % i, 'company_id': self.a.id,
            'drawing_user_ids': [Command.set([self.controller.id, self.viewer.id])]} for i in range(50)])
        drawings = self.model_as('gt.drawing.register').create([{'drawing_number': 'LOAD-%s-%s' % (project.id, i),
            'name': 'Load drawing %s' % i, 'project_id': project.id, 'company_id': self.a.id} for project in projects for i in range(40)])
        revision_values = [{'drawing_id': drawing.id, 'project_id': drawing.project_id.id,
            'revision_code': 'R%s' % index, 'normalized_revision_code': 'R%s' % index,
            'revision_sequence': index, 'state': 'published' if index == 3 else 'superseded'}
            for drawing in drawings for index in (1, 2, 3)]
        revisions = self.clone_rows(self.r1, revision_values)
        attachments = self.clone_rows(self.attachment(self.r1), [{'res_id': revision.id} for revision in revisions])
        self.assertEqual(len(attachments), 6000)
        for drawing, revision in zip(drawings, revisions[2::3]):
            self.cr.execute('UPDATE gt_drawing_register SET current_revision_id = %s WHERE id = %s', [revision.id, drawing.id])
        partners = self.env['res.partner'].create([{'name': 'Workload recipient %s' % i} for i in range(500)])
        configurations = self.model_as('gt.drawing.distribution').create([{'project_id': project.id,
            'company_id': self.a.id, 'partner_id': partner.id} for project, group in zip(projects, range(50)) for partner in partners[group * 10:group * 10 + 10]])
        template = self.issue()
        headers = self.clone_rows(template, [{'name': 'LOAD/%s' % index, 'project_id': projects[index // 20].id} for index in range(1000)])
        lines = self.clone_rows(template.line_ids[0], [{'transmittal_id': header.id, 'project_id': projects[index // 20].id,
            'drawing_id': drawings[(index // 20) * 40].id, 'revision_id': revisions[(index // 20) * 120 + 2].id,
            'drawing_number_snapshot': drawings[(index // 20) * 40].drawing_number,
            'drawing_title_snapshot': drawings[(index // 20) * 40].name} for index, header in enumerate(headers)])
        recipients = self.clone_rows(template.recipient_ids, [{'transmittal_id': header.id,
            'project_id': projects[index // 20].id, 'distribution_id': configurations[(index // 20) * 10 + n].id,
            'partner_id': partners[(index // 20) * 10 + n].id,
            'recipient_name_snapshot': partners[(index // 20) * 10 + n].name} for index, header in enumerate(headers) for n in range(10)])
        assignments = self.clone_rows(template.assignment_ids[0], [{'transmittal_id': header.id,
            'project_id': projects[index // 20].id, 'transmittal_line_id': lines[index].id,
            'transmittal_recipient_id': recipients[index * 10 + n].id, 'partner_id': partners[(index // 20) * 10 + n].id,
            'drawing_id': drawings[(index // 20) * 40].id, 'revision_id': revisions[(index // 20) * 120 + 2].id}
            for index, header in enumerate(headers) for n in range(10)])
        self.env.invalidate_all()
        report = {'fixture': {'projects': len(projects), 'drawings': len(drawings), 'revisions': len(revisions),
            'distributions': len(configurations), 'transmittals': len(headers), 'assignments': len(assignments)}, 'checks': {}}
        def measure(name, callback, max_queries):
            start, queries = perf_counter(), self.cr.sql_log_count
            result = callback()
            metrics = {'seconds': round(perf_counter() - start, 3), 'queries': self.cr.sql_log_count - queries}
            report['checks'][name] = metrics
            self.assertLess(metrics['queries'], max_queries, (name, metrics))
            self.assertLess(metrics['seconds'], 60, (name, metrics))
            return result
        mapping = measure('recipient_lookup_2000_drawings', lambda: self.model_as('gt.drawing.distribution')._for_drawings(drawings.with_user(self.controller)), 150)
        self.assertEqual(sum(len(values) for values in mapping.values()), 20000)
        rows = measure('transmittal_list_80_rows', lambda: self.model_as('gt.drawing.transmittal').search_read([
            ('id', 'in', headers.ids)], ['name', 'subject', 'drawing_count', 'recipient_count', 'assignment_count'], limit=80), 100)
        self.assertEqual(len(rows), 80)
        counts = measure('project_smart_counts_50_projects', lambda: projects.with_user(self.viewer).read([
            'transmittal_count', 'distribution_contact_count']), 100)
        self.assertTrue(all(row['transmittal_count'] == 20 and row['distribution_contact_count'] == 10 for row in counts))
        # T409: the same 10,000 issued assignments with communications enabled.
        self.env.invalidate_all()
        summaries = measure('communication_list_80', lambda: self.model_as('gt.drawing.transmittal').search_read([
            ('id', 'in', headers.ids)], ['delivery_progress', 'acknowledgement_progress', 'pending_count', 'overdue'],
            limit=80), 100)
        self.assertEqual(len(summaries), 80)
        self.assertTrue(all(row['delivery_progress'].startswith('0/10 sent') for row in summaries))
        pending = measure('pending_50_projects', lambda: projects.with_user(self.viewer).read(['pending_drawing_count']), 50)
        self.assertTrue(all(row['pending_drawing_count'] == 0 for row in pending))
        draft = self.model_as('gt.drawing.transmittal').create({'project_id': projects[0].id, 'company_id': self.a.id,
            'subject': 'Workload generation', 'line_ids': [Command.create({'drawing_id': d.id, 'revision_id': d.current_revision_id.id}) for d in drawings[:40]]})
        measure('generate_400_scoped_assignments', draft.action_prepare_recipients, 3000)
        self.assertEqual(draft.assignment_count, 400)
        self.assertEqual(draft.recipient_count, 10)
        report['result'] = 'PASS'
        (Path(__file__).resolve().parents[1] / '.test/phase3_workload.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
