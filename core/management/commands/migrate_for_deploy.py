from django.core.management.commands.migrate import Command as MigrateCommand
from django.db import connections


class Command(MigrateCommand):
    help = "Run migrations with a bounded PostgreSQL lock wait during deployment."

    def handle(self, *args, **options):
        database = connections[options["database"]]
        if database.vendor != "postgresql":
            return super().handle(*args, **options)

        try:
            # This exact connection is reused by Django's MigrationExecutor. Scope the
            # timeout to the migration session, not the subsequent web workers.
            with database.cursor() as cursor:
                cursor.execute("SET lock_timeout = '2s'")
            return super().handle(*args, **options)
        finally:
            database.close()
