"""Offline MIMIC-IV importer.

The fixture under tools/mimic_fixture is synthetic. It uses the public
column names and does not require a MIMIC credential. load_resources imports
windows by calling import_study on the written study folder.
"""

import csv
import gzip
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.conf import settings
from django.test import Client, SimpleTestCase, TestCase

import SEMRinterface.views as views
from SEMRinterface.mimic_import import (
    LB_TO_KG,
    MimicImportError,
    admission_age,
    dose_was_given,
    import_mimic,
    main,
    parse_dose,
    parse_mimic_time,
    round_measure,
    to_epoch_ms,
)
from SEMRinterface.models import (
    DEFAULT_HOUR_BAND_MS,
    DEFAULT_OPENING_ZOOM_MS,
    Assignment,
    Case,
    CaseStep,
)
from SEMRinterface.services import import_study, list_study_ids, read_chart_bundle

FIXTURE = Path(settings.BASE_DIR) / "tools" / "mimic_fixture"
RAW_NOTE = "Discharge <b>summary</b> & more"


def read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def numeric_ys(observations, key):
    return [point[1] for point in observations[key]["numeric_lab_data"][0]["data"]]


def numeric_xs(observations, key):
    return [point[0] for point in observations[key]["numeric_lab_data"][0]["data"]]


def med_points(medications, key):
    return medications[key]["med_data"][0]["data"]


def ms(text):
    return to_epoch_ms(parse_mimic_time(text))


class MimicStudyTests(TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.output = self.root / "mimic_iv_study"
        self.summary = import_mimic(str(FIXTURE), str(self.output), user_id="mimicUser")
        import_study("mimic_iv_study", root=str(self.root), participant_password="secret")
        self.client = Client()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def case_json(self, stay_id, name):
        return read_json(self.output / "cases_all" / stay_id / name)

    def test_fixture_import_writes_one_folder_per_stay(self):
        self.assertEqual(self.summary["stay_ids"], ["300001", "300002", "300003", "300004"])
        self.assertEqual(self.summary["warnings"], [])
        self.assertTrue(self.summary["note_files"])
        folders = sorted(os.listdir(self.output / "cases_all"))
        self.assertEqual(folders, ["300001", "300002", "300003", "300004"])
        for stay_id in folders:
            for name in (
                "demographics.json",
                "observations.json",
                "medications.json",
                "note_panel_data.json",
            ):
                self.assertTrue((self.output / "cases_all" / stay_id / name).is_file())
        self.assertEqual((self.output / "stored_results.txt").read_text(encoding="utf-8"), "")
        self.assertIn("mimic_iv_study", list_study_ids(str(self.root)))

    def test_demographics_use_anchor_age_gender_and_admission_race(self):
        self.assertEqual(
            self.case_json("300001", "demographics.json"),
            {
                "id": 100001,
                "age": 64,
                "sex": "M",
                "race": "WHITE",
                "height": 177.8,
                "weight": 80.5,
                "bmi": 25.8,
            },
        )
        second = self.case_json("300002", "demographics.json")
        self.assertEqual(second["age"], 64)
        self.assertEqual(second["weight"], 81.6)
        self.assertEqual(round_measure(180 * LB_TO_KG), 81.6)
        self.assertEqual(
            self.case_json("300003", "demographics.json"),
            {
                "id": 100002,
                "age": 42,
                "sex": "F",
                "race": "BLACK/AFRICAN AMERICAN",
                "height": None,
                "weight": None,
                "bmi": None,
            },
        )
        capped = self.case_json("300004", "demographics.json")
        self.assertEqual(capped["id"], 100003)
        self.assertEqual(capped["age"], 91)
        self.assertEqual(capped["sex"], "M")
        self.assertEqual(capped["race"], "UNKNOWN")
        self.assertIsNone(capped["height"])
        for stay_id in ("300001", "300002", "300003", "300004"):
            demo = self.case_json(stay_id, "demographics.json")
            self.assertNotIn("name", demo)
            self.assertNotIn("ethnicity", demo)
            self.assertNotIn("gender", demo)

    def test_observations_prefer_labs_and_keep_numeric_or_discrete_series(self):
        first = self.case_json("300001", "observations.json")
        second = self.case_json("300002", "observations.json")
        self.assertEqual(
            set(first),
            {"220045", "223835", "223758", "50931", "50882", "50983"},
        )
        self.assertEqual(set(second), {"220045", "50983"})
        self.assertEqual(set(self.case_json("300003", "observations.json")), {"220045"})
        self.assertEqual(set(self.case_json("300004", "observations.json")), {"220045"})

        self.assertEqual(first["220045"]["numeric_lab_data"][0]["name"], "numeric_values")
        self.assertEqual(first["220045"]["discrete_lab_data"], [])
        self.assertEqual(numeric_ys(first, "220045"), [80, 96])
        self.assertEqual(numeric_xs(first, "220045")[0], ms("2180-01-01 11:00:00"))
        self.assertNotEqual(numeric_xs(first, "220045")[0], ms("2180-01-01 12:00:00"))
        self.assertEqual(first["220045"]["units"], "bpm")
        self.assertEqual(first["220045"]["y_axis_ranges"], [80, 96])
        self.assertEqual(first["220045"]["display_text"], "HR")

        self.assertEqual(numeric_ys(first, "223835"), [40])
        self.assertEqual(numeric_ys(first, "50931"), [110, 140])
        self.assertEqual(numeric_ys(first, "50882"), [22])
        self.assertEqual(numeric_ys(first, "50983"), [140])
        self.assertEqual(numeric_ys(second, "50983"), [132])
        self.assertEqual(numeric_ys(second, "220045"), [70])
        self.assertNotIn("220621", first)

        code = first["223758"]
        self.assertEqual(code["numeric_lab_data"], [])
        self.assertEqual(code["discrete_lab_data"][0]["name"], "discrete_values")
        self.assertEqual(code["discrete_nominal_to_yIndex"], ["Full Code", "DNR / DNI"])
        self.assertEqual([point[1] for point in code["discrete_lab_data"][0]["data"]], [0, 1])

        banned = {401, 999, 180, 77, 50, 99, 111, 7}
        for stay_id in ("300001", "300002", "300003", "300004"):
            observations = self.case_json(stay_id, "observations.json")
            for key, payload in observations.items():
                self.assertRegex(key, r"^[A-Za-z0-9_]+$")
                for series in payload["numeric_lab_data"]:
                    for point in series["data"]:
                        self.assertNotIn(point[1], banned)

        variables = read_json(self.output / "variable_details.json")
        layout = read_json(self.output / "data_layout.json")
        groups = set(layout["physio_panel_groups"] + layout["lab_panel_groups"])
        plotted = set(first) | set(second)
        plotted |= set(self.case_json("300003", "observations.json"))
        plotted |= set(self.case_json("300004", "observations.json"))
        self.assertEqual(variables["220045"]["display_group"], "Vitals")
        self.assertEqual(variables["223835"]["display_group"], "Ventilator")
        self.assertEqual(variables["50931"]["display_group"], "Basic_Chemistry")
        self.assertEqual(variables["220045"]["dflt_normal_ranges"], [60, 100])
        self.assertEqual(variables["50931"]["dflt_normal_ranges"], [70, 100])
        self.assertEqual(variables["223835"]["dflt_normal_ranges"], ["", ""])
        self.assertEqual(variables["220045"]["dflt_y_axis_ranges"], [70, 96])
        self.assertNotIn("220621", variables)
        for key, row in variables.items():
            self.assertIn(row["display_group"], groups)
            self.assertEqual(len(row["dflt_normal_ranges"]), 2)
            self.assertIn(key, plotted)

    def test_medications_are_dash_free_dose_points_with_a_winner(self):
        first = self.case_json("300001", "medications.json")
        second = self.case_json("300002", "medications.json")
        self.assertEqual(set(first), {"221906", "226361", "Vancomycin", "Aspirin", "Insulin"})
        self.assertEqual(set(second), {"Acetaminophen", "Ointment"})
        self.assertEqual(self.case_json("300003", "medications.json"), {})
        self.assertEqual(self.case_json("300004", "medications.json"), {})

        self.assertEqual(med_points(first, "221906"), [[ms("2180-01-01 18:00:00"), 0.1]])
        self.assertNotEqual(med_points(first, "221906")[0][0], ms("2180-01-01 18:30:00"))
        self.assertEqual(med_points(first, "226361"), [[ms("2180-01-02 09:00:00"), 500]])
        self.assertEqual(med_points(first, "Vancomycin"), [[ms("2180-01-01 20:00:00"), 1000]])
        self.assertNotEqual(med_points(first, "Vancomycin")[0][0], ms("2180-01-01 19:00:00"))
        self.assertEqual(med_points(first, "Aspirin"), [[ms("2180-01-02 08:00:00"), 81]])
        self.assertEqual(med_points(first, "Insulin"), [[ms("2180-01-02 09:30:00"), 5]])
        self.assertNotEqual(med_points(first, "Insulin")[0][0], ms("2180-01-02 10:00:00"))
        self.assertEqual(first["221906"]["med_data"][0]["name"], "medication_data")
        self.assertEqual(first["221906"]["display_text"], "Norepi")
        self.assertNotIn("100001-10", first)
        for key, payload in list(first.items()) + list(second.items()):
            self.assertRegex(key, r"^[A-Za-z0-9_]+$")
            self.assertNotIn("-", key)
            ys = [point[1] for point in payload["med_data"][0]["data"]]
            self.assertNotIn(1250, ys)
            self.assertNotIn(4, ys)

        catalog = read_json(self.output / "med_details.json")
        layout = read_json(self.output / "data_layout.json")
        self.assertEqual(catalog["221906"]["med_route"], "IV")
        self.assertEqual(catalog["221906"]["original_name"], "Norepinephrine")
        self.assertEqual(catalog["Vancomycin"]["med_route"], "IV")
        self.assertEqual(catalog["Aspirin"]["med_route"], "By_Mouth")
        self.assertEqual(catalog["Insulin"]["med_route"], "subQ")
        self.assertEqual(catalog["Ointment"]["med_route"], "Other_Route")
        for key, row in catalog.items():
            self.assertIn(row["med_route"], layout["med_panel_groups"])
            self.assertTrue(row["display_name"])

    def test_notes_are_an_object_of_discharge_and_radiology_only(self):
        first = self.case_json("300001", "note_panel_data.json")
        second = self.case_json("300002", "note_panel_data.json")
        third = self.case_json("300003", "note_panel_data.json")
        fourth = self.case_json("300004", "note_panel_data.json")
        layout = read_json(self.output / "data_layout.json")
        for notes in (first, second, third, fourth):
            self.assertIsInstance(notes, dict)
            self.assertNotIsInstance(notes, list)
            for group in notes:
                self.assertIn(group, layout["note_panel_groups"])

        self.assertEqual(list(first), ["RAD"])
        report = first["RAD"][0]
        self.assertEqual(report["type"], "RR")
        self.assertEqual(report["upk"], 0)
        self.assertEqual(report["date"], "01/01/2180")
        self.assertEqual(report["js_time"], ms("2180-01-01 21:00:00"))
        self.assertIn("Chest radiograph", report["text"])
        self.assertNotIn("Old film", json.dumps(first))

        self.assertEqual(list(second), ["Discharge"])
        discharge = second["Discharge"][0]
        self.assertEqual(discharge["type"], "Discharge summary")
        self.assertEqual(discharge["date"], "01/05/2180")
        self.assertEqual(discharge["js_time"], ms("2180-01-05 12:00:00"))
        self.assertEqual(discharge["upk"], 0)
        self.assertEqual(discharge["text"], html.escape(RAW_NOTE, quote=True))
        self.assertIn("&lt;b&gt;", discharge["text"])
        self.assertIn("&amp;", discharge["text"])
        self.assertNotIn("<", discharge["text"])

        self.assertEqual(third["RAD"][0]["type"], "AR")
        self.assertEqual(third["RAD"][0]["text"], "Ankle film")
        self.assertEqual(fourth, {})
        for notes in (first, second, third, fourth):
            self.assertNotIn("ignore-this-comment", json.dumps(notes))
            self.assertNotIn("Old film", json.dumps(notes))

    def test_windows_and_assignment_import_into_sqlite(self):
        details = read_json(self.output / "case_details.json")
        first = details["300001"]
        self.assertEqual(first[0]["instruction_set"], "familiar")
        self.assertEqual(first[0]["check_boxes"], 0)
        self.assertEqual(first[0]["min_t"], ms("2180-01-01 10:00:00"))
        self.assertEqual(first[0]["max_t"], ms("2180-01-03 10:00:00"))
        self.assertEqual(first[1]["instruction_set"], "select")
        self.assertEqual(first[1]["check_boxes"], 1)
        self.assertEqual(first[1]["max_t"], first[0]["max_t"])

        second = details["300002"]
        self.assertEqual(second[0]["max_t"], ms("2180-01-04 20:00:00"))
        self.assertEqual(second[1]["max_t"], ms("2180-01-05 12:00:00"))
        self.assertGreater(second[1]["max_t"], second[0]["max_t"])
        discharge = self.case_json("300002", "note_panel_data.json")["Discharge"][0]
        self.assertEqual(discharge["js_time"], second[1]["max_t"])
        self.assertGreater(discharge["js_time"], second[0]["max_t"])
        self.assertEqual(details["300003"][1]["max_t"], ms("2172-06-16 09:00:00"))

        users = read_json(self.output / "user_details.json")
        self.assertEqual(
            users,
            {
                "mimicUser": {
                    "last_accessed": None,
                    "cases_assigned": ["300001", "300002", "300003", "300004"],
                    "cases_completed": [],
                }
            },
        )

        case = Case.objects.get(study__study_id="mimic_iv_study", case_id="300002")
        steps = list(case.steps.all())
        self.assertEqual([step.kind for step in steps], ["familiar", "select"])
        self.assertEqual(steps[0].min_t, second[0]["min_t"])
        self.assertEqual(steps[0].max_t, second[0]["max_t"])
        self.assertEqual(steps[1].max_t, second[1]["max_t"])
        self.assertEqual(steps[0].opening_zoom_ms, DEFAULT_OPENING_ZOOM_MS)
        self.assertEqual(steps[0].hour_band_ms, DEFAULT_HOUR_BAND_MS)
        self.assertTrue(case.is_assignable)
        self.assertEqual(Case.objects.filter(study__study_id="mimic_iv_study").count(), 4)
        self.assertEqual(
            CaseStep.objects.filter(case__study__study_id="mimic_iv_study").count(),
            8,
        )

        user = case.study.user_set.get(user_id="mimicUser")
        self.assertEqual(user.username, "mimic_iv_study:mimicUser")
        self.assertTrue(user.check_password("secret"))
        assigned = list(
            Assignment.objects.filter(user=user)
            .order_by("case__case_id")
            .values_list("case__case_id", flat=True)
        )
        self.assertEqual(assigned, ["300001", "300002", "300003", "300004"])

        import_study("mimic_iv_study", root=str(self.root), participant_password="secret")
        self.assertEqual(
            CaseStep.objects.filter(case__study__study_id="mimic_iv_study").count(),
            8,
        )

        bundle = read_chart_bundle("mimic_iv_study", "300001", root=str(self.root))
        self.assertEqual(bundle["demographics"]["age"], 64)
        self.assertIn("220045", bundle["observations"])
        self.assertIsInstance(bundle["notes"], dict)

    def test_viewer_renders_imported_stay_on_the_existing_shell(self):
        original = views.dir_resources
        views.dir_resources = str(self.root)
        self.client.login(username="mimic_iv_study:mimicUser", password="secret")
        try:
            familiar = self.client.get("/SEMRinterface/mimic_iv_study/mimicUser/300001/")
            select = self.client.get("/SEMRinterface/mimic_iv_study/mimicUser/300001/1/")
            discharge = self.client.get("/SEMRinterface/mimic_iv_study/mimicUser/300002/")
            capped = self.client.get("/SEMRinterface/mimic_iv_study/mimicUser/300004/")
            offset = self.client.get("/SEMRinterface/mimic_iv_study/mimicUser/300003/")
        finally:
            views.dir_resources = original

        self.assertEqual(familiar.status_code, 200)
        self.assertContains(familiar, "age: 64")
        self.assertContains(familiar, "sex: M")
        self.assertContains(familiar, "race: WHITE")
        self.assertContains(familiar, "id: 100001")
        self.assertContains(familiar, "numeric_values")
        self.assertContains(familiar, "220045")
        self.assertContains(familiar, "col-lg-3")
        self.assertContains(familiar, "col-lg-6")
        self.assertContains(familiar, "col-lg-4")
        self.assertContains(familiar, "add_observation_chart")
        self.assertContains(
            familiar,
            "Please use the available information to become familiar with this patient.",
        )
        self.assertContains(familiar, '<li class="nav-track" id="RADtab">')
        self.assertContains(familiar, '<li class="nav-track disabled" id="Progress_Notetab">')
        self.assertContains(familiar, '<li class="nav-track disabled" id="Dischargetab">')
        self.assertNotContains(familiar, "create_selection_screen")
        self.assertNotContains(familiar, "999")

        self.assertEqual(select.status_code, 200)
        self.assertContains(select, "create_selection_screen")
        self.assertContains(
            select,
            "Please select the information you used when preparing to present this case.",
        )

        self.assertEqual(discharge.status_code, 200)
        self.assertContains(discharge, "&lt;b&gt;")
        self.assertContains(discharge, "Discharge summary")
        self.assertNotContains(discharge, "&amp;lt;")
        self.assertNotContains(discharge, "<b>summary</b>")
        self.assertContains(discharge, '<li class="nav-track" id="Dischargetab">')

        self.assertEqual(offset.status_code, 200)
        self.assertContains(offset, "age: 42")
        self.assertContains(offset, "sex: F")
        self.assertContains(offset, "BLACK/AFRICAN AMERICAN")

        self.assertEqual(capped.status_code, 200)
        self.assertContains(capped, "age: 91")
        self.assertContains(capped, "race: UNKNOWN")


class MimicImportVariantTests(SimpleTestCase):
    def test_missing_note_module_writes_empty_object(self):
        source = Path(tempfile.mkdtemp())
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, source, True)
        self.addCleanup(shutil.rmtree, root, True)
        shutil.copytree(FIXTURE, source, dirs_exist_ok=True)
        shutil.rmtree(source / "note")
        output = root / "mimic_iv_study"
        summary = import_mimic(str(source), str(output))
        self.assertFalse(summary["note_files"])
        for stay_id in summary["stay_ids"]:
            notes = read_json(output / "cases_all" / stay_id / "note_panel_data.json")
            self.assertEqual(notes, {})
            self.assertIsInstance(notes, dict)

    def test_gzipped_tables_import(self):
        source = Path(tempfile.mkdtemp())
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, source, True)
        self.addCleanup(shutil.rmtree, root, True)
        shutil.copytree(FIXTURE, source, dirs_exist_ok=True)
        patients = source / "hosp" / "patients.csv"
        with open(patients, "rb") as handle:
            payload = handle.read()
        with gzip.open(str(patients) + ".gz", "wb") as handle:
            handle.write(payload)
        patients.unlink()
        output = root / "mimic_iv_study"
        import_mimic(str(source), str(output))
        demo = read_json(output / "cases_all" / "300003" / "demographics.json")
        self.assertEqual(demo["age"], 42)
        self.assertEqual(demo["sex"], "F")

    def test_stay_id_limit_writes_only_that_case(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        output = root / "mimic_iv_study"
        summary = import_mimic(str(FIXTURE), str(output), stay_ids=["300004"])
        self.assertEqual(summary["stay_ids"], ["300004"])
        self.assertEqual(os.listdir(output / "cases_all"), ["300004"])
        users = read_json(output / "user_details.json")
        self.assertEqual(users["mimicUser"]["cases_assigned"], ["300004"])
        self.assertEqual(read_json(output / "cases_all" / "300004" / "demographics.json")["age"], 91)

    def test_minimal_extract_omits_unmeasured_title_bar_fields(self):
        source = Path(tempfile.mkdtemp())
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, source, True)
        self.addCleanup(shutil.rmtree, root, True)
        hosp = source / "hosp"
        icu = source / "icu"
        hosp.mkdir()
        icu.mkdir()
        _write_csv(
            hosp / "patients.csv",
            ["subject_id", "gender", "anchor_age", "anchor_year", "anchor_year_group", "dod"],
            [{"subject_id": "7", "gender": "F", "anchor_age": "50", "anchor_year": "2180"}],
        )
        _write_csv(
            hosp / "admissions.csv",
            ["subject_id", "hadm_id", "admittime", "dischtime", "race"],
            [{
                "subject_id": "7",
                "hadm_id": "8",
                "admittime": "2180-02-01 00:00:00",
                "dischtime": "2180-02-02 00:00:00",
                "race": "ASIAN",
            }],
        )
        _write_csv(
            icu / "icustays.csv",
            ["subject_id", "hadm_id", "stay_id", "intime", "outtime", "los"],
            [{
                "subject_id": "7",
                "hadm_id": "8",
                "stay_id": "9",
                "intime": "2180-02-01 01:00:00",
                "outtime": "2180-02-01 12:00:00",
                "los": "0.5",
            }],
        )
        output = root / "plain_study"
        import_mimic(str(source), str(output), user_id="plainUser")
        layout = read_json(output / "data_layout.json")
        self.assertEqual(layout["title_bar"], ["id", "age", "sex", "race"])
        demo = read_json(output / "cases_all" / "9" / "demographics.json")
        self.assertEqual(demo, {"id": 7, "age": 50, "sex": "F", "race": "ASIAN"})
        self.assertEqual(read_json(output / "cases_all" / "9" / "observations.json"), {})
        self.assertEqual(read_json(output / "cases_all" / "9" / "note_panel_data.json"), {})
        self.assertEqual(
            read_json(output / "case_details.json")["9"][0]["instruction_set"],
            "familiar",
        )

    def test_rejects_bad_user_output_name_and_missing_extract(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        with self.assertRaises(MimicImportError):
            import_mimic(str(FIXTURE), str(root / "not_a_folder"))
        with self.assertRaises(MimicImportError):
            import_mimic(str(FIXTURE), str(root / "mimic_iv_study"), user_id="bad-id")
        with self.assertRaises(MimicImportError):
            import_mimic(str(root / "empty"), str(root / "mimic_iv_study"))
        self.assertEqual(
            main(["--mimic-dir", str(FIXTURE), "--output", str(root / "mimic_iv_study"), "--user-id", "bad-id"]),
            1,
        )

    def test_command_line_writes_the_study(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        output = root / "mimic_iv_study"
        script = Path(settings.BASE_DIR) / "tools" / "import_mimic.py"
        completed = subprocess.run(
            [
                sys.executable,
                str(script),
                "--mimic-dir",
                str(FIXTURE),
                "--output",
                str(output),
                "--user-id",
                "mimicUser",
                "--stay-id",
                "300001",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Wrote 1 stays", completed.stdout)
        demo = read_json(output / "cases_all" / "300001" / "demographics.json")
        self.assertEqual(demo["age"], 64)
        self.assertEqual(os.listdir(output / "cases_all"), ["300001"])


class MimicMappingUnitTests(SimpleTestCase):
    def test_age_adds_years_after_anchor_year_and_caps_over_89(self):
        self.assertEqual(admission_age(64, 2180, parse_mimic_time("2180-01-01 08:00:00")), 64)
        self.assertEqual(admission_age(40, 2170, parse_mimic_time("2172-06-15 09:00:00")), 42)
        self.assertEqual(admission_age(91, 2130, parse_mimic_time("2131-03-01 00:00:00")), 91)
        self.assertEqual(admission_age(89, 2130, parse_mimic_time("2130-01-01 00:00:00")), 89)
        self.assertEqual(admission_age(89, 2130, parse_mimic_time("2131-01-01 00:00:00")), 91)

    def test_dose_strings_and_given_events(self):
        self.assertEqual(parse_dose("1,000 mg"), 1000)
        self.assertEqual(parse_dose("0.1"), 0.1)
        self.assertIsNone(parse_dose("See instructions"))
        self.assertIsNone(parse_dose(""))
        self.assertTrue(dose_was_given("Administered"))
        self.assertFalse(dose_was_given("Not Given"))
        self.assertTrue(dose_was_given("Confirmed"))
        self.assertFalse(dose_was_given("Not Confirmed"))
        self.assertFalse(dose_was_given("Delayed"))

    def test_naive_timestamps_are_chicago_epoch_milliseconds(self):
        winter = datetime(2180, 1, 1, 10, 0, tzinfo=timezone(timedelta(hours=-6)))
        summer = datetime(2172, 6, 15, 12, 0, tzinfo=timezone(timedelta(hours=-5)))
        self.assertEqual(ms("2180-01-01 10:00:00"), int(winter.timestamp() * 1000))
        self.assertEqual(ms("2172-06-15 12:00:00"), int(summer.timestamp() * 1000))
        self.assertNotEqual(ms("2180-01-01 10:00:00"), ms("2180-01-01 16:00:00"))

    def test_fixture_headers_use_public_column_names(self):
        expected = {
            "hosp/patients.csv": ["subject_id", "gender", "anchor_age", "anchor_year", "anchor_year_group", "dod"],
            "hosp/admissions.csv": ["subject_id", "hadm_id", "admittime", "dischtime", "race"],
            "hosp/d_labitems.csv": ["itemid", "label", "fluid", "category"],
            "hosp/labevents.csv": [
                "labevent_id", "subject_id", "hadm_id", "specimen_id", "itemid",
                "charttime", "storetime", "value", "valuenum", "valueuom",
                "ref_range_lower", "ref_range_upper", "flag", "priority", "comments",
            ],
            "hosp/prescriptions.csv": [
                "subject_id", "hadm_id", "pharmacy_id", "starttime", "stoptime",
                "drug", "dose_val_rx", "dose_unit_rx", "route",
            ],
            "hosp/emar.csv": ["subject_id", "hadm_id", "emar_id", "emar_seq", "charttime", "medication", "event_txt"],
            "hosp/emar_detail.csv": [
                "emar_id", "parent_field_ordinal", "dose_due", "dose_given", "dose_given_unit", "route",
            ],
            "hosp/omr.csv": ["subject_id", "chartdate", "seq_num", "result_name", "result_value"],
            "icu/icustays.csv": ["subject_id", "hadm_id", "stay_id", "first_careunit", "last_careunit", "intime", "outtime", "los"],
            "icu/d_items.csv": [
                "itemid", "label", "abbreviation", "linksto", "category", "unitname",
                "param_type", "lownormalvalue", "highnormalvalue",
            ],
            "icu/chartevents.csv": [
                "subject_id", "hadm_id", "stay_id", "caregiver_id", "charttime", "storetime",
                "itemid", "value", "valuenum", "valueuom", "warning",
            ],
            "icu/inputevents.csv": [
                "stay_id", "starttime", "endtime", "itemid", "amount", "amountuom",
                "rate", "rateuom", "ordercategoryname", "patientweight",
            ],
            "note/discharge.csv": ["note_id", "subject_id", "hadm_id", "note_type", "note_seq", "charttime", "storetime", "text"],
            "note/radiology.csv": ["note_id", "subject_id", "hadm_id", "note_type", "note_seq", "charttime", "storetime", "text"],
        }
        for relative, columns in expected.items():
            with open(FIXTURE / relative, encoding="utf-8", newline="") as handle:
                header = next(csv.reader(handle))
            missing = [column for column in columns if column not in header]
            self.assertEqual(missing, [], relative)


def _write_csv(path, fields, rows):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fields})
