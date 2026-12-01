"""Characterization tests for the research file-backed study/user/case flow.

Maps to docs/FUNCTIONALITY.md. Uses a temp copy of demo_study so tests never
write the committed resources/ tree. views.py binds dir_resources at import;
setUp patches SEMRinterface.views.dir_resources to that temp directory.
"""

import importlib.util
import json
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import Client, TestCase

import SEMRinterface.views as views
from SEMRinterface.models import Assignment, Case, CaseStep, Selection, User
from SEMRinterface.services import import_study

FAMILIAR_COPY = (
    "Please use the available information to become familiar with this patient."
)
SELECT_COPY = (
    "Please select the information you used when preparing to present this case."
)


class DemoStudyFlowTests(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        src = Path(settings.BASE_DIR) / "resources" / "demo_study"
        shutil.copytree(src, self.tmp / "demo_study")
        self._orig = views.dir_resources
        views.dir_resources = str(self.tmp)
        import_study(
            "demo_study",
            root=str(self.tmp),
            participant_password="participant-secret",
        )
        self.client = Client(enforce_csrf_checks=True)
        self.client.login(username="demo_study:testUser1", password="participant-secret")
        self.case_list = "/SEMRinterface/demo_study/testUser1/"
        self._runtime_file = self.tmp / "semr_runtime.json"
        self._runtime_patcher = patch(
            "SEMRinterface.lab_settings.runtime_path",
            return_value=str(self._runtime_file),
        )
        self._runtime_patcher.start()
        self._real_results = (
            Path(settings.BASE_DIR) / "resources" / "demo_study" / "stored_results.txt"
        ).read_text()
        self._real_users = (
            Path(settings.BASE_DIR) / "resources" / "demo_study" / "user_details.json"
        ).read_text()

    def tearDown(self):
        self._runtime_patcher.stop()
        views.dir_resources = self._orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _obs_code(self):
        obs_path = self.tmp / "demo_study" / "cases_all" / "10000101" / "observations.json"
        keys = json.loads(obs_path.read_text())
        return "BUN" if "BUN" in keys else next(iter(keys))

    def _assert_committed_study_untouched(self):
        real = Path(settings.BASE_DIR) / "resources" / "demo_study"
        self.assertEqual((real / "stored_results.txt").read_text(), self._real_results)
        self.assertEqual((real / "user_details.json").read_text(), self._real_users)

    def test_eye_tracking_mode_defaults_off(self):
        self.assertFalse(settings.SEMR_EYE_TRACKING_MODE)

    def test_case_list_shows_unchecked_eye_tracking_toggle(self):
        response = self.client.get(self.case_list)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Lab settings")
        html = response.content.decode()
        self.assertIn('id="eye_tracking_mode"', html)
        self.assertNotIn(
            'id="eye_tracking_mode" value="1" checked',
            html,
        )

    def test_case_list_saves_eye_tracking_mode(self):
        response = self.client.get(self.case_list)
        self.assertEqual(response.status_code, 200)
        csrftoken = self.client.cookies["csrftoken"].value
        response = self.client.post(
            self.case_list,
            data={
                "csrfmiddlewaretoken": csrftoken,
                "eye_tracking_mode": "1",
                "save_settings": "1",
            },
        )
        self.assertRedirects(response, self.case_list)
        self.assertTrue(self.client.session["SEMR_EYE_TRACKING_MODE"])
        saved = json.loads(self._runtime_file.read_text())
        self.assertTrue(saved["SEMR_EYE_TRACKING_MODE"])

        follow = self.client.get(self.case_list)
        html = follow.content.decode()
        self.assertIn('id="eye_tracking_mode" value="1" checked', html)

        csrftoken = self.client.cookies["csrftoken"].value
        response = self.client.post(
            self.case_list,
            data={
                "csrfmiddlewaretoken": csrftoken,
                "save_settings": "1",
            },
        )
        self.assertRedirects(response, self.case_list)
        self.assertFalse(self.client.session["SEMR_EYE_TRACKING_MODE"])
        saved = json.loads(self._runtime_file.read_text())
        self.assertFalse(saved["SEMR_EYE_TRACKING_MODE"])

    def test_root_redirects_to_semrinterface(self):
        response = self.client.get("/")
        self.assertRedirects(
            response, "/SEMRinterface/", fetch_redirect_response=False
        )

    def test_open_picker_is_gone(self):
        self.client.logout()
        response = self.client.get("/SEMRinterface/")
        self.assertRedirects(response, "/SEMRinterface/login/")
        login_page = self.client.get("/SEMRinterface/login/")
        self.assertEqual(login_page.status_code, 200)
        html = login_page.content.decode()
        self.assertNotIn("/SEMRinterface/demo_study/", html)
        self.assertNotIn("jquery-3.6.4", html)
        self.assertNotIn("127.0.0.1", html)
        self.assertIn("<title>Participant login</title>", html)
        self.assertFalse(hasattr(settings, "SEMR_REQUIRE_LOGIN"))

    def test_signed_in_participant_lands_on_assigned_cases(self):
        response = self.client.get("/SEMRinterface/")
        self.assertRedirects(response, self.case_list)
        response = self.client.get("/SEMRinterface/demo_study/")
        self.assertRedirects(response, self.case_list)
        page = self.client.get(self.case_list)
        html = page.content.decode()
        self.assertIn("testUser1", html)
        self.assertNotIn("/SEMRinterface/demo_study/testUser2/", html)
        self.assertNotIn("jquery-3.6.4", html)

    def test_case_list_contains_assigned_10000101(self):
        response = self.client.get("/SEMRinterface/demo_study/testUser1/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "10000101")
        self.assertContains(response, 'id="select10000101"')
        html = response.content.decode()
        self.assertNotIn("127.0.0.1", html)
        self.assertIn("/SEMRinterface/demo_study/testUser1/10000101/", html)

    def test_picker_screens_have_no_f11_nag(self):
        self.client.logout()
        login = self.client.get("/SEMRinterface/login/")
        self.assertEqual(login.status_code, 200)
        self.client.login(username="demo_study:testUser1", password="participant-secret")
        cases = self.client.get(self.case_list)
        self.assertEqual(cases.status_code, 200)
        for response, title in (
            (login, "Participant login"),
            (cases, "Case selection"),
        ):
            html = response.content.decode()
            self.assertNotIn("F11", html)
            self.assertNotIn('id="fs"', html)
            self.assertNotIn("jquery-3.6.4", html)
            self.assertIn(f"<title>{title}</title>", html)

    def test_removed_routes_return_404(self):
        for path in (
            "/SEMRinterface/welcome/",
            "/SEMRinterface/select/",
            "/SEMRinterface/api/info/",
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)

    def test_familiar_viewer_has_instructions_demographics_and_observation_id(self):
        ob_code = self._obs_code()
        for path in (
            "/SEMRinterface/demo_study/testUser1/10000101/",
            "/SEMRinterface/demo_study/testUser1/10000101/0/",
        ):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertContains(response, FAMILIAR_COPY)
            html = response.content.decode()
            self.assertIn("age", html)
            self.assertIn("64", html)
            self.assertIn("Vitals", html)
            # Observation keys are embedded via json_script; emr_3.js still
            # builds id="rowBUN" / chartBUN from those keys (JS is not executed here).
            self.assertIn(f'"{ob_code}"', html)
            self.assertIn('type="application/json"', html)
            self.assertIn('id="case-observations"', html)
            self.assertIn("init_case_viewer", html)
            self.assertIn('id="case-details"', html)
            self.assertIn('id="time-step"', html)
            self.assertIn("emr_3_highcharts_compat.js", html)
            self.assertIn("opening_zoom_ms", html)
            self.assertIn("216000000", html)
            self.assertIn("hour_band_ms", html)
            self.assertIn("86400000", html)
            self.assertIn("/static/js/jquery-3.6.4.min.js", html)
            self.assertIn("/static/js/highstock-8.2.2.js", html)
            self.assertIn("/static/js/bootstrap.min.js", html)
            self.assertNotIn("code.jquery.com", html)
            self.assertNotIn("cdnjs.cloudflare.com", html)
            self.assertNotIn("cdn.jsdelivr.net", html)
            self.assertNotIn("autoescape", html)
            # Inline init_case_viewer calls add_observation_chart(code, ...);
            # the old autoescape dump was add_observation_chart("BUN", {json}).
            self.assertNotIn(f'add_observation_chart("{ob_code}"', html)
            self.assertNotIn("add_observation_chart('", html)
            # Default Lab setting: fluid viewer (eye tracking off).
            self.assertIn('class="eye-tracking-off"', html)
            self.assertNotIn('class="eye-tracking-on"', html)
            self.assertIn("/static/custom_css/viewer_fluid.css", html)

        template_src = (
            Path(settings.BASE_DIR)
            / "SEMRinterface"
            / "templates"
            / "SEMRinterface"
            / "case_viewer.html"
        ).read_text()
        self.assertNotIn("{% autoescape", template_src)
        self.assertNotIn("endautoescape", template_src)
        self.assertNotIn("{{ STATIC_URL }}", template_src)

    def test_familiar_viewer_eye_tracking_on_body_class(self):
        response = self.client.get(self.case_list)
        self.assertEqual(response.status_code, 200)
        csrftoken = self.client.cookies["csrftoken"].value
        response = self.client.post(
            self.case_list,
            data={
                "csrfmiddlewaretoken": csrftoken,
                "eye_tracking_mode": "1",
                "save_settings": "1",
            },
        )
        self.assertRedirects(response, self.case_list)
        self.assertTrue(self.client.session["SEMR_EYE_TRACKING_MODE"])

        response = self.client.get("/SEMRinterface/demo_study/testUser1/10000101/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('class="eye-tracking-on"', html)
        self.assertNotIn('class="eye-tracking-off"', html)
        self.assertIn("/static/custom_css/viewer_fluid.css", html)
        self.assertIn("init_case_viewer", html)
        self.assertIn("/static/js/jquery-3.6.4.min.js", html)

    def test_fetch_frontend_assets_are_gitignored(self):
        fetch_path = Path(settings.BASE_DIR) / "tools" / "fetch_frontend.py"
        spec = importlib.util.spec_from_file_location("fetch_frontend", fetch_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        gitignore = (Path(settings.BASE_DIR) / ".gitignore").read_text()
        for asset in mod.ASSETS:
            self.assertIn(
                f"SEMRinterface/static/js/{asset['name']}",
                gitignore,
            )

    def test_select_epoch_has_select_copy_and_checkboxes(self):
        response = self.client.get("/SEMRinterface/demo_study/testUser1/10000101/1/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, SELECT_COPY)
        self.assertContains(response, "create_selection_screen")

    def test_post_selected_ids_appends_jsonl_in_temp_study_only(self):
        viewer = self.client.get("/SEMRinterface/demo_study/testUser1/10000101/")
        self.assertEqual(viewer.status_code, 200)
        csrftoken = self.client.cookies["csrftoken"].value

        results_path = self.tmp / "demo_study" / "stored_results.txt"
        before_lines = results_path.read_text().splitlines()
        before_rows = Selection.objects.filter(case_id="10000101").count()

        response = self.client.post(
            "/SEMRinterface/selected_items/demo_study/testUser1/10000101/",
            data={"selected_ids": json.dumps(["rowBUN"]), "time_step": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_X_CSRFTOKEN=csrftoken,
        )
        self.assertEqual(response.status_code, 200)

        after_lines = results_path.read_text().splitlines()
        self.assertEqual(after_lines, before_lines)
        self.assertEqual(Selection.objects.filter(case_id="10000101").count(), before_rows + 1)
        record = Selection.objects.filter(case_id="10000101").order_by("-id").first()
        self.assertEqual(record.user_id, "testUser1")
        self.assertEqual(record.case_id, "10000101")
        self.assertEqual(record.time_step, 1)
        self.assertEqual(record.selected_ids, ["rowBUN"])
        self._assert_committed_study_untouched()

    def _csrf(self):
        self.client.get(self.case_list)
        return self.client.cookies["csrftoken"].value

    def test_mark_complete_and_reset_update_assignment_flag(self):
        users_path = self.tmp / "demo_study" / "user_details.json"
        before_users = users_path.read_text()
        token = self._csrf()

        response = self.client.post(
            "/SEMRinterface/markcompleteurl/demo_study/testUser1/10000101/",
            data={"csrfmiddlewaretoken": token},
        )
        self.assertRedirects(response, self.case_list)
        assignment = Assignment.objects.get(
            user__user_id="testUser1", case__case_id="10000101"
        )
        self.assertTrue(assignment.completed)
        self.client.post(
            "/SEMRinterface/markcompleteurl/demo_study/testUser1/10000101/",
            data={"csrfmiddlewaretoken": token},
        )
        self.assertEqual(
            Assignment.objects.filter(
                user__user_id="testUser1", case__case_id="10000101", completed=True
            ).count(),
            1,
        )
        self.client.logout()
        self.client.login(username="demo_study:testUser1", password="participant-secret")
        denied = self.client.get(
            "/SEMRinterface/markcompleteurl/demo_study/testUser1/10000101/"
        )
        self.assertEqual(denied.status_code, 405)

        token = self._csrf()
        response = self.client.post(
            "/SEMRinterface/casereset/",
            {
                "csrfmiddlewaretoken": token,
                "study_id": "demo_study",
                "user_id": "testUser1",
                "case_id": "10000101",
            },
        )
        self.assertRedirects(response, self.case_list)
        assignment.refresh_from_db()
        self.assertFalse(assignment.completed)
        self.client.post(
            "/SEMRinterface/casereset/",
            {
                "csrfmiddlewaretoken": token,
                "study_id": "demo_study",
                "user_id": "testUser1",
                "case_id": "10000101",
            },
        )
        assignment.refresh_from_db()
        self.assertFalse(assignment.completed)
        self.assertEqual(users_path.read_text(), before_users)
        self._assert_committed_study_untouched()

    def test_anonymous_chart_and_selection_do_not_run(self):
        self.client.logout()
        chart = self.client.get("/SEMRinterface/demo_study/testUser1/10000101/")
        self.assertRedirects(
            chart,
            "/SEMRinterface/login/?next=/SEMRinterface/demo_study/testUser1/10000101/",
        )
        self.assertNotIn(FAMILIAR_COPY, chart.content.decode())

        self.client.get("/SEMRinterface/login/")
        token = self.client.cookies["csrftoken"].value
        before = Selection.objects.count()
        response = self.client.post(
            "/SEMRinterface/selected_items/demo_study/testUser1/10000101/",
            data={"selected_ids": json.dumps(["rowBUN"]), "time_step": "1", "csrfmiddlewaretoken": token},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/SEMRinterface/login/", response["Location"])
        self.assertEqual(Selection.objects.count(), before)

    def test_participant_opens_only_assigned_cases(self):
        Assignment.objects.filter(
            user__user_id="testUser1", case__case_id="10000103"
        ).delete()
        page = self.client.get(self.case_list)
        html = page.content.decode()
        self.assertIn("10000101", html)
        self.assertNotIn("10000103", html)
        missing = self.client.get("/SEMRinterface/demo_study/testUser1/10000103/")
        self.assertEqual(missing.status_code, 404)
        other = self.client.get("/SEMRinterface/demo_study/testUser2/")
        self.assertEqual(other.status_code, 404)

    def test_admin_reaches_configuration_and_participant_does_not(self):
        blocked = self.client.get("/SEMRinterface/config/")
        self.assertEqual(blocked.status_code, 403)
        admin = User.objects.create_user(username="lab-admin", password="admin-secret")
        admin.is_staff = True
        admin.save()
        self.client.logout()
        self.client.login(username="lab-admin", password="admin-secret")
        home = self.client.get("/SEMRinterface/config/")
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "Configuration")
        self.assertContains(home, "demo_study")
        study = self.client.get("/SEMRinterface/config/demo_study/")
        self.assertContains(study, "Users, cases, and steps")
        chart = self.client.get("/SEMRinterface/demo_study/testUser1/10000101/")
        self.assertEqual(chart.status_code, 403)

    def test_wrong_participant_password_does_not_sign_in(self):
        self.client.logout()
        self.client.get("/SEMRinterface/login/")
        token = self.client.cookies["csrftoken"].value
        response = self.client.post(
            "/SEMRinterface/login/",
            data={
                "csrfmiddlewaretoken": token,
                "study_id": "demo_study",
                "user_id": "testUser1",
                "password": "not-the-password",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Unknown study, user, or password.")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_bootstrap_admin_uses_environment(self):
        saved = {
            key: os.environ.get(key)
            for key in ("SEMR_ADMIN_USERNAME", "SEMR_ADMIN_PASSWORD")
        }
        os.environ["SEMR_ADMIN_USERNAME"] = "boot-admin"
        os.environ["SEMR_ADMIN_PASSWORD"] = "boot-secret"
        try:
            call_command("bootstrap_admin")
            user = User.objects.get(username="boot-admin")
            self.assertTrue(user.is_staff)
            self.assertIsNone(user.study)
            self.assertTrue(user.check_password("boot-secret"))
            user.set_password("changed")
            user.save()
            call_command("bootstrap_admin")
            user.refresh_from_db()
            self.assertTrue(user.check_password("changed"))
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def _as_admin(self):
        self.client.logout()
        admin = User.objects.create_user(username="lab-admin", password="admin-secret")
        admin.is_staff = True
        admin.save()
        self.client.login(username="lab-admin", password="admin-secret")
        self.client.get("/SEMRinterface/config/")
        return self.client.cookies["csrftoken"].value

    def test_admin_configures_a_step_the_participant_opens(self):
        token = self._as_admin()
        case_details = (
            Path(settings.BASE_DIR) / "resources" / "demo_study" / "case_details.json"
        ).read_text()
        response = self.client.post(
            "/SEMRinterface/config/demo_study/cases/10000101/steps/add/",
            data={
                "csrfmiddlewaretoken": token,
                "min_t": "1352687400000",
                "max_t": "1353119400000",
                "kind": "select",
                "opening_zoom_ms": "100000000",
                "hour_band_ms": "7200000",
            },
        )
        self.assertRedirects(
            response,
            "/SEMRinterface/config/demo_study/cases/10000101/steps/",
        )
        step = CaseStep.objects.get(case__case_id="10000101", time_step=2)
        self.assertEqual(step.kind, "select")
        self.assertEqual(step.min_t, 1352687400000)
        self.assertEqual(step.max_t, 1353119400000)
        self.assertEqual(step.opening_zoom_ms, 100000000)
        self.assertEqual(step.hour_band_ms, 7200000)
        self.assertEqual(
            (Path(settings.BASE_DIR) / "resources" / "demo_study" / "case_details.json").read_text(),
            case_details,
        )

        self.client.logout()
        self.client.login(username="demo_study:testUser1", password="participant-secret")
        familiar = self.client.get("/SEMRinterface/demo_study/testUser1/10000101/0/")
        self.assertContains(familiar, FAMILIAR_COPY)
        page = self.client.get("/SEMRinterface/demo_study/testUser1/10000101/2/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, SELECT_COPY)
        html = page.content.decode()
        self.assertIn("100000000", html)
        self.assertIn("7200000", html)
        self.assertIn("init_case_viewer", html)
        self.assertIn('id="case-details"', html)
        self.assertIn('id="time-step"', html)
        self.assertIn("emr_3_highcharts_compat.js", html)
        script = (Path(settings.BASE_DIR) / "SEMRinterface/static/js/emr_3.js").read_text()
        self.assertIn("function updateExtremes()", script)
        self.assertIn("function add_vertical_point(", script)
        self.assertIn("chartsContainers", script)
        self.assertIn("plot-line-1", script)
        self.assertIn("#lab-time1", script)
        compat = (
            Path(settings.BASE_DIR) / "SEMRinterface/static/js/emr_3_highcharts_compat.js"
        ).read_text()
        self.assertIn("chartsContainers", compat)
        self.assertIn("global.updateExtremes", compat)
        self.assertIn("#lab-time1", compat)

        token = self.client.cookies["csrftoken"].value
        before = Selection.objects.count()
        skipped = self.client.post(
            "/SEMRinterface/selected_items/demo_study/testUser1/10000101/",
            data={
                "csrfmiddlewaretoken": token,
                "selected_ids": json.dumps(["rowBUN"]),
                "time_step": "0",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(skipped.status_code, 200)
        self.assertContains(skipped, "familiar step does not store selections")
        self.assertEqual(Selection.objects.count(), before)
        stored = self.client.post(
            "/SEMRinterface/selected_items/demo_study/testUser1/10000101/",
            data={
                "csrfmiddlewaretoken": token,
                "selected_ids": json.dumps(["rowBUN"]),
                "time_step": "2",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(stored.status_code, 200)
        self.assertEqual(Selection.objects.order_by("-id").first().time_step, 2)

        case = Case.objects.get(study__study_id="demo_study", case_id="10000101")
        for index in range(3, 11):
            CaseStep.objects.create(
                case=case,
                time_step=index,
                min_t=1352687400000,
                max_t=1352946600000,
                kind="familiar",
            )
        tenth = self.client.get("/SEMRinterface/demo_study/testUser1/10000101/10/")
        self.assertEqual(tenth.status_code, 200)
        self.assertContains(tenth, FAMILIAR_COPY)

    def test_case_without_steps_is_listed_and_not_assignable(self):
        (self.tmp / "demo_study" / "cases_all" / "emptycase").mkdir()
        import_study("demo_study", root=str(self.tmp), participant_password="participant-secret")
        token = self._as_admin()
        catalog = self.client.get("/SEMRinterface/config/demo_study/cases/")
        self.assertContains(catalog, "emptycase")
        self.assertContains(catalog, "Add steps first")
        response = self.client.post(
            "/SEMRinterface/config/demo_study/users/testUser1/assign/",
            data={"csrfmiddlewaretoken": token, "case_id": "emptycase"},
            follow=True,
        )
        self.assertContains(response, "Add a step list before assigning this case.")
        self.assertFalse(Assignment.objects.filter(case__case_id="emptycase").exists())

    def test_admin_creates_and_retires_a_participant(self):
        token = self._as_admin()
        created = self.client.post(
            "/SEMRinterface/config/demo_study/users/",
            data={
                "csrfmiddlewaretoken": token,
                "user_id": "newUser",
                "password": "new-secret",
            },
        )
        self.assertRedirects(created, "/SEMRinterface/config/demo_study/users/newUser/")
        self.client.post(
            "/SEMRinterface/config/demo_study/users/newUser/active/",
            data={"csrfmiddlewaretoken": token, "active": "0"},
        )
        self.assertFalse(User.objects.get(user_id="newUser").is_active)
        self.client.logout()
        self.client.get("/SEMRinterface/login/")
        token = self.client.cookies["csrftoken"].value
        refused = self.client.post(
            "/SEMRinterface/login/",
            data={
                "csrfmiddlewaretoken": token,
                "study_id": "demo_study",
                "user_id": "newUser",
                "password": "new-secret",
            },
        )
        self.assertContains(refused, "Unknown study, user, or password.")

    def test_export_selections_as_json_lines(self):
        self._as_admin()
        blocked = Client(enforce_csrf_checks=True)
        blocked.login(username="demo_study:testUser1", password="participant-secret")
        self.assertEqual(
            blocked.get("/SEMRinterface/config/demo_study/results/export/").status_code,
            403,
        )
        response = self.client.get("/SEMRinterface/config/demo_study/results/export/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/plain", response["Content-Type"])
        lines = response.content.decode().splitlines()
        self.assertEqual(len(lines), 5)
        for line in lines:
            record = json.loads(line)
            self.assertEqual(
                set(record),
                {"user_id", "case_id", "time_step", "selected_ids"},
            )
            self.assertEqual(record["time_step"], 1)
        bun = next(
            json.loads(line)
            for line in lines
            if "rowBUN" in json.loads(line)["selected_ids"]
        )
        self.assertEqual(bun["user_id"], "testUser1")
        self.assertEqual(bun["case_id"], "10000101")
        self.assertEqual(bun["selected_ids"], ["rowBUN", "rowK", "rowMG"])

        import SEMRinterface.models as models
        self.assertFalse(hasattr(models, "StoredResult"))
        self.assertFalse(hasattr(models, "CaseSelection"))
        from SEMRproject import __VERSION__
        self.assertEqual(__VERSION__, "2024.2")

    def test_time_selector_publishes_one_range_on_release(self):
        script = (Path(settings.BASE_DIR) / "SEMRinterface/static/js/emr_3.js").read_text()
        self.assertIn("function updateExtremes()", script)
        self.assertIn("function add_vertical_point(", script)
        self.assertIn("chartsContainers", script)
        self.assertIn("#lab-time1", script)
        self.assertIn("plot-line-1", script)
        handler = script.split("function on_time_selector_extremes", 1)[1].split(
            "function getchartTS", 1
        )[0]
        self.assertIn("selectedMin = e.min", handler)
        self.assertIn("selectedMax = e.max", handler)
        self.assertIn("time_selector_range_is_final(e)", handler)
        self.assertIn("updateExtremes()", handler)
        self.assertIn("mousemove", script)
        self.assertIn("touchmove", script)
        self.assertIn("afterSetExtremes: on_time_selector_extremes", script)
        selector = script.split("function getchartTS", 1)[1]
        self.assertIn("min: case_details[time_step].min_t", selector)
        self.assertIn("max: case_details[time_step].max_t", selector)
        navigator = selector.split("navigator: {", 1)[1].split("rangeSelector", 1)[0]
        self.assertIn("min: case_details[time_step].min_t", navigator)
        self.assertIn("max: case_details[time_step].max_t", navigator)
        self.assertIn("liveRedraw: false", script)
        compat = (
            Path(settings.BASE_DIR) / "SEMRinterface/static/js/emr_3_highcharts_compat.js"
        ).read_text()
        self.assertIn("global.updateExtremes", compat)
        self.assertIn("chartsContainers", compat)
        self.assertIn("#lab-time1", compat)

    def test_fluid_viewer_lines_time_axes_up_with_columns(self):
        template = (
            Path(settings.BASE_DIR)
            / "SEMRinterface"
            / "templates"
            / "SEMRinterface"
            / "case_viewer.html"
        ).read_text()
        css = (
            Path(settings.BASE_DIR)
            / "SEMRinterface"
            / "static"
            / "custom_css"
            / "viewer_fluid.css"
        ).read_text()
        self.assertIn("chart-stage", template)
        self.assertIn("time-top time-labs", template)
        self.assertIn("time-bottom time-labs", template)
        self.assertIn("panel-physio", template)
        self.assertIn("panel-med", template)
        self.assertIn("panel-labs", template)
        self.assertIn("emr_3_highcharts_compat.js", template)
        self.assertIn('"tphys tmed tlabs"', css)
        self.assertIn('"phys med labs"', css)
        self.assertIn('"bphys bmed blabs"', css)
        self.assertIn("body.eye-tracking-on", css)
        self.assertIn("min-width: 1920px", css)
        self.assertNotIn("updateExtremes", css)
