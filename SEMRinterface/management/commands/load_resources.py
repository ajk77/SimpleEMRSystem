import os

from django.conf import settings
from django.core.management.base import BaseCommand

from SEMRinterface.models import Study
from SEMRinterface.services import import_study, list_study_ids


class Command(BaseCommand):
    help = 'Import users, assignments, steps, and stored result lines into SQLite. Chart JSON stays on disk.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--reset',
            action='store_true',
            help='Delete existing studies before importing. Admin accounts are kept.',
        )

    def handle(self, *args, **options):
        root = os.path.join(getattr(settings, 'BASE_DIR', os.getcwd()), 'resources')
        if options['reset']:
            self.stdout.write('Clearing existing studies...')
            Study.objects.all().delete()
            self.stdout.write(self.style.SUCCESS('Existing studies cleared.'))

        study_ids = list_study_ids(root)
        if not study_ids:
            self.stdout.write(self.style.WARNING('No studies found in resources directory.'))
            return

        password = os.environ.get('SEMR_PARTICIPANT_PASSWORD') or None
        self.stdout.write(f'Found {len(study_ids)} studies to process.')
        for study_id in study_ids:
            try:
                imported = import_study(study_id, root=root, participant_password=password)
                self.stdout.write(
                    f"  ✓ {study_id}: result lines imported this run: {imported['results']}"
                )
            except Exception as exc:
                self.stdout.write(self.style.ERROR(f'  ✗ Failed to load study {study_id}: {exc}'))

        self.stdout.write(self.style.SUCCESS('Data loading completed.'))
