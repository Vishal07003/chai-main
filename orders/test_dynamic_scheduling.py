from decimal import Decimal
from datetime import date, time, timedelta
from django.test import TestCase
from django.contrib.auth.models import User
from accounts.models import UserProfile
from billing.models import Customer, Company, Invoice, InvoiceItem, InvoiceOrder
from products.models import Product, Category
from deliveries.models import DeliveryPartner, Delivery
from orders.models import (
    Order, OrderItem,
    DailyDeliverySchedule, DailyDeliveryScheduleItem, DailyDeliveryScheduleSlot,
    DailyScheduleOrderExecution, ScheduleCancellationException
)
from orders.daily_schedule_service import DailyScheduleService
from billing.monthly_service import MonthlyBillingService
from rest_framework.test import APIRequestFactory
from orders.serializers import DailyDeliveryScheduleWriteSerializer


class DynamicDeliverySchedulingTestCase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='owner_user', password='password123')
        UserProfile.objects.create(user=self.owner, role='owner', phone='9111111111')

        self.partner_user = User.objects.create_user(username='partner_user', password='password123')
        UserProfile.objects.create(user=self.partner_user, role='delivery', phone='9222222222')

        self.delivery_partner = DeliveryPartner.objects.create(
            user=self.partner_user,
            name='Ramesh Driver',
            phone='9876543210',
            vehicle_type='Bike',
            is_active=True
        )

        self.customer = Customer.objects.create(
            name='Acme Corp',
            phone='9998887776',
            address='Suite 101, Business Park',
            billing_cycle_day=1
        )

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

    def test_multi_slot_schedule_creation(self):
        """Test creating a multi-slot schedule with distinct delivery times."""
        schedule = DailyDeliverySchedule.objects.create(
            customer_profile=self.customer,
            customer_user=self.owner,
            delivery_partner=self.delivery_partner,
            delivery_time=time(8, 0),
            start_date=date.today(),
            weekdays='0,1,2,3,4,5,6',
            is_active=True
        )

        slot1 = DailyDeliveryScheduleSlot.objects.create(
            schedule=schedule,
            delivery_time=time(8, 0),
            product=self.product1,
            quantity=5
        )

        slot2 = DailyDeliveryScheduleSlot.objects.create(
            schedule=schedule,
            delivery_time=time(14, 30),
            product=self.product2,
            quantity=10
        )

        self.assertEqual(schedule.slots.count(), 2)

    def test_multi_slot_serializer_duplicate_time_rejection(self):
        """Serializer must reject duplicate delivery times within the same schedule."""
        factory = APIRequestFactory()
        request = factory.post('/')
        request.user = self.owner

        payload = {
            'customer_id': self.customer.id,
            'delivery_partner_id': self.delivery_partner.id,
            'delivery_time': '08:00:00',
            'weekdays': '0,1,2,3,4,5,6',
            'start_date': str(date.today()),
            'slots': [
                {
                    'delivery_time': '09:00:00',
                    'product_id': self.product1.id,
                    'quantity': 2,
                },
                {
                    'delivery_time': '09:00:00',  # duplicate (time, product)
                    'product_id': self.product1.id,
                    'quantity': 3,
                }
            ]
        }

        serializer = DailyDeliveryScheduleWriteSerializer(data=payload, context={'request': request})
        self.assertFalse(serializer.is_valid())
        self.assertIn('slots', serializer.errors)

    def test_multi_slot_order_generation_and_idempotency(self):
        """DailyScheduleService generates separate slot orders idempotently."""
        schedule = DailyDeliverySchedule.objects.create(
            customer_profile=self.customer,
            customer_user=self.owner,
            delivery_partner=self.delivery_partner,
            delivery_time=time(8, 0),
            start_date=date.today(),
            weekdays='0,1,2,3,4,5,6',
            is_active=True
        )

        DailyDeliveryScheduleSlot.objects.create(
            schedule=schedule,
            delivery_time=time(8, 0),
            product=self.product1,
            quantity=3
        )

        DailyDeliveryScheduleSlot.objects.create(
            schedule=schedule,
            delivery_time=time(16, 0),
            product=self.product2,
            quantity=4
        )

        target_date = date.today()
        res1 = DailyScheduleService.generate_orders_for_date(target_date)
        self.assertEqual(res1['generated_count'], 2)

        # Repeated run generates 0 additional orders
        res2 = DailyScheduleService.generate_orders_for_date(target_date)
        self.assertEqual(res2['generated_count'], 0)
        self.assertEqual(res2['skipped_existing_count'], 2)

    def test_one_time_delivery_does_not_modify_recurring_schedule(self):
        """Creating a one-time order does not alter active recurring schedule."""
        schedule = DailyDeliverySchedule.objects.create(
            customer_profile=self.customer,
            customer_user=self.owner,
            delivery_partner=self.delivery_partner,
            delivery_time=time(10, 0),
            start_date=date.today(),
            weekdays='0,1,2,3,4,5,6',
            is_active=True
        )

        # One-time scheduled order
        one_time_order = Order.objects.create(
            customer=self.owner,
            customer_profile=self.customer,
            status='pending',
            scheduled_delivery_date=date.today(),
            scheduled_delivery_time=time(11, 30),
            delivery_address=self.customer.address
        )
        OrderItem.objects.create(
            order=one_time_order,
            product=self.product1,
            quantity=20,
            price=self.product1.price
        )

        # Verify schedule is intact
        schedule.refresh_from_db()
        self.assertEqual(schedule.delivery_time, time(10, 0))
        self.assertTrue(schedule.is_active)

    def test_billing_integrity_only_delivered_quantities(self):
        """Monthly billing invoices ONLY delivered orders and excludes unfulfilled/cancelled ones."""
        # 1. Delivered order
        delivered_order = Order.objects.create(
            customer=self.owner,
            customer_profile=self.customer,
            status='delivered',
            total_amount=Decimal('100.00'),
            scheduled_delivery_date=date.today()
        )
        OrderItem.objects.create(
            order=delivered_order,
            product=self.product1,
            quantity=5,
            price=Decimal('20.00')
        )
        Delivery.objects.create(
            order=delivered_order,
            driver=self.partner_user,
            status='delivered'
        )

        # 2. Cancelled order
        cancelled_order = Order.objects.create(
            customer=self.owner,
            customer_profile=self.customer,
            status='cancelled',
            total_amount=Decimal('100.00'),
            scheduled_delivery_date=date.today()
        )
        OrderItem.objects.create(
            order=cancelled_order,
            product=self.product1,
            quantity=5,
            price=Decimal('20.00')
        )

        # 3. Pending order
        pending_order = Order.objects.create(
            customer=self.owner,
            customer_profile=self.customer,
            status='pending',
            total_amount=Decimal('100.00'),
            scheduled_delivery_date=date.today()
        )

        eligible = MonthlyBillingService.get_eligible_unbilled_orders(
            self.customer, date.today().year, date.today().month
        )

        self.assertEqual(len(eligible), 1)
        self.assertEqual(eligible[0].id, delivered_order.id)
