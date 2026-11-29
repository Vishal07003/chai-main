"""
Delivery partner places an order for an existing customer (mobile "New order" screen),
and role checks on the customer / company / invoice endpoints.
"""
from decimal import Decimal
from django.test import TestCase
from django.contrib.auth.models import User
from rest_framework.test import APIClient
from accounts.models import UserProfile
from billing.models import Customer
from products.models import Product, Category
from deliveries.models import DeliveryPartner, Delivery
from orders.models import Order, PriceOverrideRequest


class PartnerPlacesOrderTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='owner', password='x')
        UserProfile.objects.create(user=self.owner, role='owner', phone='9000000001')

        self.partner_user = User.objects.create_user(username='partner', password='x')
        UserProfile.objects.create(user=self.partner_user, role='delivery', phone='9000000002')
        DeliveryPartner.objects.create(
            user=self.partner_user, name='Ramesh', phone='9000000002', vehicle_type='Bike', is_active=True
        )

        self.customer_user = User.objects.create_user(username='shopper', password='x')
        UserProfile.objects.create(user=self.customer_user, role='customer', phone='9000000003')

        self.customer = Customer.objects.create(name='Sharma Stores', phone='9888800000', address='MG Road')
        cat = Category.objects.create(name='Snacks')
        self.samosa = Product.objects.create(name='Samosa', price=Decimal('15.00'), category=cat, is_available=True)

    def client_for(self, user):
        c = APIClient()
        c.force_authenticate(user=user)
        return c

    def place_order(self, user, **item_extra):
        return self.client_for(user).post('/api/v1/orders/', {
            'customer_id': self.customer.id,
            'delivery_address': self.customer.address,
            'items': [{'product_id': self.samosa.id, 'quantity': 4, **item_extra}],
        }, format='json')

    def test_partner_order_is_assigned_to_them_at_server_price(self):
        res = self.place_order(self.partner_user)
        self.assertEqual(res.status_code, 201, res.data)
        order = Order.objects.get(id=res.data['id'])
        self.assertEqual(order.total_amount, Decimal('60.00'))
        delivery = Delivery.objects.get(order=order)
        self.assertEqual(delivery.driver, self.partner_user)
        self.assertEqual(delivery.status, 'assigned')

        # It shows up in the partner's own delivery list (the "Today" screen).
        listed = self.client_for(self.partner_user).get('/api/v1/deliveries/')
        rows = listed.data['results'] if isinstance(listed.data, dict) else listed.data
        self.assertIn(delivery.id, [r['id'] for r in rows])

    def test_partner_cannot_set_their_own_price(self):
        res = self.place_order(self.partner_user, requested_price='5.00')
        self.assertEqual(res.status_code, 201, res.data)
        order = Order.objects.get(id=res.data['id'])
        self.assertEqual(order.total_amount, Decimal('60.00'))
        self.assertFalse(PriceOverrideRequest.objects.filter(order=order).exists())

    def test_partner_can_search_customers_but_sees_no_money_data(self):
        res = self.client_for(self.partner_user).get('/api/v1/customers/', {'search': 'sharma'})
        self.assertEqual(res.status_code, 200)
        rows = res.data['results'] if isinstance(res.data, dict) else res.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(set(rows[0].keys()), {'id', 'name', 'name_hi', 'phone', 'address', 'address_hi'})

    def test_partner_cannot_change_customers_or_read_their_finances(self):
        c = self.client_for(self.partner_user)
        url = f'/api/v1/customers/{self.customer.id}/'
        self.assertEqual(c.patch(url, {'name': 'X'}, format='json').status_code, 403)
        self.assertEqual(c.delete(url).status_code, 403)
        self.assertEqual(c.post('/api/v1/customers/', {'name': 'New'}, format='json').status_code, 403)
        self.assertEqual(c.get(url + 'ledger/').status_code, 403)
        self.assertEqual(c.get(url + 'summary/').status_code, 403)
        self.assertTrue(Customer.objects.filter(id=self.customer.id, name='Sharma Stores').exists())

    def test_customer_accounts_cannot_read_business_data(self):
        c = self.client_for(self.customer_user)
        for url in ('/api/v1/customers/', '/api/v1/billing/customers/', '/api/v1/billing/companies/', '/api/v1/billing/invoices/'):
            self.assertEqual(c.get(url).status_code, 403, url)

    def test_owner_still_has_full_customer_access(self):
        res = self.client_for(self.owner).get(f'/api/v1/customers/{self.customer.id}/')
        self.assertEqual(res.status_code, 200)
        self.assertIn('total_pending_amount', res.data)
