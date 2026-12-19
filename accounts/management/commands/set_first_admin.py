from typing import Any

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils.translation import gettext as _

from accounts.services import set_first_admin


class Command(BaseCommand):
    help = _("Appoint the first administrator by Discord ID.")

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("discord_id", help=_("Numeric Discord user ID"))

    def handle(self, *args: Any, **options: Any) -> str:
        discord_id = options["discord_id"]
        if not discord_id.isascii() or not discord_id.isdecimal():
            raise CommandError(_("Enter a numeric Discord user ID."))
        try:
            user = set_first_admin(discord_id)
        except ValidationError as exc:
            raise CommandError(exc.message) from exc
        return self.style.SUCCESS(_("User #%(pk)s is now an administrator.") % {"pk": user.pk})
