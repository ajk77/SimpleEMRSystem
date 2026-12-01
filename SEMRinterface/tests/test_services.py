"""Tests for the hybrid data-access module.

Chart JSON is read from disk. Users, assignments, steps, and selections
come from SQLite after import.
"""

import json
import os
import shutil
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import TestCase

from SEMRinterface.models import Assignment, Case, CaseStep, Selection, Study
from SEMRinterface.services import (
    export_selections_jsonl,
    import_study,
    list_study_ids,
    load_json,
    read_chart_bundle,
    step_windows,
)


class TestJSONUtilities(TestCase):
    def setUp(self):
        self.temp_file = tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.json')
        self.temp_file.close()
        self.test_data = {"key": "value", "number": 42}

    def tearDown(self):
        if os.path.exists(self.temp_file.name):
            os.unlink(self.temp_file.name)

    def test_load_json_success(self):
        with open(self.temp_file.name, 'w') as handle:
            json.dump(self.test_data, handle)
        self.assertEqual(load_json(self.temp_file.name), self.test_data)

    def test_load_json_file_not_found(self):
        self.assertIsNone(load_json("nonexistent.json"))

    def test_load_json_invalid_json(self):
        with open(self.temp_file.name, 'w') as handle:
            handle.write("invalid json")
        self.assertIsNone(load_json(self.temp_file.name))


class TestImportAndChartFiles(TestCase):
    def test_list_study_ids_keeps_only_study_folders(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, 'demo_study'))
        os.makedirs(os.path.join(root, 'notes'))
        self.assertEqual(list_study_ids(root), ['demo_study'])

    def test_demo_import_steps_assignments_and_results(self):
        root = Path(settings.BASE_DIR) / 'resources'
        import_study('demo_study', root=str(root), participant_password='secret')

        study = Study.objects.get(study_id='demo_study')
        self.assertEqual(study.cases.count(), 3)
        case = Case.objects.get(study=study, case_id='10000101')
        steps = list(case.steps.all())
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0].kind, 'familiar')
        self.assertEqual(steps[1].kind, 'select')
        self.assertEqual(steps[0].min_t, 1352687400000)
        self.assertEqual(steps[1].max_t - steps[0].max_t, 86400000)
        self.assertEqual(steps[0].opening_zoom_ms, 216000000)
        self.assertEqual(steps[0].hour_band_ms, 86400000)
        self.assertEqual(steps[1].opening_zoom_ms, 216000000)
        self.assertEqual(steps[1].hour_band_ms, 86400000)

        user = study.user_set.get(user_id='testUser1')
        self.assertEqual(user.username, 'demo_study:testUser1')
        self.assertTrue(user.check_password('secret'))
        assigned = list(
            Assignment.objects.filter(user=user).order_by('id').values_list('case__case_id', flat=True)
        )
        self.assertEqual(assigned, ['10000101', '10000102', '10000103'])

        rows = list(Selection.objects.filter(study=study).order_by('id'))
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row.time_step == 1 for row in rows))
        bun = next(row for row in rows if 'rowBUN' in row.selected_ids)
        self.assertEqual(bun.case_id, '10000101')
        self.assertEqual(bun.user_id, 'testUser1')

        windows = step_windows('demo_study', '10000101')
        self.assertEqual(windows[1]['instruction_set'], 'select')
        self.assertEqual(windows[1]['check_boxes'], 1)
        self.assertEqual(windows[0]['check_boxes'], 0)
        self.assertIn('opening_zoom_ms', windows[0])
        self.assertIn('hour_band_ms', windows[0])

        bundle = read_chart_bundle('demo_study', '10000101', root=str(root))
        self.assertEqual(bundle['demographics']['age'], 64)
        self.assertIn('BUN', bundle['observations'])

        exported = export_selections_jsonl(study).splitlines()
        self.assertEqual(len(exported), 5)
        record = json.loads(exported[2])
        self.assertEqual(set(record), {'user_id', 'case_id', 'time_step', 'selected_ids'})
        self.assertEqual(record['time_step'], 1)

    def test_synthea_catalog_includes_folders_without_steps(self):
        root = Path(settings.BASE_DIR) / 'resources'
        import_study('synthea_study', root=str(root))
        study = Study.objects.get(study_id='synthea_study')
        self.assertEqual(study.cases.count(), 9)
        with_steps = sum(1 for case in study.cases.all() if case.steps.exists())
        self.assertEqual(with_steps, 3)
        empty_count = sum(1 for case in study.cases.all() if not case.steps.exists())
        self.assertEqual(empty_count, 6)
        self.assertFalse(CaseStep.objects.filter(case__study=study, case__case_id='0d1b9031-9cf6-4373-b340-47c05e3a368e').exists())

    def test_second_import_does_not_duplicate_results(self):
        root = Path(settings.BASE_DIR) / 'resources'
        import_study('demo_study', root=str(root))
        import_study('demo_study', root=str(root))
        self.assertEqual(Selection.objects.filter(study__study_id='demo_study').count(), 5)
        self.assertEqual(CaseStep.objects.filter(case__case_id='10000101').count(), 2)

    def test_same_user_id_in_two_studies(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        for study_id in ('one_study', 'two_study'):
            study_dir = Path(root) / study_id
            (study_dir / 'cases_all' / 'caseA').mkdir(parents=True)
            (study_dir / 'user_details.json').write_text(json.dumps({
                'shared': {'cases_assigned': ['caseA'], 'cases_completed': [], 'last_accessed': None},
            }))
            (study_dir / 'case_details.json').write_text(json.dumps({
                'caseA': [{
                    'min_t': 1, 'max_t': 2, 'check_boxes': 0, 'instruction_set': 'familiar',
                }],
            }))
            import_study(study_id, root=root, participant_password='pw')
        users = list(Study.objects.get(study_id='one_study').user_set.all())
        self.assertEqual(users[0].user_id, 'shared')
        other = Study.objects.get(study_id='two_study').user_set.get()
        self.assertEqual(other.user_id, 'shared')
        self.assertNotEqual(users[0].username, other.username)
