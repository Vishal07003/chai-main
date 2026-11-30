"""Customer statement PDF: date-wise table (Date | product quantities | Total ₹)."""
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import UserProfile
from billing.customer_ledger_pdf import build_daywise, generate_customer_ledger_pdf
from billing.models import Customer


def rec(day, pid, name, qty, amount):
    return {'delivery_date': day, 'product_id': pid, 'product_name': name, 'quantity': qty, 'amount': Decimal(amount)}


class BuildDaywiseTests(TestCase):
    def test_pivot_by_date_and_product(self):
        d1, d2 = date(2026, 11, 1), date(2026, 11, 2)
        result = build_daywise([
            rec(d1, 1, 'Tea', 3, '30'), rec(d1, 2, 'Coffee', 4, '80'),
            rec(d2, 1, 'Tea', 2, '20'), rec(d1, 1, 'Tea', 1, '10'),  # second Tea delivery same day adds up
        ])
        self.assertEqual(result['products'], ['Tea', 'Coffee'])  # most delivered first
        self.assertEqual(result['rows'][0], (d1, [4, 4], Decimal('120')))
        self.assertEqual(result['rows'][1], (d2, [2, 0], Decimal('20')))
        self.assertEqual(result['totals'], ([6, 4], Decimal('140')))

    def test_many_products_fold_into_other(self):
        d = date(2026, 11, 1)
        records = [rec(d, pid, f'P{pid}', 10 - pid, '5') for pid in range(1, 9)]  # 8 products
        result = build_daywise(records, max_columns=6)
        self.assertEqual(len(result['products']), 6)
        self.assertEqual(result['products'][-1], 'Other items')
        self.assertEqual(sum(result['rows'][0][1]), sum(10 - pid for pid in range(1, 9)))  # nothing lost

    def test_no_deliveries(self):
        self.assertIsNone(build_daywise([]))


@mock.patch('chaiflow_backend.hindi.to_hindi', side_effect=lambda items: [None] * len(items))
class StatementPdfTests(TestCase):
    def test_pdf_renders_with_daywise_table(self, _):
        customer = Customer.objects.create(name='Sharma Stores', phone='9888800000')
        pdf = generate_customer_ledger_pdf(customer, {
            'period_label': 'Nov 2026', 'opening_balance': '0.00', 'total_invoiced': '140.00',
            'total_collections': '0.00', 'outstanding_balance': '140.00', 'available_credit': '0.00',
            'refund_due': '0.00', 'invoices': [], 'payments': [],
            'daywise': build_daywise([rec(date(2026, 11, 1), 1, 'Tea', 3, '30')]),
        })
        self.assertTrue(pdf.startswith(b'%PDF'))

    def test_statement_endpoint(self, _):
        owner = User.objects.create_user(username='owner', password='x')
        UserProfile.objects.create(user=owner, role='owner', phone='9000000001')
        customer = Customer.objects.create(name='Sharma Stores', phone='9888800000')
        client = APIClient()
        client.force_authenticate(owner)
        res = client.get(f'/api/v1/customers/{customer.id}/ledger-pdf/')
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.content.startswith(b'%PDF'))
        self.assertIn('BasantFoods_Statement', res['Content-Disposition'])
