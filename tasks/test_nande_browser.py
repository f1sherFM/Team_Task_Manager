"""Opt-in Chromium smoke test using only synthetic LiveServer data."""

import os
from datetime import timedelta
from pathlib import Path
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.urls import reverse
from django.utils import timezone

from projects.services import create_project
from tasks.models import Task
from tasks.services import create_task
from workspaces.services import create_workspace


@skipUnless(os.getenv("TTM_TEST_BROWSER") == "1", "Set TTM_TEST_BROWSER=1 for Chromium")
class NandeBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            "workbench-owner", password="test-only-123"
        )
        self.workspace = create_workspace(owner=self.user, name="Product studio")
        self.project = create_project(
            workspace=self.workspace, name="NANDE onboarding", description="", created_by=self.user
        )
        for title, days in [
            ("Review release notes", 1),
            ("Ship the migration guide", -2),
            ("X" * 180, 3),
        ]:
            create_task(
                project=self.project,
                title=title,
                description="A synthetic task for browser verification.",
                priority="high",
                due_date=timezone.localdate() + timedelta(days=days),
                assignee=self.user,
                created_by=self.user,
            )
        self.task_url = reverse(
            "project-task-list",
            kwargs={
                "workspace_slug": self.workspace.slug,
                "project_slug": self.project.slug,
            },
        )

    def test_workspace_journeys_and_responsive_layout(self):
        from playwright.sync_api import sync_playwright

        fixture_dir = os.getenv("TTM_BOOTSTRAP_DIR")
        screenshot_dir = os.getenv("TTM_SCREENSHOT_DIR")

        def configure(context):
            if fixture_dir:
                fixtures = Path(fixture_dir)
                for name, kind in [
                    ("bootstrap-5.3.3.min.css", "text/css"),
                    ("bootstrap-5.3.3.bundle.min.js", "application/javascript"),
                ]:
                    url = "**/bootstrap@5.3.3/dist/" + (
                        "css/bootstrap.min.css"
                        if kind == "text/css"
                        else "js/bootstrap.bundle.min.js"
                    )
                    context.route(
                        url,
                        lambda route, _request, path=fixtures / name, mime=kind: route.fulfill(
                            path=path, content_type=mime
                        ),
                    )

        def no_overflow(page):
            self.assertTrue(
                page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"),
                page.url,
            )

        def shot(page, name):
            if screenshot_dir:
                folder = Path(screenshot_dir)
                folder.mkdir(parents=True, exist_ok=True)
                page.evaluate("window.scrollTo(0, 0)")
                page.evaluate(
                    "new Promise(resolve => requestAnimationFrame("
                    "() => requestAnimationFrame(resolve)))"
                )
                page.screenshot(path=folder / f"{name}.png", full_page=True)

        def login(page):
            page.goto(self.live_server_url + reverse("login"))
            page.locator("#id_username").fill(self.user.username)
            page.locator("#id_password").fill("test-only-123")
            page.locator("main form button[type=submit]").click()
            page.goto(self.live_server_url)
            page.get_by_role("heading", name="Today", exact=True).wait_for()

        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.getenv("TTM_CHROMIUM_PATH"),
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            configure(context)
            page = context.new_page()
            login(page)
            # Bootstrap is an existing pinned dependency, not mocked application HTML.
            self.assertEqual(
                page.evaluate(
                    "getComputedStyle(document.documentElement).getPropertyValue('--bs-blue').trim()"
                ),
                "#0d6efd",
            )
            page.keyboard.press("Tab")
            self.assertEqual(
                page.evaluate("document.activeElement.textContent.trim()"), "Skip to content"
            )
            page.keyboard.press("Enter")
            self.assertEqual(page.evaluate("document.activeElement.id"), "main-content")
            shot(page, "today-desktop")
            self.assertTrue(
                page.get_by_role("link", name="Review release notes", exact=False).is_visible()
            )
            for width in (320, 390, 768, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                no_overflow(page)
                if width == 390:
                    shot(page, "today-mobile")
            page.goto(self.live_server_url + self.task_url)
            page.locator("#view-mode-board-btn").wait_for()
            self.assertEqual(
                page.locator("#view-mode-board-btn").get_attribute("aria-pressed"), "true"
            )
            for width in (320, 390, 768, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                no_overflow(page)
                if width == 390:
                    shot(page, "board-mobile")
            shot(page, "board-desktop")
            page.locator("#task-create-panel summary").click()
            page.locator("#id_title").fill("Unsaved full task")
            page.locator("#task-search-input").fill("Review")
            page.get_by_text("1 task found", exact=True).wait_for()
            self.assertEqual(page.locator("#id_title").input_value(), "Unsaved full task")
            self.assertTrue(page.locator("#task-create-panel").evaluate("e => e.open"))
            page.get_by_role("link", name="Clear", exact=True).click()
            page.get_by_text("3 tasks found", exact=True).wait_for()
            page.locator("#view-mode-list-btn").click()
            self.assertEqual(
                page.locator("#view-mode-list-btn").get_attribute("aria-pressed"), "true"
            )
            page.locator("#view-mode-board-btn").click()
            page.locator("#id_priority").select_option("medium")
            page.locator("#task-create-form button[type=submit]").click()
            page.get_by_role("heading", name="Unsaved full task").wait_for()
            page.locator("#id_text").fill("A synthetic comment")
            page.get_by_role("button", name="Add comment").click()
            page.get_by_text("A synthetic comment", exact=True).wait_for()
            page.goto(self.live_server_url + self.task_url)
            page.locator(".btn-toggle-quick-add[data-status=todo]").click()
            page.locator("#quick-title-todo").fill("Quick task")
            page.locator("#quick-add-form-todo button[type=submit]").click()
            page.locator("#kanban-board-view").get_by_role(
                "link", name="Quick task", exact=True
            ).wait_for()
            page.get_by_text("5 tasks found", exact=True).wait_for()
            context.close()
            native_context = browser.new_context(
                java_script_enabled=False, viewport={"width": 390, "height": 900}
            )
            configure(native_context)
            native = native_context.new_page()
            login(native)
            native.goto(self.live_server_url + self.task_url)
            self.assertTrue(native.locator("#task-list-view").is_visible())
            self.assertFalse(native.locator("#kanban-board-view").is_visible())
            native.locator("#task-search-input").fill("Quick task")
            native.get_by_role("button", name="Apply filters").click()
            native.get_by_text("1 task found", exact=True).wait_for()
            native.locator("#task-list-view").get_by_role(
                "combobox", name="Status for Quick task"
            ).select_option("done")
            native.locator("#task-list-view").get_by_role("button", name="Update status").click()
            native.get_by_role("heading", name="Quick task").wait_for()
            no_overflow(native)
            browser.close()
        self.assertEqual(Task.objects.get(title="Quick task").status, "done")

    def test_bilingual_pages_and_live_russian_kanban(self):
        """Switch languages without JS and preserve localized HTMX/real task writes."""
        from playwright.sync_api import sync_playwright

        fixture_dir = os.getenv("TTM_BOOTSTRAP_DIR")
        screenshot_dir = os.getenv("TTM_SCREENSHOT_DIR")
        args = {
            "workspace_slug": self.workspace.slug,
            "project_slug": self.project.slug,
        }
        task = Task.objects.get(title="Review release notes")
        urls = [
            "/",
            reverse("workspace-list"),
            reverse("workspace-detail", kwargs={"slug": self.workspace.slug}),
            reverse("workspace-members", kwargs={"slug": self.workspace.slug}),
            reverse("workspace-activity", kwargs={"slug": self.workspace.slug}),
            reverse("workspace-project-list", kwargs={"workspace_slug": self.workspace.slug}),
            reverse("project-detail", kwargs=args),
            self.task_url,
            reverse("task-detail", kwargs={**args, "task_slug": task.slug}),
            reverse("task-edit", kwargs={**args, "task_slug": task.slug}),
        ]

        def configure(context):
            if fixture_dir:
                fixtures = Path(fixture_dir)
                for url, file, mime in [
                    (
                        "**/bootstrap@5.3.3/dist/css/bootstrap.min.css",
                        "bootstrap-5.3.3.min.css",
                        "text/css",
                    ),
                    (
                        "**/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js",
                        "bootstrap-5.3.3.bundle.min.js",
                        "application/javascript",
                    ),
                ]:
                    context.route(
                        url,
                        lambda route, _request, path=fixtures / file, mime=mime: route.fulfill(
                            path=path, content_type=mime
                        ),
                    )

        def verify_layout(page, lang):
            self.assertEqual(page.locator("html").get_attribute("lang"), lang)
            self.assertEqual(
                page.locator(f'.ecosystem-switcher__language button[value="{lang}"]').get_attribute(
                    "aria-pressed"
                ),
                "true",
            )
            self.assertTrue(
                page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"),
                page.url,
            )
            self.assertEqual(page.locator(".ecosystem-switcher__app[aria-current=page]").count(), 1)
            self.assertTrue(
                page.locator(".ecosystem-switcher__language button").evaluate_all(
                    "buttons => buttons.every(b => b.getBoundingClientRect().height >= 44)"
                )
            )

        def capture(page, label):
            if screenshot_dir:
                folder = Path(screenshot_dir)
                folder.mkdir(parents=True, exist_ok=True)
                page.evaluate("window.scrollTo(0, 0)")
                page.evaluate(
                    "new Promise(resolve => requestAnimationFrame("
                    "() => requestAnimationFrame(resolve)))"
                )
                page.screenshot(path=folder / f"{label}.png", full_page=True)

        def login(page):
            page.goto(self.live_server_url + reverse("login"))
            page.locator("#id_username").fill(self.user.username)
            page.locator("#id_password").fill("test-only-123")
            page.locator("main form button[type=submit]").click()
            page.goto(self.live_server_url)

        def switch(page, lang):
            page.locator(f'.ecosystem-switcher__language button[value="{lang}"]').click()
            page.wait_for_load_state("domcontentloaded")
            self.assertEqual(page.locator("html").get_attribute("lang"), lang)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.getenv("TTM_CHROMIUM_PATH"),
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            context = browser.new_context(viewport={"width": 320, "height": 900}, locale="en-US")
            configure(context)
            page = context.new_page()
            page.goto(self.live_server_url)
            verify_layout(page, "en")
            page.get_by_role("heading", name="Keep team work moving.").wait_for()
            switch(page, "ru")
            verify_layout(page, "ru")
            page.get_by_role("heading", name="Командная работа без остановок.").wait_for()
            page.goto(self.live_server_url + reverse("signup"))
            page.get_by_role("heading", name="Создайте аккаунт").wait_for()
            verify_layout(page, "ru")
            login(page)
            page.get_by_role("heading", name="Сегодня", exact=True).wait_for()

            for lang in ("ru", "en"):
                switch(page, lang)
                for width in (320, 1440):
                    page.set_viewport_size({"width": width, "height": 900})
                    for url in urls:
                        response = page.goto(self.live_server_url + url)
                        self.assertEqual(response.status, 200, url)
                        verify_layout(page, lang)
                        if url in ("/", self.task_url):
                            capture(
                                page,
                                f"ttm-{'today' if url == '/' else 'board'}-{lang}-{width}",
                            )

            # Locale switch must strip explicit language override but keep other filters.
            page.goto(self.live_server_url + self.task_url + "?lang=ru&search=Review")
            page.get_by_text("Найдена 1 задача", exact=True).wait_for()
            switch(page, "en")
            self.assertIn("search=Review", page.url)
            self.assertNotIn("lang=ru", page.url)
            page.get_by_text("1 task found", exact=True).wait_for()
            switch(page, "ru")
            page.get_by_text("Найдена 1 задача", exact=True).wait_for()
            page.get_by_role("link", name="Сброс", exact=True).click()
            page.get_by_text("Найдено 3 задачи", exact=True).wait_for()
            page.locator(".btn-toggle-quick-add[data-status=todo]").click()
            page.locator("#quick-title-todo").fill("Bilingual quick task")
            page.locator("#quick-add-form-todo button[type=submit]").click()
            page.get_by_text("Найдено 4 задачи", exact=True).wait_for()
            page.get_by_text("Bilingual quick task", exact=True).first.wait_for()
            context.close()

            native_context = browser.new_context(
                java_script_enabled=False, viewport={"width": 320, "height": 900}
            )
            configure(native_context)
            native = native_context.new_page()
            native.goto(self.live_server_url)
            switch(native, "ru")
            login(native)
            native.goto(self.live_server_url + self.task_url)
            self.assertTrue(native.locator("#task-list-view").is_visible())
            native.locator("#task-search-input").fill("Bilingual quick task")
            native.get_by_role("button", name="Применить фильтры").click()
            native.get_by_text("Найдена 1 задача", exact=True).wait_for()
            native.locator("#task-list-view").get_by_role(
                "combobox", name="Статус задачи «Bilingual quick task»"
            ).select_option("done")
            native.get_by_role("button", name="Обновить статус").click()
            native.get_by_role("heading", name="Bilingual quick task").wait_for()
            verify_layout(native, "ru")
            switch(native, "en")
            native.get_by_role("heading", name="Task details").wait_for()
            verify_layout(native, "en")
            browser.close()
        self.assertEqual(Task.objects.get(title="Bilingual quick task").status, "done")
