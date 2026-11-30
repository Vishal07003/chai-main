"""
Read-only check to run on the live server BEFORE deploying calendar-month billing (and once more after).

    python check_monthly_billing.py      (from the folder with manage.py)

Needs only this file: it works with the old code too, and never changes data.
It lists delivered, unbilled orders that monthly billing would miss under the new rule
(bills cover the 1st to the last day of the month, India time).
"""
import os
from zoneinfo import ZoneInfo

INDIA = ZoneInfo('Asia/Kolkata')


def find_orders():
    """Returns (missed, waiting, no_customer): lists of (order, 'YYYY-MM', [customers])."""
    from billing.models import Customer, Invoice
    from orders.models import Order

    by_company = {}
    for c in Customer.objects.exclude(company=None):
        by_company.setdefault(c.company_id, []).append(c)
    billed = set(Invoice.objects.filter(billing_type='monthly').exclude(status='void')
                 .values_list('customer_id', 'billing_period'))

    missed, waiting, no_customer = [], [], []
    orders = (Order.objects.filter(status='delivered', invoice__isnull=True, order_billing__isnull=True)
              .select_related('customer_profile').prefetch_related('items').order_by('id'))
    for order in orders:
        day = order.scheduled_delivery_date or order.created_at.astimezone(INDIA).date()
        month = f'{day:%Y-%m}'
        # Same matching as monthly billing: the order's customer, or any customer of its company
        customers = {c.id: c for c in by_company.get(order.company_id, [])}
        if order.customer_profile:
            customers[order.customer_profile_id] = order.customer_profile
        row = (order, month, list(customers.values()))
        if not customers:
            no_customer.append(row)
        elif all((cid, month) in billed for cid in customers):
            missed.append(row)  # every possible bill for that month already exists
        else:
            waiting.append(row)
    return missed, waiting, no_customer


def main():
    from django.db.models import Max, Q
    from billing.models import Customer

    print('Customers whose billing day is not the 1st:')
    customers = Customer.objects.exclude(billing_cycle_day=1).annotate(last=Max(
        'invoices__billing_period',
        filter=Q(invoices__billing_type='monthly') & ~Q(invoices__status='void'))).order_by('id')
    for c in customers:
        print(f'  #{c.id} {c.name}: day {c.billing_cycle_day}, last monthly bill: {c.last or "none"}')
    if not customers:
        print('  none')

    titles = (
        'MISSED: that month already has a bill, so these need to be billed separately',
        'OK: will be billed when the bill for that month is made',
        'NO CUSTOMER: monthly billing cannot pick these up',
    )
    for title, rows in zip(titles, find_orders()):
        print(f'\n{title}: {len(rows)} order(s)')
        for order, month, who in rows:
            value = sum(i.price * i.quantity for i in order.items.all())
            names = ', '.join(f'#{c.id} {c.name}' for c in who) or '-'
            print(f'  Order #{order.id}  {month}  {names}  ordered value Rs. {value}')


if __name__ == '__main__':
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'chaiflow_backend.settings')
    import django
    django.setup()
    from django.db import connection
    if connection.vendor == 'sqlite':
        with connection.cursor() as cursor:
            cursor.execute('PRAGMA query_only = ON')  # the database itself refuses any write
    main()
