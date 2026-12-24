import json

from django.core.management.base import BaseCommand, CommandError

from core.agent import task_payload, update_task_for_agent
from core.exceptions import DomainError


class Command(BaseCommand):
    help = "Update an existing task through Django domain services."

    def add_arguments(self, parser):
        parser.add_argument("--actor", required=True, help="Username or email for the acting user.")
        parser.add_argument(
            "--workspace", required=True, help="Workspace id:<pk> ref from listing or preview."
        )
        parser.add_argument(
            "--project", required=True, help="Project id:<pk> reference from listing or preview."
        )
        parser.add_argument(
            "--task", required=True, help="Task id:<pk> reference from listing or preview."
        )
        parser.add_argument("--title", help="Optional new title.")
        parser.add_argument("--description", help="Optional new description.")
        parser.add_argument("--priority", help="Optional new priority.")
        parser.add_argument("--due-date", dest="due_date", help="Optional YYYY-MM-DD due date.")
        parser.add_argument("--assignee", help="Optional assignee id:<pk> (empty to clear).")
        parser.add_argument("--status", help="Optional new status.")

    def handle(self, *args, **options):
        try:
            task = update_task_for_agent(
                actor_ref=options["actor"],
                workspace_ref=options["workspace"],
                project_ref=options["project"],
                task_ref=options["task"],
                title=options["title"],
                description=options["description"],
                priority=options["priority"],
                due_date=options["due_date"],
                assignee_ref=options["assignee"],
                status=options["status"],
            )
        except DomainError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                task_payload(task),
                indent=2,
            )
        )
