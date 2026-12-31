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
            page.locator("form button[type=submit]").click()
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
