"""Real independent transactions; committed fixtures only in disposable databases."""
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from psycopg2 import IntegrityError
from psycopg2.errors import SerializationFailure
from odoo import api, Command, SUPERUSER_ID
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from .common import PDF, PREFIX


@tagged('post_install', '-at_install')
class TestTransmittalConcurrency(TransactionCase):
    def fixture(self, count=1):
        if not self.cr.dbname.startswith('gt_dtr_p1_'):
            self.skipTest('Committed concurrency fixtures require a disposable gt_dtr_p1_* database.')
        token = uuid.uuid4().hex
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            company = env['res.company'].create({'name': 'Phase2 race ' + token})
            user = env['res.users'].with_context(no_reset_password=True).create({'name': 'Issue race manager',
                'login': token, 'company_id': company.id, 'company_ids': [Command.set(company.ids)],
                'group_ids': [Command.set([env.ref(PREFIX + 'group_drawing_manager').id])]})
            project = env['project.project'].create({'name': 'Issue race project', 'company_id': company.id, 'user_id': user.id})
            env = api.Environment(cr, user.id, {'allowed_company_ids': company.ids})
            drawing = env['gt.drawing.register'].create({'name': 'Concurrent drawing', 'drawing_number': token,
                'project_id': project.id, 'company_id': company.id})
            revisions = []
            for code in ('A', 'B'):
                revision = env['gt.drawing.revision'].create({'drawing_id': drawing.id, 'revision_code': code,
                    'file_data': PDF, 'file_name': 'race.pdf'})
                revision.action_submit()
                revision.action_approve()
                if code == 'A':
                    revision.action_publish()
                revisions.append(revision.id)
            partner = env['res.partner'].sudo().create({'name': 'Race recipient'})
            env['gt.drawing.distribution'].create({'company_id': company.id, 'project_id': project.id, 'partner_id': partner.id})
            ids = []
            for index in range(count):
                record = env['gt.drawing.transmittal'].create({'company_id': company.id, 'project_id': project.id,
                    'subject': 'Concurrent formal issue', 'line_ids': [Command.create({'drawing_id': drawing.id, 'revision_id': revisions[0]})]})
                record.action_prepare_recipients()
                record.action_review_revisions()
                ids.append(record.id)
            result = {'uid': user.id, 'company': company.id, 'drawing': drawing.id, 'old': revisions[0], 'new': revisions[1], 'ids': ids}
            cr.commit()
            return result

    def race(self, fixture, jobs):
        barrier = threading.Barrier(len(jobs))
        def run(job):
            barrier.wait(timeout=30)
            for attempt in range(8):
                try:
                    with self.env.registry.cursor() as cr:
                        env = api.Environment(cr, fixture['uid'], {'allowed_company_ids': [fixture['company']]})
                        try:
                            result = job(env)
                            cr.commit()
                            return result
                        except (ValidationError, IntegrityError) as exc:
                            cr.rollback()
                            return type(exc).__name__
                except SerializationFailure:
                    if attempt == 7:
                        raise
                    time.sleep(0.02)
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            return list(pool.map(run, jobs))

    def test_p6_duplicate_drawing_and_revision(self):
        fixture = self.fixture()

        def drawing(env):
            register = env['gt.drawing.register']
            project = register.browse(fixture['drawing']).project_id
            return register.create(dict(name='Foundation', drawing_number='TWIN',
                                        project_id=project.id, company_id=fixture['company'])).id

        def revision(env):
            return env['gt.drawing.revision'].create(dict(
                drawing_id=fixture['drawing'], revision_code='TWIN')).id

        for job in (drawing, revision):
            results = self.race(fixture, [job, job])
            self.assertEqual(sum(isinstance(r, int) for r in results), 1, results)
            self.assertTrue({'UniqueViolation', 'ValidationError'} & set(results), results)
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, fixture['uid'], {'allowed_company_ids': [fixture['company']]})
            self.assertEqual(env['gt.drawing.register'].search_count([('drawing_number', '=', 'TWIN')]), 1)
            self.assertEqual(env['gt.drawing.revision'].search_count([('revision_code', '=', 'TWIN')]), 1)

    def test_t273_concurrent_numbering(self):
        fixture = self.fixture(2)
        def issue(record_id):
            def job(env):
                record = env['gt.drawing.transmittal'].browse(record_id)
                record.action_issue()
                return record.name
            return job
        outcomes = self.race(fixture, [issue(record_id) for record_id in fixture['ids']])
        self.assertTrue(all(name.startswith('TRN/') for name in outcomes), outcomes)
        self.assertEqual(len(set(outcomes)), 2)

    def test_t274_concurrent_same_issue(self):
        fixture = self.fixture()
        def issue(env):
            record = env['gt.drawing.transmittal'].browse(fixture['ids'][0])
            record.action_issue()
            return record.name, record.assignment_count
        outcomes = self.race(fixture, [issue, issue])
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertTrue(outcomes[0][0].startswith('TRN/'))
        self.assertEqual(outcomes[0][1], 1)

    def test_t275_concurrent_publication_issuance(self):
        fixture = self.fixture()
        def publish(env):
            env['gt.drawing.revision'].browse(fixture['new']).action_publish()
            return 'published'
        def issue(env):
            env['gt.drawing.transmittal'].browse(fixture['ids'][0]).action_issue()
            return 'issued'
        outcomes = self.race(fixture, [publish, issue])
        self.assertEqual(outcomes[0], 'published')
        self.assertIn(outcomes[1], ('issued', 'ValidationError'))
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, fixture['uid'], {'allowed_company_ids': [fixture['company']]})
            record = env['gt.drawing.transmittal'].browse(fixture['ids'][0])
            self.assertEqual(record.line_ids.revision_id.id, fixture['old'])
            self.assertEqual(record.line_ids.revision_id.state, 'superseded')
            self.assertEqual(record.state, 'issued' if outcomes[1] == 'issued' else 'draft')
            if record.state == 'issued':
                self.assertTrue(record.line_ids.file_checksum_snapshot)
            else:
                self.assertFalse(record.line_ids.file_checksum_snapshot)

    def test_t278_concurrent_assignment_duplicate(self):
        fixture = self.fixture()
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, fixture['uid'], {'allowed_company_ids': [fixture['company']]})
            record = env['gt.drawing.transmittal'].browse(fixture['ids'][0])
            fixture['line'] = record.line_ids.id
            fixture['recipient'] = record.recipient_ids.id
            record.assignment_ids.unlink()
            cr.commit()
        def assign(env):
            env['gt.drawing.transmittal.assignment'].create({'transmittal_id': fixture['ids'][0],
                'transmittal_line_id': fixture['line'], 'transmittal_recipient_id': fixture['recipient']})
            return 'created'
        outcomes = self.race(fixture, [assign, assign])
        self.assertEqual(outcomes.count('created'), 1, outcomes)
        self.assertEqual(outcomes.count('UniqueViolation'), 1, outcomes)
