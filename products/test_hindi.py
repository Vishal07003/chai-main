"""Automatic Hindi on save (Groq is replaced by a fake translator; tests never call the network)."""
import json
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import UserProfile
from billing.models import Customer
from chaiflow_backend import hindi
from products.models import Category, Product

FAKE = {'Tea': 'चाय', 'Green Tea': 'ग्रीन टी', 'Snacks': 'स्नैक्स', 'Sameer Udyog': 'समीर उद्योग', 'K-2, Bhosari': 'K-2, भोसरी'}


def fake_to_hindi(items):
    return [FAKE.get(text) for _kind, text in items]


class HindiAutoFillTests(TestCase):
    def setUp(self):
        patcher = mock.patch('chaiflow_backend.hindi.to_hindi', side_effect=fake_to_hindi)
        self.to_hindi = patcher.start()
        self.addCleanup(patcher.stop)

    def test_new_product_gets_hindi(self):
        p = Product.objects.create(name='Tea', price=Decimal('10'))
        p.refresh_from_db()
        self.assertEqual(p.name_hi, 'चाय')
        self.assertEqual(self.to_hindi.call_args[0][0], [('product', 'Tea')])

    def test_unrelated_edit_does_not_call_translator(self):
        p = Product.objects.create(name='Tea', price=Decimal('10'))
        self.to_hindi.reset_mock()
        p.price = Decimal('12')
        p.save()
        self.to_hindi.assert_not_called()

    def test_renaming_retranslates(self):
        p = Product.objects.create(name='Tea', price=Decimal('10'))
        p.name = 'Green Tea'
        p.save()
        p.refresh_from_db()
        self.assertEqual(p.name_hi, 'ग्रीन टी')

    def test_owner_typed_hindi_is_kept(self):
        p = Product.objects.create(name='Tea', price=Decimal('10'))
        p.name, p.name_hi = 'Green Tea', 'हरी चाय'
        p.save()
        p.refresh_from_db()
        self.assertEqual(p.name_hi, 'हरी चाय')

    def test_translator_failure_never_blocks_save(self):
        self.to_hindi.side_effect = lambda items: [None] * len(items)
        p = Product.objects.create(name='Tea', price=Decimal('10'))
        self.assertTrue(Product.objects.filter(pk=p.pk, name_hi='').exists())

    def test_customer_name_and_address_in_one_call(self):
        c = Customer.objects.create(name='Sameer Udyog', address='K-2, Bhosari')
        c.refresh_from_db()
        self.assertEqual((c.name_hi, c.address_hi), ('समीर उद्योग', 'K-2, भोसरी'))
        self.assertEqual(self.to_hindi.call_count, 1)

    def test_update_fields_save_persists_hindi(self):
        cat = Category.objects.create(name='Other')  # not in FAKE -> stays empty
        cat.name = 'Snacks'
        cat.save(update_fields=['name'])
        cat.refresh_from_db()
        self.assertEqual(cat.name_hi, 'स्नैक्स')

    def test_fill_hindi_command_fills_only_blanks(self):
        self.to_hindi.side_effect = lambda items: [None] * len(items)
        blank = Product.objects.create(name='Tea', price=Decimal('10'))
        typed = Product.objects.create(name='Green Tea', name_hi='हरी चाय', price=Decimal('10'))
        self.to_hindi.side_effect = fake_to_hindi
        call_command('fill_hindi', stdout=StringIO())
        blank.refresh_from_db()
        typed.refresh_from_db()
        self.assertEqual(blank.name_hi, 'चाय')
        self.assertEqual(typed.name_hi, 'हरी चाय')

    def test_api_returns_hindi_to_the_app(self):
        owner = User.objects.create_user(username='owner', password='x')
        UserProfile.objects.create(user=owner, role='owner', phone='9000000001')
        client = APIClient()
        client.force_authenticate(owner)
        res = client.post('/api/v1/products/items/', {'name': 'Tea', 'price': '10.00'}, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['name_hi'], 'चाय')


class ToHindiParsingTests(TestCase):
    """The real to_hindi: bad or mismatched replies must turn into None, not exceptions."""

    def run_with_reply(self, content):
        reply = json.dumps({'choices': [{'message': {'content': content}}]}).encode()
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = reply
        with mock.patch.object(hindi, 'ENABLED', True), \
                mock.patch.dict('os.environ', {'GROQ_API_KEY': 'test'}), \
                mock.patch('urllib.request.urlopen', return_value=response):
            return hindi.to_hindi([('product', 'Tea'), ('product', 'Coffee')])

    def test_good_reply(self):
        self.assertEqual(self.run_with_reply('{"hindi": ["चाय", "कॉफ़ी"]}'), ['चाय', 'कॉफ़ी'])

    def test_wrong_length_reply(self):
        self.assertEqual(self.run_with_reply('{"hindi": ["चाय"]}'), [None, None])

    def test_garbage_reply(self):
        self.assertEqual(self.run_with_reply('not json'), [None, None])

    def test_no_key_means_no_call(self):
        with mock.patch.object(hindi, 'ENABLED', True), mock.patch.dict('os.environ', {'GROQ_API_KEY': ''}), \
                mock.patch('urllib.request.urlopen') as urlopen:
            self.assertEqual(hindi.to_hindi([('product', 'Tea')]), [None])
            urlopen.assert_not_called()
