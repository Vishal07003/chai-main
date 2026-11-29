"""
Fill missing Hindi (name_hi / address_hi) for existing products, categories and customers.

    python manage.py fill_hindi            # fill only empty Hindi fields
    python manage.py fill_hindi --dry-run  # show what would change

Safe to re-run (e.g. from a daily scheduled task): rows that already have Hindi are skipped,
so owner-typed Hindi is never replaced.
"""
from django.core.management.base import BaseCommand

from billing.models import Customer
from chaiflow_backend import hindi
from products.models import Category, Product

BATCH = 25


class Command(BaseCommand):
    help = 'Fill missing Hindi names/addresses using the configured translator (Groq).'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, dry_run=False, **options):
        total = 0
        for model in (Category, Product, Customer):
            for src, (hi, kind) in model.HINDI_FIELDS.items():
                rows = list(model.objects.filter(**{hi: ''}).exclude(**{src: ''}).only('pk', src, hi))
                for start in range(0, len(rows), BATCH):
                    chunk = rows[start:start + BATCH]
                    values = hindi.to_hindi([(kind, getattr(r, src)) for r in chunk])
                    for row, value in zip(chunk, values):
                        if not value:
                            continue
                        total += 1
                        self.stdout.write(f'{model.__name__}.{hi}: {getattr(row, src)!r} -> {value}')
                        if not dry_run:
                            # queryset update: skips save(), so no second translation call
                            model.objects.filter(pk=row.pk).update(**{hi: value})
        self.stdout.write(self.style.SUCCESS(f'{"Would fill" if dry_run else "Filled"} {total} field(s).'))
