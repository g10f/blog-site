from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from blogsite.base.editors import get_or_create_collection, set_event_editor_group


class Command(BaseCommand):
    help = ("Creates or updates the group of the event editors with the rights of blogsite/base/editors.py: speakers "
            "and event templates, and pictures for them, nothing else. Only for an instance with one site. This is a "
            "reset: rights the group had before and not in this list are removed and listed as REMOVED.")

    def add_arguments(self, parser):
        parser.add_argument("--group", required=True, help="name of the group, e.g. Seminarverwaltung")
        parser.add_argument("--role", required=True, help="role in Keycloak, e.g. Seminarverwaltung")
        parser.add_argument("--collection", default="Root", help="collection for the pictures, default 'Root'")

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            done = set_event_editor_group(options["group"], options["role"],
                                          get_or_create_collection(options["collection"]))
        except ValueError as error:
            raise CommandError(str(error))
        for line in done:
            self.stdout.write(line)
