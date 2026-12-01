import os

from django.core.management.base import BaseCommand

from SEMRinterface.models import User


class Command(BaseCommand):
    help = (
        'Create a staff admin from SEMR_ADMIN_USERNAME and SEMR_ADMIN_PASSWORD. '
        'Does nothing when either variable is unset. Does not change an existing password.'
    )

    def handle(self, *args, **options):
        username = os.environ.get('SEMR_ADMIN_USERNAME', '').strip()
        password = os.environ.get('SEMR_ADMIN_PASSWORD', '')
        if not username or not password:
            self.stdout.write(
                'SEMR_ADMIN_USERNAME and SEMR_ADMIN_PASSWORD are not both set. '
                'No admin account was created.'
            )
            return

        user = User.objects.filter(username=username).first()
        if user is None:
            user = User.objects.create_user(username=username, password=password)
            user.is_staff = True
            user.is_superuser = True
            user.study = None
            user.user_id = ''
            user.save()
            self.stdout.write(self.style.SUCCESS(f'Created admin account {username}.'))
            return

        if not user.is_staff:
            self.stdout.write(self.style.WARNING(
                f'{username} already exists and is not an admin. No change was made.'
            ))
            return

        self.stdout.write(
            f'Admin account {username} already exists. Password was left unchanged.'
        )
