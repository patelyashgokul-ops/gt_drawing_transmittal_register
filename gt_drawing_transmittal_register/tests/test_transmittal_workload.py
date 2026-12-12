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
        # P4-525. Scale fixtures are synthetic. Reconcile a real 40-drawing batch,
        # including all 200 issued assignments for one project, through the ORM.
        from odoo import fields
        from ..models.recipient_status import STATUS, FOLLOW, WIZ
        from .common import PDF
        from .common_communication import WIZ as COMM
        today = fields.Date.today()
        sample = self.issue(self.transmittal(self.d1, acknowledgement_required=True, acknowledgement_due_date=today))
        for mode in ('ack', 'delivery'):
            self.model_as(COMM, self.manager).create(dict(mode=mode, transmittal_id=sample.id,
                transmittal_recipient_id=sample.recipient_ids.id, assignment_ids=[Command.set(sample.assignment_ids.ids)],
                acknowledgement_date=today, delivery_date=today, delivery_method='handover',
                evidence_file=PDF, evidence_file_name='sample.pdf')).action_confirm()
        self.env.flush_all()
        self.cr.execute('UPDATE gt_drawing_transmittal SET acknowledgement_required=true, acknowledgement_due_date=%s WHERE id IN %s',
                        [today, tuple(headers.ids)])
        def references(i):
            return dict(project_id=projects[i // 200].id, transmittal_id=headers[i // 10].id,
                        transmittal_recipient_id=recipients[i].id, partner_id=partners[(i // 200) * 10 + i % 10].id)
        receipts = self.clone_rows(sample.acknowledgement_ids, [dict(references(i), assignment_id=assignments[i].id,
            drawing_id=drawings[(i // 200) * 40].id, revision_id=revisions[(i // 200) * 120 + 2].id)
            for i in range(0, 10000, 2)])
        events = self.clone_rows(sample.delivery_ids, [references(i) for i in range(0, 10000, 5)])
        self.cr.execute('INSERT INTO gt_delivery_assignment_rel (event_id,assignment_id) SELECT * FROM unnest(%s::int[], %s::int[])',
                        [events.ids, assignments[::5].ids])
        # Clone uncovered positions on 19 drawings per project and rebuild the
        # 50 high-history drawings from authoritative assignments below.
        matrix = self.model_as(STATUS)
        template_status = matrix.search([('drawing_id', '=', self.d2.id)])
        clones = self.clone_rows(template_status, [dict(project_id=projects[g].id, drawing_id=drawings[g*40+n].id,
            partner_id=partners[g*10+p].id, distribution_id=configurations[g*10+p].id,
            current_revision_id=revisions[(g*40+n)*3+2].id, last_issued_assignment_id=None,
            latest_effective_assignment_id=None, latest_acknowledgement_id=None, latest_delivery_event_id=None,
            latest_delivery_revision_id=None, current_revision_issued=False, current_revision_acknowledged=False,
            distribution_status='missing', missing_distribution=True, redistribution_required=True,
            current_revision_delivery_status=None, discipline_id=None, exception_reason='Not Distributed')
            for g in range(50) for n in range(1, 20) for p in range(10)])
        self.env.invalidate_all()
        measure('coverage_10000_assignments', lambda: matrix._refresh(drawings[::40]), 1200)
        scope = [('project_id', 'in', projects.ids)]
        # These fixtures never commit, so autovacuum cannot collect statistics
        # on the imported rows. Keep both plans for diagnosing skew and joins.
        self.env.flush_all()
        def count_plan():
            query = matrix._search(scope + [('missing_distribution', '=', True)])
            self.cr.execute(SQL('EXPLAIN %s', query.select(SQL('COUNT(*)'))))
            return [row[0] for row in self.cr.fetchall()]
        report['before_analyze'] = count_plan()
        self.cr.execute('ANALYZE gt_drawing_recipient_status, gt_drawing_register, '
                        'gt_drawing_project_user_rel, project_project, gt_drawing_transmittal_assignment')
        report['after_analyze'] = count_plan()
        self.assertEqual(matrix.search_count(scope), 10000)
        report['fixture'].update(statuses=10000, acknowledgements=len(receipts), delivery_events=len(events))
        self.assertEqual(matrix.search_count(scope + [('current_revision_acknowledged', '=', True)]), 250)
        self.assertEqual(matrix.search_count(scope + [('latest_delivery_event_id', '!=', False)]), 100)
        self.env.invalidate_all()
        self.assertEqual(len(measure('matrix_80', lambda: matrix.search_read(scope, ['project_id', 'partner_id',
            'drawing_id', 'current_revision_id', 'last_issued_revision_id','latest_effective_issued_revision_id',
            'latest_delivery_revision_id', 'latest_acknowledged_revision_id', 'distribution_status'], limit=80), 100)), 80)
        for flag, expected in [('missing_distribution', 9500), ('outdated_exposure', 0)]:
            self.assertEqual(measure(flag, lambda: matrix.search_count(scope + [(flag, '=', True)]), 30), expected)
        self.assertEqual(measure('other_company', lambda: matrix.with_context(allowed_company_ids=self.b.ids).search_count(scope), 40), 0)
        counts = measure('matrix_project_counts', lambda: projects.with_user(self.viewer).read(
            ['outdated_count', 'missing_count', 'open_followup_count', 'overdue_receipt_count']), 100)
        self.assertTrue(all(c['missing_count'] == 190 for c in counts))
        self.assertFalse(measure('reconcile_40_drawings', lambda: matrix._reconcile_batch(drawings[40:80]), 2500))
        self.assertEqual(self.env[FOLLOW].search_count([('project_id', '=', projects[1].id),
            ('state', '=', 'open'), ('activity_id', '!=', False)]), 390)
        action = measure('preview_100', lambda: drawings[41:51].action_prepare_redistribution(), 900)
        self.assertEqual(self.model_as(WIZ).browse(action['res_id']).assignment_count, 100)
        # P5. Same fixture and rule-aware user, with a cold initial request.
        center = self.model_as('gt.drawing.dashboard')
        self.env.invalidate_all()
        overview = measure('dashboard_initial', lambda: center.dashboard({}), 1200)
        self.assertGreaterEqual(overview['counts']['positions'], 10000)
        selected = measure('dashboard_project', lambda: center.dashboard({'project': projects[0].id}), 250)
        self.assertEqual(selected['counts']['positions'], 200)
        wizard = self.model_as('gt.drawing.report.wizard').create(dict(company_id=self.a.id,
            project_ids=[Command.set(projects[0].ids)], report_type='matrix'))
        result = measure('matrix_report_200', wizard._document, 250)
        self.assertIn('200 positions', result['summary'])

        report['result'] = 'PASS'
        evidence = Path(__file__).resolve().parents[1] / '.test/release'
        if evidence.is_dir():
            (evidence / 'workload.json').write_text(json.dumps(report, indent=2), encoding='utf-8')



