"""Справочники: CRUD для HR, изоляция, журнал, деактивация; импорт A05; экспорт."""
import io
import zipfile

from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from apps.accounts.models import Employee
from apps.accounts.tests.factories import build_world
from apps.directory import importing
from apps.directory.models import Department, DirectoryChange, ImportBatch, JobProfile, Location
from apps.directory.registry import get_spec


def csv_file(text, name="data.csv"):
    return SimpleUploadedFile(name, text.encode("utf-8"), content_type="text/csv")


class DirectoryCrudTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = build_world()
        cls.dep_b = Department.objects.create(org=cls.w["org_b"], code="sales", name="Продажи B")

    def setUp(self):
        self.hr = Client()
        self.hr.force_login(self.w["hr"])

    def test_only_hr_can_open_directories(self):
        for key in ("newbie", "manager", "mentor", "tech"):
            c = Client()
            c.force_login(self.w[key])
            for path in ("/hr/directories/", "/hr/directories/departments/", "/hr/directories/departments/new/",
                         "/hr/directories/departments/export.xlsx", "/hr/directories/departments/import/"):
                self.assertEqual(c.get(path).status_code, 403, (key, path))

    def test_create_edit_versions_and_log(self):
        r = self.hr.post("/hr/directories/departments/new/", {"code": "sales", "name": "Продажи"})
        self.assertEqual(r.status_code, 302)
        dep = Department.objects.get(org=self.w["org_a"], code="sales")
        self.assertEqual(dep.version, 1)
        r = self.hr.post(f"/hr/directories/departments/{dep.pk}/", {"code": "sales", "name": "Отдел продаж"})
        dep.refresh_from_db()
        self.assertEqual((dep.name, dep.version, dep.updated_by), ("Отдел продаж", 2, self.w["hr"]))
        log = DirectoryChange.objects.filter(object_id=str(dep.pk)).order_by("created_at")
        self.assertEqual([c.action for c in log], ["create", "update"])
        self.assertEqual(log[1].before["name"], "Продажи")
        self.assertEqual(log[1].after["name"], "Отдел продаж")

    def test_same_code_other_org_allowed_but_not_twice_in_org(self):
        self.hr.post("/hr/directories/departments/new/", {"code": "sales", "name": "Продажи"})
        r = self.hr.post("/hr/directories/departments/new/", {"code": "sales", "name": "Дубль"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "уже есть")
        self.assertEqual(Department.objects.filter(code="sales").count(), 2)  # одна в org A, одна в org B

    def test_other_org_entry_is_404(self):
        self.assertEqual(self.hr.get(f"/hr/directories/departments/{self.dep_b.pk}/").status_code, 404)
        self.assertEqual(self.hr.post(f"/hr/directories/departments/{self.dep_b.pk}/toggle/").status_code, 404)

    def test_form_choices_limited_to_own_org(self):
        r = self.hr.post("/hr/directories/departments/new/", {"code": "child", "name": "Дочернее",
                                                               "parent": str(self.dep_b.pk)})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Department.objects.filter(code="child").exists())
        r = self.hr.post("/hr/directories/departments/new/", {"code": "x", "name": "X",
                                                               "head": str(self.w["newbie_b_emp"].pk)})
        self.assertFalse(Department.objects.filter(code="x").exists())

    def test_deactivate_instead_of_delete(self):
        dep = Department.objects.create(org=self.w["org_a"], code="tmp", name="Временное")
        self.hr.post(f"/hr/directories/departments/{dep.pk}/toggle/")
        dep.refresh_from_db()
        self.assertFalse(dep.is_active)
        self.assertEqual(dep.version, 2)
        self.assertTrue(DirectoryChange.objects.filter(object_id=str(dep.pk), action="deactivate").exists())
        self.assertNotContains(self.hr.get("/hr/directories/departments/"), "Временное")
        self.assertContains(self.hr.get("/hr/directories/departments/?inactive=1"), "Временное")

    def test_dates_validation(self):
        r = self.hr.post("/hr/directories/departments/new/", {"code": "d", "name": "D", "effective_from": "2026-05-01",
                                                               "effective_to": "2026-04-01"})
        self.assertContains(r, "раньше даты начала")


class ImportTests(TestCase):
    """A05: импорт с дублями и ошибками → предпросмотр, отчёт, повторный импорт без дублей."""

    @classmethod
    def setUpTestData(cls):
        cls.w = build_world()
        cls.org = cls.w["org_a"]
        Department.objects.create(org=cls.org, code="sales", name="Продажи")

    def setUp(self):
        self.hr = Client()
        self.hr.force_login(self.w["hr"])

    def upload(self, slug, content, name="data.csv"):
        r = self.hr.post(f"/hr/directories/{slug}/import/", {"source": "file", "file": csv_file(content, name)})
        self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:500])
        return ImportBatch.objects.latest("created_at")

    CSV = (
        "Код;Должность;Код подразделения;Статус;Действует с\n"
        "sales-manager;Менеджер по продажам;sales;approved;2026-01-01\n"
        "recruiter;Рекрутер;hr;approved;2026-01-01\n"          # неизвестное подразделение
        "sales-manager;Дубль;sales;approved;2026-01-01\n"       # дубль ключа в файле
        "accountant;;sales;approved;2026-01-01\n"               # пустое обязательное поле
        "it;IT-специалист;sales;approved;31.31.2026\n"         # неверная дата
        ";Без кода;sales;draft;\n"                              # пустой ключ
        "lawyer;Юрист;;draft;01.02.2026\n"                      # корректно, формат даты ДД.ММ.ГГГГ
    )

    def test_preview_is_dry_run_with_report(self):
        batch = self.upload("job-profiles", self.CSV)
        r = self.hr.get(f"/hr/directories/import/{batch.pk}/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(JobProfile.objects.count(), 0)  # пробный прогон ничего не пишет
        summary = r.context["summary"]
        self.assertEqual(summary["create"], 2)
        self.assertEqual(summary["error"], 5)
        text = r.content.decode()
        for message in ("неизвестный код", "дубль ключа в файле", "обязательное поле", "дата в формате", "пустой ключ"):
            self.assertIn(message, text)

    def test_apply_creates_only_valid_rows_and_reimport_has_no_duplicates(self):
        batch = self.upload("job-profiles", self.CSV)
        self.hr.post(f"/hr/directories/import/{batch.pk}/", {**self._mapping(batch), "action": "apply"})
        batch.refresh_from_db()
        self.assertEqual(batch.status, "applied")
        self.assertEqual(set(JobProfile.objects.values_list("code", flat=True)), {"sales-manager", "lawyer"})
        self.assertEqual(batch.result["applied"], {"created": 2, "updated": 0})
        self.assertEqual(DirectoryChange.objects.filter(import_batch=batch, action="import_create").count(), 2)
        # Повторный импорт того же файла — без новых записей.
        batch2 = self.upload("job-profiles", self.CSV)
        r = self.hr.get(f"/hr/directories/import/{batch2.pk}/")
        self.assertEqual(r.context["summary"]["unchanged"], 2)
        self.assertEqual(r.context["summary"]["create"], 0)
        self.hr.post(f"/hr/directories/import/{batch2.pk}/", {**self._mapping(batch2), "action": "apply"})
        self.assertEqual(JobProfile.objects.count(), 2)

    def test_apply_twice_refused(self):
        batch = self.upload("job-profiles", self.CSV)
        self.hr.post(f"/hr/directories/import/{batch.pk}/", {**self._mapping(batch), "action": "apply"})
        spec = get_spec("job-profiles")
        with self.assertRaises(importing.ImportFileError):
            importing.apply_batch(spec, batch, self.w["hr"])

    def test_existing_records_not_overwritten_without_permission(self):
        JobProfile.objects.create(org=self.org, code="lawyer", title="Юрист", description="Важное описание")
        content = "code;title;description\nlawyer;Юрист компании;\n"
        batch = self.upload("job-profiles", content)
        r = self.hr.post(f"/hr/directories/import/{batch.pk}/", {**self._mapping(batch), "action": "apply"})
        jp = JobProfile.objects.get(code="lawyer")
        self.assertEqual(jp.title, "Юрист")  # конфликт — не применено
        self.assertEqual(batch.__class__.objects.get(pk=batch.pk).result["summary"]["conflict"], 1)
        # С разрешением обновления — меняется только заполненная колонка, пустая не стирает описание.
        batch = self.upload("job-profiles", content)
        self.hr.post(f"/hr/directories/import/{batch.pk}/",
                     {**self._mapping(batch), "allow_updates": "1", "action": "apply"})
        jp.refresh_from_db()
        self.assertEqual((jp.title, jp.description, jp.version), ("Юрист компании", "Важное описание", 2))
        self.assertTrue(DirectoryChange.objects.filter(object_id=str(jp.pk), action="import_update").exists())
        del r

    def test_parent_reference_inside_same_file(self):
        content = "code,name,parent\nchild,Дочернее,root\nroot,Корневое,\n"
        batch = self.upload("departments", content)
        self.hr.post(f"/hr/directories/import/{batch.pk}/", {**self._mapping(batch), "action": "apply"})
        child = Department.objects.get(org=self.org, code="child")
        self.assertEqual(child.parent.code, "root")

    def test_employees_import_by_external_id_and_bool_email_validation(self):
        content = ("Табельный номер,Фамилия,Имя,Рабочий email\nT-1,Тестова,Аня,anya@example.com\n"
                   "T-2,Плохой,Email,not-an-email\n")
        batch = self.upload("employees", content)
        self.hr.post(f"/hr/directories/import/{batch.pk}/", {**self._mapping(batch), "action": "apply"})
        self.assertTrue(Employee.objects.filter(org=self.org, external_id="T-1", user__isnull=True).exists())
        self.assertFalse(Employee.objects.filter(external_id="T-2").exists())

    def test_xlsx_import_and_export_roundtrip_unchanged(self):
        Location.objects.create(org=self.org, code="office", name="Офис", kitchen=True, parking="=HYPERLINK(1)")
        export = self.hr.get("/hr/directories/locations/export.xlsx")
        self.assertEqual(export.status_code, 200)
        upload = SimpleUploadedFile("locations.xlsx", export.content)
        self.hr.post("/hr/directories/locations/import/", {"source": "file", "file": upload})
        batch = ImportBatch.objects.latest("created_at")
        r = self.hr.get(f"/hr/directories/import/{batch.pk}/")
        self.assertEqual(r.context["summary"], {"create": 0, "update": 0, "unchanged": 1, "conflict": 0, "error": 0})

    def test_export_escapes_formulas(self):
        from openpyxl import load_workbook
        Location.objects.create(org=self.org, code="office", name="=cmd()")
        data = self.hr.get("/hr/directories/locations/export.xlsx").content
        ws = load_workbook(io.BytesIO(data)).active
        self.assertEqual(ws["B2"].value, "'=cmd()")

    def test_macro_xlsx_and_wrong_format_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("[Content_Types].xml", "<Types/>")
            zf.writestr("xl/vbaProject.bin", b"macro")
        r = self.hr.post("/hr/directories/locations/import/",
                         {"source": "file", "file": SimpleUploadedFile("evil.xlsx", buf.getvalue())})
        self.assertContains(r, "макросы")
        r = self.hr.post("/hr/directories/locations/import/",
                         {"source": "file", "file": SimpleUploadedFile("data.xls", b"abc")})
        self.assertContains(r, "Поддерживаются только")
        self.assertEqual(ImportBatch.objects.count(), 0)

    def test_other_org_batch_is_404(self):
        batch = ImportBatch.objects.create(org=self.w["org_b"], kind="departments", source="csv", source_name="x",
                                           headers=["code"], rows=[["a"]])
        self.assertEqual(self.hr.get(f"/hr/directories/import/{batch.pk}/").status_code, 404)

    def test_sheets_import_without_google_shows_not_configured(self):
        r = self.hr.get("/hr/directories/departments/import/")
        self.assertContains(r, "Google не подключён")

    @staticmethod
    def _mapping(batch):
        return {f"map_{k}": "" if v is None else str(v) for k, v in batch.mapping.items()}


class ContentTypeSanity(TestCase):
    def test_change_log_targets_resolve(self):
        w = build_world()
        dep = Department.objects.create(org=w["org_a"], code="a", name="A")
        from apps.directory.services import log_change
        log_change(w["org_a"], dep, "create", {}, {"name": "A"}, w["hr"])
        ch = DirectoryChange.objects.get()
        self.assertEqual(ch.content_type, ContentType.objects.get_for_model(Department))
        self.assertEqual(ch.target, dep)
