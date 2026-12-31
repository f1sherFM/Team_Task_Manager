"""Language preference, catalogs and actual HTML/HTMX regressions."""

import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from core.nande_i18n import url_with_language, without_language
from core.ui_i18n import localize_ui_error
from projects.services import create_project
from tasks.models import Task, TaskStatus
from tasks.services import create_task
from workspaces.services import create_workspace


class BilingualUITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user("i18n-owner")
        cls.other = get_user_model().objects.create_user("i18n-other")
        cls.workspace = create_workspace(owner=cls.owner, name="Workspace — user input")
        cls.project = create_project(
            workspace=cls.workspace, name="Проект user text", description="", created_by=cls.owner
        )
        cls.task = create_task(
            project=cls.project,
            title="Never translate this task",
            description="Пользовательские данные",
            priority="high",
            due_date=date(2027, 1, 1),
            assignee=cls.owner,
            created_by=cls.owner,
        )
        cls.project_args = {
            "workspace_slug": cls.workspace.slug,
            "project_slug": cls.project.slug,
        }
        cls.task_args = {**cls.project_args, "task_slug": cls.task.slug}
        cls.task_list = reverse("project-task-list", kwargs=cls.project_args)
        cls.task_detail = reverse("task-detail", kwargs=cls.task_args)

    def test_guest_route_switch_and_cookie_survives_navigation(self):
        response = self.client.get("/?lang=ru")
        self.assertContains(response, '<html lang="ru">')
        self.assertContains(response, "Командная работа без остановок.")
        self.assertContains(response, "Приложения экосистемы NANDE")
        self.assertEqual(response.cookies[settings.LANGUAGE_COOKIE_NAME].value, "ru")
        self.assertTrue(response.cookies[settings.LANGUAGE_COOKIE_NAME]["httponly"])
        self.assertIn("Cookie", response["Vary"])
        self.assertContains(self.client.get(reverse("login")), "Вход")
        self.assertContains(self.client.get(reverse("signup")), "Создайте аккаунт")

        response = self.client.post(
            reverse("nande-set-language"),
            {"language": "en", "next": "/?lang=ru&search=abc"},
            follow=True,
        )
        self.assertEqual(response.redirect_chain, [("/?search=abc", 302)])
        self.assertContains(response, '<html lang="en">')
        self.assertContains(response, "Keep team work moving.")
        self.assertEqual(self.client.cookies[settings.LANGUAGE_COOKIE_NAME].value, "en")
        self.assertNotContains(response, "Командная работа без остановок.")

    def test_explicit_cookie_wins_and_switch_is_csrf_protected(self):
        client = Client(enforce_csrf_checks=True)
        client.get("/?lang=ru")
        self.assertEqual(
            client.post(reverse("nande-set-language"), {"language": "en"}).status_code, 403
        )
        self.assertEqual(client.get(reverse("nande-set-language")).status_code, 405)
        csrf_token = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(
            reverse("nande-set-language"),
            {
                "csrfmiddlewaretoken": csrf_token,
                "language": "en",
                "next": "https://example.test/evil",
            },
        )
        self.assertEqual(response["Location"], "/")
        self.assertEqual(client.cookies[settings.LANGUAGE_COOKIE_NAME].value, "en")
        response = client.get("/", headers={"Accept-Language": "ru"})
        self.assertContains(response, '<html lang="en">')
        response = client.get("/?lang=ru&lang=en")
        self.assertContains(response, '<html lang="en">')
        response = client.get("/?lang=fr")
        self.assertContains(response, '<html lang="en">')

    @override_settings(
        ECOSYSTEM_APPS=[
            {"id": "dev_dashboard", "label": "Home", "url": "https://dd.test/?q=one#x"},
            {"id": "knowledge_system", "label": "Knowledge", "url": "https://ks.test"},
            {"id": "knowledge_base", "label": "Base", "url": "https://kb.test"},
            {"id": "team_task_manager", "label": "Tasks", "url": "https://ttm.test"},
        ],
        ECOSYSTEM_URLS={"dev_dashboard": "https://dd.test/?q=one#x"},
    )
    def test_nav_adds_only_lang_to_configured_urls(self):
        response = self.client.get("/?lang=ru&search=PRIVATE")
        self.assertContains(response, 'href="https://dd.test/?q=one&amp;lang=ru#x"')
        self.assertContains(response, 'href="https://ks.test?lang=ru"')
        self.assertNotContains(response, "https://ks.test?lang=ru&amp;search")
        self.assertContains(response, "Знания")
        self.assertContains(response, "База")
        self.assertContains(response, "Задачи")
        parts = urlsplit(url_with_language("https://a.test/p?q=x&q=y&lang=en#z", "ru"))
        self.assertEqual(parse_qs(parts.query), {"q": ["x", "y"], "lang": ["ru"]})
        self.assertEqual(parts.fragment, "z")
        self.assertEqual(without_language("/?lang=ru&q=x&q=y"), "/?q=x&q=y")

    def test_authenticated_templates_and_domain_values_are_not_rewritten(self):
        self.client.force_login(self.owner)
        home = self.client.get("/?lang=ru")
        self.assertContains(home, "Сегодня")
        self.assertContains(home, self.workspace.name)
        board = self.client.get(self.task_list)
        for label in (
            "Новая задача",
            "Найдена 1 задача",
            "К выполнению",
            "В работе",
            "Готово",
            "Все приоритеты",
            "Высокий",
            "Название",
            "Применить фильтры",
        ):
            self.assertContains(board, label)
        self.assertContains(board, 'value="high"')
        self.assertContains(board, 'value="todo"')
        self.assertContains(board, self.task.title)
        self.assertContains(board, self.task.description)
        edit = self.client.get(reverse("task-edit", kwargs=self.task_args))
        self.assertContains(edit, 'value="2027-01-01"')
        self.assertContains(edit, "Сохранить изменения")
        summary = self.client.get("/ecosystem/summary/?lang=ru")
        self.assertEqual(summary.status_code, 200)
        self.assertIn("Overdue tasks", [metric["label"] for metric in summary.json()["metrics"]])
        self.assertEqual(Task.objects.get(pk=self.task.pk).status, TaskStatus.TODO)

    def test_htmx_and_native_validation_and_success_use_active_locale(self):
        self.client.force_login(self.owner)
        self.client.get("/?lang=ru")
        fragment = self.client.get(
            self.task_list,
            {"search": "no match"},
            headers={"HX-Request": "true", "HX-Target": "tasks-view-container"},
        )
        self.assertContains(fragment, "Найдено 0 задач")
        self.assertContains(fragment, "Новая задача")
        invalid = self.client.post(
            self.task_list, {"title": "", "description": "draft", "priority": "high"}
        )
        self.assertContains(invalid, "Проверьте поля ниже и попробуйте снова.")
        self.assertContains(invalid, "Обязательное поле.")
        quick = reverse("kanban-task-quick-create", kwargs=self.project_args)
        response = self.client.post(
            quick,
            {"title": "", "status": "todo"},
            headers={"HX-Request": "true"},
        )
        self.assertContains(response, "Введите название задачи.", status_code=400)
        response = self.client.post(
            quick,
            {"title": "raw user title", "status": "todo", "priority": "low"},
            headers={"HX-Request": "true"},
        )
        self.assertIn("Задача создана.", json.loads(response["HX-Trigger"])["showMessage"])
        self.assertEqual(Task.objects.get(title="raw user title").priority, "low")
        done = self.client.post(
            reverse("task-status-update", kwargs=self.task_args),
            {"status": "done", "task_id": self.task.pk},
            follow=True,
        )
        self.assertContains(done, "Статус задачи обновлён: Готово.")
        self.assertContains(done, "Добавить комментарий")
        self.assertEqual(Task.objects.get(pk=self.task.pk).status, "done")

    def test_domain_localization_only_changes_human_text_not_identity(self):
        with translation.override("ru"):
            self.assertEqual(
                localize_ui_error("Invalid task status 'broken'."),
                "Недопустимый статус задачи «broken».",
            )
            self.assertIn(
                "#5 User title",
                localize_ui_error(
                    "Reassign or unassign these tasks before removing this member: #5 User title."
                ),
            )
        with translation.override("en"):
            self.assertEqual(localize_ui_error("Task no longer exists."), "Task no longer exists.")

    @override_settings(DEBUG=False)
    def test_error_page_is_localized_without_exposing_private_details(self):
        self.client.force_login(self.other)
        response = self.client.get(self.task_detail + "?lang=ru")
        self.assertContains(response, "Страница не найдена", status_code=404)
        self.assertNotContains(response, self.task.title, status_code=404)

    def test_templates_do_not_contain_unmarked_ui_copy(self):
        """Guard visible copy and accessible labels as well as marked catalog keys."""
        template_dir = Path(settings.BASE_DIR) / "templates"
        token = re.compile(r"<!--.*?-->|{%.*?%}|{{.*?}}|{#.*?#}|<[^>]*>", re.S)
        attribute = re.compile(
            r"""\b(?:aria-label|alt|placeholder|title|hx-confirm)=(["'])(.*?)\1""", re.S
        )
        letters = re.compile(r"[A-Za-zА-Яа-яЁё]")
        allowed = {"NANDE", "T", "RU", "EN", "English", "Русский"}
        untranslated = []
        for path in template_dir.rglob("*.html"):
            text = path.read_text(encoding="utf-8")
            text = re.sub(
                r"{% blocktranslate.*?{% endblocktranslate %}|"
                r"<style>.*?</style>|<script\b[^>]*>.*?</script>",
                "",
                text,
                flags=re.S,
            )
            for chunk in token.split(text):
                copy = " ".join(chunk.split())
                if (
                    letters.search(copy)
                    and copy not in allowed
                    and not re.fullmatch(r"&(?:[A-Za-z]+|#\d+);", copy)
                ):
                    untranslated.append((path.name, copy))
            for match in attribute.finditer(text):
                copy = match.group(2)
                if letters.search(copy) and copy not in allowed and not copy.startswith("{%"):
                    untranslated.append((path.name, copy))
        self.assertEqual(untranslated, [])
