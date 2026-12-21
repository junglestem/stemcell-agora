from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.moab.semantics.ossie import OssieError, emit


class Command(BaseCommand):
    help = "Compile one integration pack's wiki into Apache Ossie YAML. The wiki stays the source. This writes an export."

    def add_arguments(self, parser):
        parser.add_argument("integration")
        parser.add_argument("--output", help="Write the YAML to this path. Otherwise print it.")

    def handle(self, *args, **options):
        try:
            text = emit(options["integration"])
        except OssieError as exc:
            raise CommandError(str(exc)) from exc
        output = options["output"]
        if output:
            Path(output).write_text(text)
            return
        self.stdout.write(text, ending="")
