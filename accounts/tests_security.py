"""Security regression tests: each one is an attack or crash that worked before it was fixed."""
import io
import json
import os
import subprocess
import sys
import tempfile
from datetime import date, datetime, time, timedelta, timezone as timezone_utc
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from accounts.models import OtpSession, UserProfile
from accounts.otp_service import OtpProviderService
from billing.models import Company, Customer, CustomerDeliveryRecord, CustomerProductPrice, Payment
from deliveries.models import Delivery, DeliveryLocationLog, DeliveryPartner, DeliverySchedule
from notifications.models import NotificationLog
from orders.models import (
    DailyDeliverySchedule, DailyDeliveryScheduleSlot, Order, OrderItem, PriceOverrideRequest, RecurringOrder,
)
from products.models import Category, Product


class SecurityTests(TestCase):
    def setUp(self):
        self.owner = self._user('owner', 'owner', '9000000001')
        self.driver = self._user('driver', 'delivery', '9000000002')
        self.shopper = self._user('shopper', 'customer', '9000000003')
        self.partner = DeliveryPartner.objects.create(user=self.driver, name='Driver', phone='9000000002')
        self.victim = Customer.objects.create(name='Victim Cafe', phone='9000000009', address='Secret Street')
        self.other = Customer.objects.create(name='Other Cafe', phone='9000000008')
        self.chai = Product.objects.create(
            name='Chai', category=Category.objects.create(name='Tea'), price=Decimal('20.00'),
            cost_price=Decimal('7.77'))
        self.samosa = Product.objects.create(name='Samosa', category=self.chai.category, price=Decimal('15.00'))
        self.order = Order.objects.create(
            customer=self.owner, customer_profile=self.victim, status='pending',
            total_amount=Decimal('40.00'), delivery_address='Secret Street')
        OrderItem.objects.create(order=self.order, product=self.chai, quantity=2, price=Decimal('20.00'))
        self.delivery = Delivery.objects.create(order=self.order, driver=self.driver, status='assigned')

    def _user(self, name, role, phone):
        user = User.objects.create_user(username=name, password='Password123!')
        UserProfile.objects.create(user=user, role=role, phone=phone)
        return user

    def api(self, user=None):
        client = APIClient(raise_request_exception=False)
        if user:
            client.force_authenticate(user=user)
        return client

    def items(self, **extra):
        return [{'product_id': self.chai.id, 'quantity': 1, **extra}]

    # --- Login -----------------------------------------------------------

    @override_settings(OTP_MOCK_MODE=False, TWOFACTOR_API_KEY='', OTP_API_KEY='')
    def test_fixed_code_never_works_without_mock_mode(self):
        with mock.patch.dict(os.environ, {'TWOFACTOR_API_KEY': '', 'OTP_API_KEY': ''}):
            res = self.api().post('/api/v1/auth/request-otp/', {'phone': '9000000001'}, format='json')
            self.assertNotEqual(res.status_code, 200)
            OtpSession.objects.create(
                phone='9000000001', session_id='s1', otp_hash=OtpProviderService.hash_otp('555555'),
                expires_at=timezone.now() + timedelta(minutes=5))
            res = self.api().post(
                '/api/v1/auth/verify-otp/', {'phone': '9000000001', 'otp': '123456'}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_otp_requests_per_phone_are_limited(self):
        for _ in range(10):
            self.assertTrue(OtpProviderService.send_otp('9000000001')['success'])
            OtpSession.objects.update(created_at=timezone.now() - timedelta(minutes=2))
        self.assertFalse(OtpProviderService.send_otp('9000000001')['success'])
        # Only the newest code may be usable
        self.assertEqual(OtpSession.objects.filter(expires_at__gt=timezone.now()).count(), 1)

    def test_login_endpoints_are_throttled_by_ip(self):
        self.addCleanup(cache.clear)
        rates = {'otp_send': '2/hour', 'otp_verify': '2/hour', 'login': '2/hour'}
        urls = [
            '/api/v1/auth/token/', '/api/v1/auth/request-otp/', '/api/v1/auth/delivery/request-otp/',
            '/api/v1/accounts/otp/send/', '/api/v1/accounts/otp/resend/', '/api/v1/auth/verify-otp/',
            '/api/v1/auth/delivery/verify-otp/', '/api/v1/accounts/otp/verify/',
        ]
        with mock.patch.object(ScopedRateThrottle, 'THROTTLE_RATES', rates):
            for url in urls:
                cache.clear()
                codes = [self.api().post(url, {}, format='json').status_code for _ in range(3)]
                self.assertNotIn(429, codes[:2], url)
                self.assertEqual(codes[2], 429, url)

    def test_deactivated_user_cannot_use_legacy_otp_login(self):
        User.objects.filter(id=self.driver.id).update(is_active=False)
        session = OtpProviderService.send_otp('9000000002')['session_id']
        res = self.api().post('/api/v1/accounts/otp/verify/', {
            'phone': '9000000002', 'session_id': session, 'otp': '123456'}, format='json')
        self.assertEqual(res.status_code, 403)

    def test_phone_cannot_be_claimed_without_proof(self):
        res = self.api(self.shopper).patch('/api/v1/accounts/profile/', {'phone': '9000000009'}, format='json')
        self.assertEqual(res.status_code, 400)
        # Sending the unchanged number with other fields still works
        res = self.api(self.shopper).patch(
            '/api/v1/accounts/profile/', {'phone': '9000000003', 'address': 'New'}, format='json')
        self.assertEqual(res.status_code, 200)
        # A different spelling of a registered number is still a duplicate, even for the owner
        res = self.api(self.owner).patch('/api/v1/accounts/profile/', {'phone': '+919000000003'}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_unverified_account_is_not_linked_to_customer_by_phone(self):
        attacker = self._user('attacker', 'customer', self.victim.phone)
        data = {
            'customer_id': self.victim.id, 'delivery_partner_id': self.partner.id, 'delivery_time': '09:00',
            'start_date': date.today().isoformat(), 'items': self.items(),
        }
        res = self.api(self.owner).post('/api/v1/orders/schedules/', data, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertNotEqual(DailyDeliverySchedule.objects.get().customer_user, attacker)
        res = self.api(self.owner).post('/api/v1/orders/recurring/', {
            'customer_id': self.victim.id, 'delivery_address': 'A', 'frequency': 'daily',
            'items': self.items()}, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertNotEqual(RecurringOrder.objects.get().customer, attacker)

    # --- Orders and prices -----------------------------------------------

    def test_requester_cannot_approve_own_discount(self):
        req = PriceOverrideRequest.objects.create(
            order=self.order, order_item=self.order.items.get(), product=self.chai,
            standard_price=Decimal('20'), requested_price=Decimal('1'),
            discount_amount=Decimal('38'), quantity=2, reason='x', status='PENDING', requested_by=self.shopper)
        url = f'/api/v1/orders/price-overrides/{req.id}/'
        self.api(self.shopper).patch(url, {'status': 'APPROVED', 'requested_price': '0.01'}, format='json')
        req.refresh_from_db()
        self.assertEqual((req.status, req.requested_price), ('PENDING', Decimal('1.00')))
        res = self.api(self.owner).post(url + 'review/', {'decision': 'APPROVED'}, format='json')
        self.assertEqual(res.status_code, 200)

    def test_customer_cannot_order_as_another_customer(self):
        company = Company.objects.create(name='Victim Co', phone='9000000007')
        for extra in ({'customer_id': self.victim.id}, {'company_id': company.id},
                      {'delivery_partner_id': self.partner.id}):
            res = self.api(self.shopper).post(
                '/api/v1/orders/', {'delivery_address': 'A', 'items': self.items(), **extra}, format='json')
            self.assertEqual(res.status_code, 400, extra)

    def test_customer_cannot_attach_customer_profile_while_cancelling(self):
        mine = Order.objects.create(customer=self.shopper, delivery_address='A', total_amount=0)
        res = self.api(self.shopper).patch(
            f'/api/v1/orders/{mine.id}/', {'status': 'cancelled', 'customer_profile': self.victim.id}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertNotIn('Victim', str(res.data))

    def test_driver_cannot_set_price_or_move_order(self):
        url = f'/api/v1/orders/{self.order.id}/'
        res = self.api(self.driver).patch(url, {'customer_profile': self.other.id}, format='json')
        self.assertEqual(res.status_code, 403)
        res = self.api(self.driver).patch(url, {'items': self.items(requested_price='0.01')}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.order.items.get().price, Decimal('20.00'))
        # The owner can still set a price, but never a negative one
        res = self.api(self.owner).patch(url, {'items': self.items(requested_price='18.00')}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.order.items.get().price, Decimal('18.00'))
        # A driver changing the quantity keeps the price the owner agreed
        res = self.api(self.driver).patch(
            url, {'items': [{'product_id': self.chai.id, 'quantity': 3}]}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.order.items.get().price, Decimal('18.00'))
        res = self.api(self.owner).patch(url, {'items': self.items(requested_price='-1')}, format='json')
        self.assertEqual(res.status_code, 400)

    def _schedule(self):
        schedule = DailyDeliverySchedule.objects.create(
            customer_profile=self.victim, customer_user=self.owner, delivery_partner=self.partner,
            delivery_time=time(9), start_date=date.today(), weekdays='0,1,2,3,4,5,6')
        DailyDeliveryScheduleSlot.objects.create(
            schedule=schedule, delivery_time=time(9), product=self.chai, quantity=1, unit_price=Decimal('18.00'))
        return schedule

    def test_driver_cannot_set_schedule_prices(self):
        schedule = self._schedule()
        CustomerProductPrice.objects.create(
            customer=self.victim, product=self.samosa, custom_price=Decimal('12.00'))
        slots = [
            {'delivery_time': '09:00', 'product_id': p.id, 'quantity': 2, 'unit_price': '0.01'}
            for p in (self.chai, self.samosa)
        ]
        url = f'/api/v1/orders/schedules/{schedule.id}/'
        calls = (
            lambda: self.api(self.driver).post(url + 'update-slots/', {'slots': slots}, format='json'),
            lambda: self.api(self.driver).patch(url, {'slots': slots}, format='json'),
        )
        for call in calls:
            res = call()
            self.assertEqual(res.status_code, 200, res.data)
            prices = dict(schedule.slots.values_list('product_id', 'unit_price'))
            # Existing product keeps the agreed price; a new one uses the customer's price list
            self.assertEqual(prices, {self.chai.id: Decimal('18.00'), self.samosa.id: Decimal('12.00')})

    def test_bad_slot_values_are_rejected(self):
        url = f'/api/v1/orders/schedules/{self._schedule().id}/update-slots/'
        for bad in ({'quantity': -5}, {'quantity': 'abc'}, {'delivery_time': 'later'}, {'unit_price': '-1'}):
            slot = {'delivery_time': '09:00', 'product_id': self.chai.id, 'quantity': 1, **bad}
            res = self.api(self.owner).post(url, {'slots': [slot]}, format='json')
            self.assertEqual(res.status_code, 400, bad)

    def test_only_owner_manages_recurring_orders(self):
        data = {'customer_id': self.victim.id, 'frequency': 'daily', 'items': self.items(unit_price='0.01')}
        for user in (self.shopper, self.driver):
            res = self.api(user).post('/api/v1/orders/recurring/', data, format='json')
            self.assertEqual(res.status_code, 403)
        self.assertEqual(self.api(self.shopper).get('/api/v1/orders/recurring/').status_code, 200)

    def test_failed_notification_does_not_crash_order_edit(self):
        with mock.patch('notifications.services.NotificationService.send_to_role', side_effect=RuntimeError):
            res = self.api(self.driver).patch(
                f'/api/v1/orders/{self.order.id}/', {'notes': 'Call first'}, format='json')
        self.assertEqual(res.status_code, 200)

    # --- Deliveries ------------------------------------------------------

    def test_route_schedules_are_private(self):
        row = DeliverySchedule.objects.create(
            title='R', customer_name='Victim Cafe', address='Secret Street', partner=self.partner)
        DeliverySchedule.objects.create(title='H', customer_name='X', address='Y')
        url = f'/api/v1/deliveries/schedules/{row.id}/'
        self.assertEqual(self.api(self.shopper).get('/api/v1/deliveries/schedules/').data, [])
        self.assertIn(self.api(self.shopper).delete(url).status_code, (403, 404))
        self.assertEqual(self.api(self.driver).delete(url).status_code, 403)
        seen = [r['id'] for r in self.api(self.driver).get('/api/v1/deliveries/schedules/').data]
        self.assertEqual(seen, [row.id])
        self.assertEqual(len(self.api(self.owner).get('/api/v1/deliveries/schedules/').data), 2)

    def test_driver_cannot_change_own_account_controls(self):
        url = f'/api/v1/deliveries/partners/{self.partner.id}/'
        for data in ({'is_active': False}, {'phone': '9000000077'}):
            self.assertEqual(self.api(self.driver).patch(url, data, format='json').status_code, 403, data)
        self.api(self.driver).patch(url, {'user': self.owner.id}, format='json')
        self.partner.refresh_from_db()
        self.assertEqual(self.partner.user, self.driver)
        self.assertEqual(self.api(self.driver).delete(url).status_code, 403)
        self.assertEqual(self.api(self.driver).patch(url, {'status': 'BUSY'}, format='json').status_code, 200)

    def test_deleted_partner_loses_access_and_can_be_added_again(self):
        url = '/api/v1/deliveries/partners/'
        self.assertEqual(self.api(self.owner).delete(f'{url}{self.partner.id}/').status_code, 204)
        self.driver.refresh_from_db()
        self.assertFalse(self.driver.is_active)
        res = self.api(self.owner).post(
            url, {'name': 'Driver', 'phone': '9000000002', 'vehicle_type': 'Scooter'}, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.driver.refresh_from_db()
        self.assertTrue(self.driver.is_active)

    def test_delivered_quantities_are_validated_and_locked(self):
        url = f'/api/v1/deliveries/{self.delivery.id}/record-delivered-quantities/'

        def send(user, product=self.chai.id, qty=1):
            return self.api(user).post(
                url, {'items': [{'product_id': product, 'delivered_quantity': qty}]}, format='json').status_code

        for qty in (-1, 'abc', None):
            self.assertEqual(send(self.driver, qty=qty), 400, qty)
        for product in (999999, None):
            self.assertEqual(send(self.driver, product=product), 400, product)
        # A product that isn't on the order is allowed (added at the door), unless it's unavailable
        Product.objects.filter(id=self.samosa.id).update(is_available=False)
        self.assertEqual(send(self.driver, product=self.samosa.id), 400)
        self.assertEqual(send(self.driver), 200)
        Delivery.objects.filter(id=self.delivery.id).update(status='delivered')
        self.assertEqual(send(self.driver, qty=50), 400)

    def test_location_pings_are_validated_and_keep_their_time(self):
        url = f'/api/v1/deliveries/{self.delivery.id}/location-ping/'
        for data in ({'latitude': 'abc', 'longitude': 1}, {'latitude': 999, 'longitude': 1},
                     {'latitude': 'nan', 'longitude': 1}, {'latitude': 1, 'longitude': 1, 'speed': 'fast'},
                     {'pings': ['oops']}):
            self.assertEqual(self.api(self.driver).post(url, data, format='json').status_code, 400, data)
        res = self.api(self.driver).post(
            url, {'latitude': 12.9, 'longitude': 77.5, 'recorded_at': '2026-11-01T10:00:00Z'}, format='json')
        self.assertEqual(res.status_code, 201)
        self.assertEqual(DeliveryLocationLog.objects.get().recorded_at.isoformat(), '2026-11-01T10:00:00+00:00')

    # --- Billing, products, notifications --------------------------------

    def test_delivery_record_cannot_be_edited_outside_audited_correction(self):
        record = CustomerDeliveryRecord.objects.create(
            customer=self.victim, delivery=self.delivery, order=self.order, product=self.chai, product_name='Chai',
            quantity=2, rate=Decimal('20'), amount=Decimal('40'), delivery_date=date.today(),
            delivered_at=timezone.now(), delivery_partner=self.driver)
        url = f'/api/v1/billing/delivery-records/{record.id}/'
        for user in (self.driver, self.owner):
            res = self.api(user).patch(url, {'amount': '1.00', 'is_billed': True}, format='json')
            self.assertIn(res.status_code, (403, 405))
        record.refresh_from_db()
        self.assertEqual((record.amount, record.is_billed), (Decimal('40.00'), False))
        res = self.api(self.owner).post(
            url + 'correct/', {'quantity': 1, 'rate': '20', 'reason': 'Spilled'}, format='json')
        self.assertEqual(res.status_code, 200)

    def test_invalid_payment_amounts_are_rejected(self):
        company = Company.objects.create(name='Co', phone='9000000006')
        for url in (f'/api/v1/billing/customers/{self.victim.id}/collect-payment/',
                    f'/api/v1/billing/companies/{company.id}/collect-payment/',
                    f'/api/v1/billing/companies/{company.id}/adjustments/'):
            for amount in ('abc', 'NaN', 'Infinity', '-5', '0', None):
                res = self.api(self.owner).post(
                    url, {'amount': amount, 'adjustment_type': 'CREDIT', 'reason': 'x'}, format='json')
                self.assertEqual(res.status_code, 400, (url, amount))
        self.assertEqual(Payment.objects.count(), 0)

    def test_reversed_payment_is_not_counted_as_paid(self):
        Payment.objects.create(customer=self.victim, amount=Decimal('100'), method='cash')
        Payment.objects.create(customer=self.victim, amount=Decimal('50'), method='cash', is_reversed=True)
        res = self.api(self.owner).get(f'/api/v1/billing/customers/{self.victim.id}/summary/')
        self.assertEqual(Decimal(res.data['total_paid']), Decimal('100'))

    def test_cost_price_is_owner_only(self):
        url = f'/api/v1/products/items/{self.chai.id}/'
        for user in (None, self.shopper, self.driver):
            self.assertNotIn('cost_price', self.api(user).get(url).data)
        self.assertEqual(self.api(self.owner).get(url).data['cost_price'], '7.77')
        self.assertNotIn('7.77', json.dumps(self.api(self.driver).get('/api/v1/orders/').data, default=str))

    def test_upload_must_be_a_real_image(self):
        url = '/api/v1/products/upload-image/'
        fake = SimpleUploadedFile('x.jpg', b'<script>alert(1)</script>', content_type='image/jpeg')
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=tmp):
            self.assertEqual(self.api(self.owner).post(url, {'image': fake}).status_code, 400)
            formats = (('JPEG', '.jpg', {}), ('PNG', '.png', {}), ('WEBP', '.webp', {}), ('GIF', '.gif', {}),
                       ('MPO', '.jpg', {'save_all': True, 'append_images': [Image.new('RGB', (2, 2))]}))
            for fmt, ext, options in formats:
                buf = io.BytesIO()
                Image.new('RGB', (2, 2)).save(buf, fmt, **options)
                # The extension comes from the content, not from the name the client sent
                res = self.api(self.owner).post(url, {'image': SimpleUploadedFile('wrong.html', buf.getvalue())})
                self.assertEqual(res.status_code, 201, fmt)
                self.assertTrue(res.data['filename'].endswith(ext), fmt)
                with open(os.path.join(tmp, 'products', res.data['filename']), 'rb') as saved:
                    self.assertEqual(saved.read(), buf.getvalue(), fmt)

    @override_settings(DEBUG=False)
    def test_media_is_served_without_debug_but_stays_in_its_folder(self):
        from chaiflow_backend.urls import urlpatterns
        media = next(p for p in urlpatterns if 'media' in str(p.pattern))
        with tempfile.TemporaryDirectory() as tmp:
            os.mkdir(os.path.join(tmp, 'media'))
            for name in ('media/a.png', 'secret.txt'):
                with open(os.path.join(tmp, name), 'wb') as f:
                    f.write(b'x')
            with mock.patch.dict(media.default_args, {'document_root': os.path.join(tmp, 'media')}):
                res = self.api().get('/media/a.png')
                self.assertEqual((res.status_code, b''.join(res.streaming_content)), (200, b'x'))
                for path in ('/media/', '/media/../secret.txt', '/media/%2e%2e/secret.txt'):
                    self.assertIn(self.api().get(path).status_code, (400, 404), path)

    def test_users_cannot_create_notifications(self):
        res = self.api(self.shopper).post(
            '/api/v1/notifications/history/', {'title': 'Pay here', 'body': 'fake'}, format='json')
        self.assertIn(res.status_code, (403, 405))
        self.assertEqual(NotificationLog.objects.count(), 0)

    # --- Logins the owner gives to customers ------------------------------

    def _token(self, username, password):
        return self.api().post('/api/v1/auth/token/', {'username': username, 'password': password}, format='json')

    def test_owner_gives_customer_a_login(self):
        url = f'/api/v1/customers/{self.victim.id}/login/'
        for user, code in ((None, 401), (self.shopper, 403), (self.driver, 403)):
            for method in ('post', 'patch'):
                res = getattr(self.api(user), method)(url, {'username': 'x', 'is_active': True}, format='json')
                self.assertEqual(res.status_code, code)
        for bad in ({}, {'username': 'OWNER'}, {'username': 'a b'}, {'username': 'cafe', 'password': '123'}):
            self.assertEqual(self.api(self.owner).post(url, bad, format='json').status_code, 400, bad)

        made = self.api(self.owner).post(url, {'username': 'victim-cafe'}, format='json')
        self.assertEqual(made.status_code, 201)
        self.assertEqual(self._token('victim-cafe', made.data['password']).status_code, 200)
        self.victim.refresh_from_db()
        self.assertEqual(self.victim.user.profile.role, 'customer')

        # The password is never shown again, and a reset replaces it on the same account
        listed = self.api(self.owner).get(f'/api/v1/customers/{self.victim.id}/').data
        self.assertEqual((listed['login_id'], listed['login_active']), ('victim-cafe', True))
        self.assertNotIn(made.data['password'], json.dumps(listed, default=str))
        reset = self.api(self.owner).post(url, {'password': 'Samosa-Round-77'}, format='json')
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(self._token('victim-cafe', made.data['password']).status_code, 401)
        token = self._token('victim-cafe', 'Samosa-Round-77').data['access']

        # Turning it off also stops someone who is already logged in
        self.assertEqual(self.api(self.owner).patch(url, {'is_active': False}, format='json').status_code, 200)
        client = self.api()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(client.get('/api/v1/orders/').status_code, 401)
        self.assertEqual(self._token('victim-cafe', 'Samosa-Round-77').status_code, 401)

        # A second customer without a phone can have a login too
        second = self.api(self.owner).post(
            f'/api/v1/customers/{self.other.id}/login/', {'username': 'other'}, format='json')
        self.assertEqual(second.status_code, 201)

    def test_customer_login_orders_on_own_record_and_sees_only_own_orders(self):
        self.api(self.owner).post(
            f'/api/v1/customers/{self.victim.id}/login/', {'username': 'victim-cafe'}, format='json')
        CustomerProductPrice.objects.create(customer=self.victim, product=self.chai, custom_price=Decimal('16.00'))
        login = User.objects.get(username='victim-cafe')
        hidden = Order.objects.create(
            customer=self.owner, customer_profile=self.other, delivery_address='X', total_amount=0)

        res = self.api(login).post('/api/v1/orders/', {'delivery_address': 'A', 'items': self.items()}, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        placed = Order.objects.get(id=res.data['id'])
        self.assertEqual((placed.customer_profile, placed.total_amount), (self.victim, Decimal('16.00')))
        res = self.api(login).post('/api/v1/orders/', {
            'customer_id': self.other.id, 'delivery_address': 'A', 'items': self.items()}, format='json')
        self.assertEqual(res.status_code, 400)

        seen = {o['id'] for o in self.api(login).get('/api/v1/orders/').data}
        self.assertEqual(seen, {placed.id, self.order.id})  # includes the order the owner placed for them
        self.assertEqual(self.api(login).get(f'/api/v1/orders/{hidden.id}/').status_code, 404)
        # Seeing the owner's order does not let the customer change it
        res = self.api(login).patch(f'/api/v1/orders/{self.order.id}/', {'status': 'cancelled'}, format='json')
        self.assertEqual(res.status_code, 403)

    def test_deleting_a_customer_turns_off_their_login(self):
        self.api(self.owner).post(f'/api/v1/customers/{self.other.id}/login/', {'username': 'other'}, format='json')
        self.assertEqual(self.api(self.owner).delete(f'/api/v1/customers/{self.other.id}/').status_code, 204)
        self.assertFalse(User.objects.get(username='other').is_active)
        Payment.objects.create(customer=self.victim, amount=Decimal('10'), method='cash')
        self.assertEqual(self.api(self.owner).delete(f'/api/v1/customers/{self.victim.id}/').status_code, 400)

    def test_removing_something_a_schedule_uses_does_not_crash(self):
        self._schedule()
        res = self.api(self.owner).delete(f'/api/v1/deliveries/partners/{self.partner.id}/')
        self.assertEqual(res.status_code, 400)
        self.driver.refresh_from_db()
        self.assertTrue(self.driver.is_active)

        OrderItem.objects.all().delete()
        res = self.api(self.owner).delete(f'/api/v1/products/items/{self.chai.id}/')
        self.assertEqual(res.status_code, 204)
        self.chai.refresh_from_db()
        self.assertFalse(self.chai.is_available)

    @override_settings(DEBUG=False)
    def test_panel_is_served_with_a_strict_policy_and_only_its_own_files(self):
        for path in ('/panel/', '/panel/app.js', '/panel/style.css', '/panel/logo.png'):
            res = self.api().get(path)
            self.assertEqual(res.status_code, 200, path)
            self.assertIn("script-src 'self';", res['Content-Security-Policy'])
            res.close()
        for path in ('/panel/../manage.py', '/panel/%2e%2e/manage.py', '/panel/fonts/', '/panel/missing.js'):
            self.assertIn(self.api().get(path).status_code, (400, 404), path)

    def test_only_owner_manages_accounts(self):
        for user in (self.shopper, self.driver):
            self.assertEqual(self.api(user).get('/api/v1/accounts/users/').status_code, 403)
            res = self.api(user).patch(
                f'/api/v1/accounts/users/{self.owner.id}/', {'is_active': False}, format='json')
            self.assertEqual(res.status_code, 403)
        api = self.api(self.owner)
        roles = {a['username']: a['role'] for a in api.get('/api/v1/accounts/users/').data}
        self.assertEqual(roles, {'owner': 'owner', 'driver': 'delivery', 'shopper': 'customer'})

        url = f'/api/v1/accounts/users/{self.driver.id}/'
        res = api.patch(url, {'is_active': False, 'username': 'x', 'is_superuser': True}, format='json')
        self.assertEqual(res.status_code, 200)
        self.driver.refresh_from_db()
        self.partner.refresh_from_db()
        self.assertEqual((self.driver.is_active, self.driver.username, self.driver.is_superuser, self.partner.is_active),
                         (False, 'driver', False, False))
        res = api.patch(f'/api/v1/accounts/users/{self.owner.id}/', {'is_active': False}, format='json')
        self.assertEqual(res.status_code, 403)

    def test_order_search_date_and_paging(self):
        api = self.api(self.owner)

        def ids(query):
            return [o['id'] for o in api.get(f'/api/v1/orders/?{query}').data]

        later = Order.objects.create(
            customer=self.owner, customer_profile=self.other, delivery_address='X',
            total_amount=0, scheduled_delivery_date=date(2026, 12, 5))
        # 19:30 UTC is already the next day in India
        Order.objects.filter(id=self.order.id).update(
            created_at=datetime(2026, 12, 4, 19, 30, tzinfo=timezone_utc.utc))
        self.assertCountEqual(ids('date=2026-12-05'), [later.id, self.order.id])
        self.assertEqual(ids('date=2026-12-04'), [])
        self.assertEqual(api.get('/api/v1/orders/?date=soon').status_code, 400)
        self.assertEqual(ids('search=victim'), [self.order.id])
        self.assertEqual(ids(f'search=ORD-{later.id:04d}'), [later.id])
        page = api.get('/api/v1/orders/?page=1&page_size=1').data
        self.assertEqual((page['count'], len(page['results'])), (2, 1))


class ProductionSettingsTests(TestCase):
    GOOD = {
        'DJANGO_DEBUG': 'False', 'DJANGO_SECRET_KEY': 's' * 60, 'JWT_SIGNING_KEY': 'j' * 60,
        'DJANGO_ALLOWED_HOSTS': 'api.example.com',
    }

    def load(self, **env):
        """Loads settings in a new process. Every variable is set, so a local .env cannot change the result."""
        code = ('import json; from chaiflow_backend import settings as s; '
                'print(json.dumps([s.DEBUG, s.OTP_MOCK_MODE, s.SESSION_COOKIE_SECURE]))')
        return subprocess.run(
            [sys.executable, '-c', code], cwd=settings.BASE_DIR, capture_output=True, text=True,
            env={**os.environ, **self.GOOD, 'OTP_MOCK_MODE': 'True', 'TWOFACTOR_API_KEY': '', **env})

    def test_production_is_locked_down(self):
        result = self.load()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [False, False, True])
        # Debug is opt-in
        self.assertEqual(json.loads(self.load(DJANGO_DEBUG='').stdout)[0], False)

    def test_production_refuses_unsafe_values(self):
        for bad in ({'DJANGO_SECRET_KEY': ''}, {'DJANGO_SECRET_KEY': 'your-secure-secret-key-here'},
                    {'JWT_SIGNING_KEY': 'your-jwt-signing-key-here'},
                    {'DJANGO_ALLOWED_HOSTS': ''}, {'DJANGO_ALLOWED_HOSTS': '*'}):
            self.assertNotEqual(self.load(**bad).returncode, 0, bad)
