from decimal import Decimal
from datetime import date, time, timedelta
from django.test import TestCase
from django.contrib.auth.models import User
from rest_framework.test import APIClient
from rest_framework import status
from accounts.models import UserProfile
from billing.models import Customer
from products.models import Product, Category
from deliveries.models import DeliveryPartner, Delivery
from orders.models import (
    Order, OrderItem,
    DailyDeliverySchedule, DailyDeliveryScheduleSlot
)


class DeliveryPartnerSchedulePermissionsTestCase(TestCase):
    def setUp(self):
        # 1. Create Owner User
        self.owner = User.objects.create_user(username='owner_user', password='password123')
        UserProfile.objects.create(user=self.owner, role='owner', phone='9111111111')

        # 2. Create Assigned Delivery Partner
        self.partner_user = User.objects.create_user(username='driver_1', password='password123')
        UserProfile.objects.create(user=self.partner_user, role='delivery', phone='9222222222')
        self.partner = DeliveryPartner.objects.create(
            user=self.partner_user,
            name='Ramesh Driver',
            phone='9876543210',
            vehicle_type='Bike',
            is_active=True
        )

        # 3. Create Another Delivery Partner (unassigned)
        self.other_partner_user = User.objects.create_user(username='driver_2', password='password123')
        UserProfile.objects.create(user=self.other_partner_user, role='delivery', phone='9333333333')
        self.other_partner = DeliveryPartner.objects.create(
            user=self.other_partner_user,
            name='Suresh Driver',
            phone='9876543211',
            vehicle_type='Bike',
            is_active=True
        )

        # 4. Customer
        self.customer = Customer.objects.create(
            name='Acme Corp',
            phone='9998887776',
            address='Suite 101, Business Park',
            billing_cycle_day=1
        )

        # 5. Products
        self.cat = Category.objects.create(name='Tea')
        self.product1 = Product.objects.create(
            name='Masala Chai',
            price=Decimal('20.00'),
            category=self.cat,
            is_available=True
        )
        self.product2 = Product.objects.create(
            name='Ginger Tea',
            price=Decimal('25.00'),
            category=self.cat,
            is_available=True
        )

        # 6. Recurring Schedule assigned to self.partner
        self.schedule = DailyDeliverySchedule.objects.create(
            customer_profile=self.customer,
            customer_user=self.owner,
            delivery_partner=self.partner,
            delivery_time=time(9, 0),
            start_date=date.today(),
            weekdays='0,1,2,3,4,5,6',
            is_active=True
        )
        self.slot1 = DailyDeliveryScheduleSlot.objects.create(
            schedule=self.schedule,
            delivery_time=time(9, 0),
            product=self.product1,
            quantity=5
        )

        # 7. Create Upcoming Order assigned to self.partner
        self.upcoming_order = Order.objects.create(
            customer=self.owner,
            customer_profile=self.customer,
            status='confirmed',
            scheduled_delivery_date=date.today() + timedelta(days=1),
            scheduled_delivery_time=time(9, 30),
            total_amount=Decimal('100.00'),
            delivery_address='Suite 101, Business Park'
        )
        OrderItem.objects.create(
            order=self.upcoming_order,
            product=self.product1,
            quantity=5,
            price=Decimal('20.00')
        )
        self.upcoming_delivery = Delivery.objects.create(
            order=self.upcoming_order,
            driver=self.partner_user,
            status='assigned'
        )

        # 8. Create In-Progress Order
        self.in_progress_order = Order.objects.create(
            customer=self.owner,
            customer_profile=self.customer,
            status='preparing',
            scheduled_delivery_date=date.today(),
            scheduled_delivery_time=time(10, 0),
            total_amount=Decimal('100.00'),
            delivery_address='Suite 101, Business Park'
        )
        self.in_progress_delivery = Delivery.objects.create(
            order=self.in_progress_order,
            driver=self.partner_user,
            status='picked_up'
        )

        # 9. Create Completed Order
        self.completed_order = Order.objects.create(
            customer=self.owner,
            customer_profile=self.customer,
            status='delivered',
            scheduled_delivery_date=date.today() - timedelta(days=1),
            scheduled_delivery_time=time(10, 0),
            total_amount=Decimal('100.00'),
            delivery_address='Suite 101, Business Park'
        )
        self.completed_delivery = Delivery.objects.create(
            order=self.completed_order,
            driver=self.partner_user,
            status='delivered'
        )

        # API Clients
        self.partner_client = APIClient()
        self.partner_client.force_authenticate(user=self.partner_user)

        self.other_partner_client = APIClient()
        self.other_partner_client.force_authenticate(user=self.other_partner_user)

    def test_partner_can_add_one_time_slot(self):
        """Action 1: Delivery partner can add a new one-time delivery slot for their assigned customer."""
        resp = self.partner_client.post('/api/v1/orders/', {
            'customer_id': self.customer.id,
            'scheduled_delivery_date': str(date.today() + timedelta(days=2)),
            'scheduled_delivery_time': '11:15:00',
            'delivery_address': 'Room 202',
            'notes': 'Partner added slot',
            'items': [
                {'product_id': self.product1.id, 'quantity': 3}
            ]
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        new_order_id = resp.data['id']
        order = Order.objects.get(id=new_order_id)
        # Verify fixed delivery partner assignment to self.partner
        self.assertEqual(order.delivery.driver, self.partner_user)

    def test_partner_can_edit_upcoming_delivery_time_and_qty(self):
        """Action 2: Delivery partner can edit upcoming delivery time and quantity."""
        resp = self.partner_client.patch(f'/api/v1/orders/{self.upcoming_order.id}/', {
            'scheduled_delivery_time': '10:45:00',
            'items': [
                {'product_id': self.product1.id, 'quantity': 7}
            ]
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.upcoming_order.refresh_from_db()
        self.assertEqual(self.upcoming_order.scheduled_delivery_time, time(10, 45))
        self.assertEqual(self.upcoming_order.items.first().quantity, 7)

    def test_partner_cannot_edit_in_progress_delivery(self):
        """Action 8: Delivery partner cannot modify in-progress deliveries."""
        resp = self.partner_client.patch(f'/api/v1/orders/{self.in_progress_order.id}/', {
            'notes': 'Attempt edit in progress'
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('Cannot modify an order that is already in progress', str(resp.data))

    def test_partner_cannot_edit_completed_delivery(self):
        """Action 8: Delivery partner cannot modify completed deliveries."""
        resp = self.partner_client.patch(f'/api/v1/orders/{self.completed_order.id}/', {
            'notes': 'Attempt edit completed'
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Cannot modify an order that is already 'delivered'", str(resp.data))

    def test_partner_cancel_upcoming_delivery_requires_reason(self):
        """Action 3: Delivery partner can cancel upcoming delivery with mandatory reason."""
        # Without reason -> fails
        resp_fail = self.partner_client.post(f'/api/v1/orders/{self.upcoming_order.id}/cancel-order/', {
            'reason': ''
        }, format='json')
        self.assertEqual(resp_fail.status_code, status.HTTP_400_BAD_REQUEST)

        # With reason -> succeeds
        resp_ok = self.partner_client.post(f'/api/v1/orders/{self.upcoming_order.id}/cancel-order/', {
            'reason': 'Customer called store to cancel'
        }, format='json')
        self.assertEqual(resp_ok.status_code, status.HTTP_200_OK)
        self.upcoming_order.refresh_from_db()
        self.assertEqual(self.upcoming_order.status, 'cancelled')
        self.assertEqual(self.upcoming_order.delivery.status, 'failed')

    def test_partner_cannot_cancel_completed_delivery(self):
        """Action 8: Delivery partner cannot cancel completed orders."""
        resp = self.partner_client.post(f'/api/v1/orders/{self.completed_order.id}/cancel-order/', {
            'reason': 'Customer requested refund'
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_partner_can_pause_resume_assigned_schedule(self):
        """Action 4: Delivery partner can pause and resume future recurring schedule for assigned customer."""
        # Pause
        resp_pause = self.partner_client.post(f'/api/v1/orders/schedules/{self.schedule.id}/pause-schedule/', {
            'pause': True
        }, format='json')
        self.assertEqual(resp_pause.status_code, status.HTTP_200_OK)
        self.schedule.refresh_from_db()
        self.assertFalse(self.schedule.is_active)

        # Resume
        resp_resume = self.partner_client.post(f'/api/v1/orders/schedules/{self.schedule.id}/pause-schedule/', {
            'pause': False
        }, format='json')
        self.assertEqual(resp_resume.status_code, status.HTTP_200_OK)
        self.schedule.refresh_from_db()
        self.assertTrue(self.schedule.is_active)

    def test_other_partner_cannot_modify_unassigned_schedule(self):
        """Action 7: Backend ownership and permission checks prevent unassigned partners from touching schedules."""
        resp = self.other_partner_client.post(f'/api/v1/orders/schedules/{self.schedule.id}/pause-schedule/', {
            'pause': True
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_partner_can_update_recurring_slots(self):
        """Action 4 & 5: Delivery partner can update future recurring slots for assigned customer."""
        resp = self.partner_client.post(f'/api/v1/orders/schedules/{self.schedule.id}/update-slots/', {
            'slots': [
                {'delivery_time': '09:00:00', 'product_id': self.product1.id, 'quantity': 6},
                {'delivery_time': '16:00:00', 'product_id': self.product2.id, 'quantity': 4}
            ]
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self.schedule.slots.count(), 2)

    def test_partner_update_slots_rejects_duplicate_times(self):
        """Action 4: Reject duplicate delivery times for recurring slots."""
        resp = self.partner_client.post(f'/api/v1/orders/schedules/{self.schedule.id}/update-slots/', {
            'slots': [
                {'delivery_time': '09:00:00', 'product_id': self.product1.id, 'quantity': 6},
                {'delivery_time': '09:00:00', 'product_id': self.product1.id, 'quantity': 4}
            ]
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('Each product can be added only once per delivery time.', str(resp.data))

    def test_partner_update_slots_allows_two_products_at_same_time(self):
        """One delivery time can carry several products (one order is generated per time)."""
        resp = self.partner_client.post(f'/api/v1/orders/schedules/{self.schedule.id}/update-slots/', {
            'slots': [
                {'delivery_time': '09:00:00', 'product_id': self.product1.id, 'quantity': 6},
                {'delivery_time': '09:00:00', 'product_id': self.product2.id, 'quantity': 4}
            ]
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self.schedule.slots.count(), 2)

    def test_partner_cannot_modify_invoices_or_payments(self):
        """Action 10: Delivery partner is strictly forbidden from creating/modifying invoices, payments, balances."""
        # 1. Attempt to create invoice
        resp_inv = self.partner_client.post('/api/v1/billing/invoices/', {
            'customer_id': self.customer.id,
            'items': [{'name': 'Extra item', 'quantity': 1, 'unit_price': 100}]
        }, format='json')
        self.assertEqual(resp_inv.status_code, status.HTTP_403_FORBIDDEN)

        # 2. Attempt to collect payment
        resp_pay = self.partner_client.post(f'/api/v1/billing/customers/{self.customer.id}/collect-payment/', {
            'amount': 500
        }, format='json')
        self.assertEqual(resp_pay.status_code, status.HTTP_403_FORBIDDEN)
