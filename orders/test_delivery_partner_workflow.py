from decimal import Decimal
from datetime import date, time, timedelta
from django.test import TestCase
from django.contrib.auth.models import User
from rest_framework.test import APIClient
from rest_framework import status
from django.utils import timezone
from accounts.models import UserProfile
from billing.models import (
    Customer, CustomerDeliveryRecord, CustomerDeliveryRecordCorrection,
    Invoice, InvoiceOrder
)
from products.models import Product, Category
from deliveries.models import DeliveryPartner, Delivery, DeliveryItem
from orders.models import (
    Order, OrderItem,
    DailyDeliverySchedule, DailyDeliveryScheduleSlot
)
from notifications.services import NotificationService
from billing.monthly_service import MonthlyBillingService


class DeliveryPartnerOrderManagementTestCase(TestCase):
    def setUp(self):
        # 1. Owner
        self.owner = User.objects.create_user(username='owner_user', password='password123')
        UserProfile.objects.create(user=self.owner, role='owner', phone='9111111111')

        # 2. Assigned Delivery Partner
        self.partner_user = User.objects.create_user(username='driver_ramesh', password='password123')
        UserProfile.objects.create(user=self.partner_user, role='delivery', phone='9222222222')
        self.partner = DeliveryPartner.objects.create(
            user=self.partner_user,
            name='Ramesh Driver',
            phone='9876543210',
            vehicle_type='Bike',
            is_active=True
        )

        # 3. Customer
        self.customer = Customer.objects.create(
            name='Innovate Hub',
            phone='9888877776',
            address='Level 4, Tech Park',
            billing_cycle_day=1
        )

        # 4. Products
        self.cat = Category.objects.create(name='Tea')
        self.product1 = Product.objects.create(
            name='Special Masala Chai',
            price=Decimal('20.00'),
            category=self.cat,
            is_available=True
        )
        self.product2 = Product.objects.create(
            name='Elaichi Chai',
            price=Decimal('25.00'),
            category=self.cat,
            is_available=True
        )

        # 5. Orders & Deliveries
        self.order = Order.objects.create(
            customer=self.owner,
            customer_profile=self.customer,
            status='confirmed',
            scheduled_delivery_date=date.today(),
            scheduled_delivery_time=time(10, 0),
            total_amount=Decimal('100.00'),
            delivery_address='Level 4, Tech Park'
        )
        self.order_item1 = OrderItem.objects.create(
            order=self.order,
            product=self.product1,
            quantity=5,
            price=Decimal('20.00')
        )
        self.delivery = Delivery.objects.create(
            order=self.order,
            driver=self.partner_user,
            status='assigned'
        )

        # API Clients
        self.partner_client = APIClient()
        self.partner_client.force_authenticate(user=self.partner_user)

        self.owner_client = APIClient()
        self.owner_client.force_authenticate(user=self.owner)

    def test_multi_product_delivery_update_by_partner(self):
        """Requirement 3: Partner can add multiple products, remove products, and alter quantities on upcoming delivery."""
        resp = self.partner_client.patch(f'/api/v1/orders/{self.order.id}/', {
            'items': [
                {'product_id': self.product1.id, 'quantity': 4},
                {'product_id': self.product2.id, 'quantity': 2}
            ],
            'scheduled_delivery_time': '10:30:00'
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.order.refresh_from_db()
        self.assertEqual(self.order.items.count(), 2)
        self.assertEqual(self.order.scheduled_delivery_time, time(10, 30))

    def test_delivery_completion_creates_ledger_records(self):
        """Requirement 4 & 5: When delivery is confirmed delivered, confirmed quantities are recorded into customer delivery ledger."""
        # 1. Partner records delivered quantities
        rec_resp = self.partner_client.post(f'/api/v1/deliveries/{self.delivery.id}/record-delivered-quantities/', {
            'items': [
                {'product_id': self.product1.id, 'delivered_quantity': 5, 'discrepancy_notes': 'All 5 cups delivered hot'}
            ]
        }, format='json')
        self.assertEqual(rec_resp.status_code, status.HTTP_200_OK)

        # 2. Status progresses: assigned -> picked_up -> delivered
        pick_resp = self.partner_client.patch(f'/api/v1/deliveries/{self.delivery.id}/', {'status': 'picked_up'}, format='json')
        self.assertEqual(pick_resp.status_code, status.HTTP_200_OK)

        del_resp = self.partner_client.patch(f'/api/v1/deliveries/{self.delivery.id}/', {'status': 'delivered'}, format='json')
        self.assertEqual(del_resp.status_code, status.HTTP_200_OK)

        # 3. Verify CustomerDeliveryRecord automatically populated
        records = CustomerDeliveryRecord.objects.filter(delivery=self.delivery)
        self.assertEqual(records.count(), 1)
        rec = records.first()
        self.assertEqual(rec.customer, self.customer)
        self.assertEqual(rec.product, self.product1)
        self.assertEqual(rec.quantity, 5)
        self.assertEqual(rec.rate, Decimal('20.00'))
        self.assertEqual(rec.amount, Decimal('100.00'))
        self.assertFalse(rec.is_billed)

    def test_prevent_duplicate_delivery_completion_entries(self):
        """Requirement 4 & 5: Prevent duplicate delivery ledger entries if delivered status is patched multiple times."""
        # Progress to delivered
        self.delivery.status = 'picked_up'
        self.delivery.save()
        self.partner_client.patch(f'/api/v1/deliveries/{self.delivery.id}/', {'status': 'delivered'}, format='json')

        # Redundant trigger
        self.partner_client.patch(f'/api/v1/deliveries/{self.delivery.id}/', {'status': 'delivered'}, format='json')

        records = CustomerDeliveryRecord.objects.filter(delivery=self.delivery)
        self.assertEqual(records.count(), 1)

    def test_owner_audited_correction_workflow(self):
        """Requirement 6: Owner can correct delivered records with mandatory reason and immutable audit log."""
        # Deliver order first
        self.delivery.status = 'delivered'
        self.delivery.save()
        from billing.delivery_ledger_service import DeliveryLedgerService
        DeliveryLedgerService.record_completed_delivery(self.delivery)

        record = CustomerDeliveryRecord.objects.get(delivery=self.delivery, product=self.product1)
        self.assertEqual(record.quantity, 5)

        # Delivery Partner cannot correct
        partner_attempt = self.partner_client.post(f'/api/v1/billing/delivery-records/{record.id}/correct/', {
            'quantity': 3,
            'rate': '20.00',
            'reason': 'Partner attempt'
        }, format='json')
        self.assertEqual(partner_attempt.status_code, status.HTTP_403_FORBIDDEN)

        # Owner correction without reason fails
        owner_fail = self.owner_client.post(f'/api/v1/billing/delivery-records/{record.id}/correct/', {
            'quantity': 3,
            'rate': '20.00',
            'reason': ''
        }, format='json')
        self.assertEqual(owner_fail.status_code, status.HTTP_400_BAD_REQUEST)

        # Owner correction with reason succeeds
        owner_ok = self.owner_client.post(f'/api/v1/billing/delivery-records/{record.id}/correct/', {
            'quantity': 3,
            'rate': '20.00',
            'reason': 'Customer requested adjustment for 2 broken cups'
        }, format='json')
        self.assertEqual(owner_ok.status_code, status.HTTP_200_OK)

        record.refresh_from_db()
        self.assertEqual(record.quantity, 3)
        self.assertEqual(record.amount, Decimal('60.00'))

        # Check audit trail
        corrections = CustomerDeliveryRecordCorrection.objects.filter(delivery_record=record)
        self.assertEqual(corrections.count(), 1)
        corr = corrections.first()
        self.assertEqual(corr.previous_quantity, 5)
        self.assertEqual(corr.corrected_quantity, 3)
        self.assertEqual(corr.reason, 'Customer requested adjustment for 2 broken cups')
        self.assertEqual(corr.corrected_by, self.owner)

    def test_monthly_invoice_uses_actual_delivered_quantities(self):
        """Requirement 7: Consolidated monthly invoice uses actual confirmed delivered quantities."""
        # Order 1: Ordered 5, Delivered 4
        DeliveryItem.objects.create(
            delivery=self.delivery,
            product=self.product1,
            ordered_quantity=5,
            delivered_quantity=4
        )
        self.delivery.status = 'delivered'
        self.delivery.delivered_time = timezone.now()
        self.delivery.save()

        self.order.status = 'delivered'
        self.order.save()

        from billing.delivery_ledger_service import DeliveryLedgerService
        DeliveryLedgerService.record_completed_delivery(self.delivery)

        # Generate monthly bill for today's month
        today = date.today()
        inv = MonthlyBillingService.generate_customer_monthly_invoice(
            customer=self.customer,
            year=today.year,
            month=today.month,
            owner_user=self.owner
        )
        self.assertIsNotNone(inv)
        item = inv.items.first()
        self.assertEqual(item.quantity, 4)
        self.assertEqual(item.total_price, Decimal('80.00'))

    def test_delivery_reminders_dispatch(self):
        """Requirement 2: Delivery reminders dispatch without duplicates."""
        reminders = NotificationService.send_upcoming_delivery_reminders()
        self.assertGreaterEqual(reminders, 1)

        # Subsequent run on same day/time should not duplicate
        second_run = NotificationService.send_upcoming_delivery_reminders()
        self.assertEqual(second_run, 0)
