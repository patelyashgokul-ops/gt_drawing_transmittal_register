"""Independent committed transactions, exclusively on disposable DTR databases."""
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from psycopg2.errors import SerializationFailure
from odoo import api, Command, SUPERUSER_ID
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from .common import PDF, PREFIX


@tagged('post_install', '-at_install')
class TestDrawingConcurrency(TransactionCase):
    def test_t39_concurrent_publication_and_allocation(self):
        if not self.cr.dbname.startswith('gt_dtr_p1_'):
            self.skipTest('Independent committed fixtures require a dedicated gt_dtr_p1_* database.')
        registry = self.env.registry
        token = uuid.uuid4().hex
        with registry.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            company = env['res.company'].create({'name': 'DTR concurrent ' + token})
            user = env['res.users'].with_context(no_reset_password=True).create({'name': 'Concurrency manager',
                'login': 'dtr_concurrent_' + token, 'company_id': company.id, 'company_ids': [Command.set(company.ids)],
                'group_ids': [Command.set([env.ref(PREFIX + 'group_drawing_manager').id])]})
            project = env['project.project'].create({'name': 'Concurrency project', 'company_id': company.id, 'user_id': user.id})
            uid, cid = user.id, company.id
            userenv = api.Environment(cr, uid, {'allowed_company_ids': [cid]})
            drawing = userenv['gt.drawing.register'].create({'name': 'Concurrent drawing', 'drawing_number': token,
                'project_id': project.id, 'company_id': cid})
            ids = []
            for code in ('A', 'B'):
                revision = userenv['gt.drawing.revision'].create({'drawing_id': drawing.id, 'revision_code': code,
                    'file_data': PDF, 'file_name': 'concurrency.pdf'})
                revision.action_submit()
                revision.action_approve()
                ids.append(revision.id)
            drawing_id = drawing.id
            cr.commit()

        barrier = threading.Barrier(2)
        def publish(revision_id):
            barrier.wait(timeout=30)
            for attempt in range(6):
                try:
                    with registry.cursor() as cr:
                        env = api.Environment(cr, uid, {'allowed_company_ids': [cid]})
                        try:
                            env['gt.drawing.revision'].browse(revision_id).action_publish()
                            cr.commit()
                            return 'published'
                        except ValidationError:
                            cr.rollback()
                            return 'older rejected'
                except SerializationFailure:
                    if attempt == 5:
                        raise
                    time.sleep(0.02)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(publish, ids))
        self.assertIn('published', outcomes)
        with registry.cursor() as cr:
            env = api.Environment(cr, uid, {'allowed_company_ids': [cid]})
            drawing = env['gt.drawing.register'].browse(drawing_id)
            self.assertEqual(drawing.current_revision_id.id, ids[1])
            self.assertEqual(env['gt.drawing.revision'].search_count([('drawing_id', '=', drawing_id), ('state', '=', 'published')]), 1)
            self.assertEqual(len(drawing.revision_ids), 2)

        barrier = threading.Barrier(2)
        def allocate(code):
            barrier.wait(timeout=30)
            for attempt in range(6):
                try:
                    with registry.cursor() as cr:
                        env = api.Environment(cr, uid, {'allowed_company_ids': [cid]})
                        revision = env['gt.drawing.revision'].create({'drawing_id': drawing_id, 'revision_code': code})
                        sequence = revision.revision_sequence
                        cr.commit()
                        return sequence
                except SerializationFailure:
                    if attempt == 5:
                        raise
                    time.sleep(0.02)
        with ThreadPoolExecutor(max_workers=2) as pool:
            sequences = list(pool.map(allocate, ('C', 'D')))
        self.assertEqual(sorted(sequences), [3, 4])
