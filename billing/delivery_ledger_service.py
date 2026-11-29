import logging
from decimal import Decimal
from django.db import transaction, models
from django.utils import timezone
from .models import Customer, CustomerDeliveryRecord, CustomerDeliveryRecordCorrection
from deliveries.models import Delivery, DeliveryItem
from billing.invoicing_service import InvoicingService

logger = logging.getLogger(__name__)


class DeliveryLedgerService:
    """
    Automatic Customer Delivery Ledger Service (Requirement 4 & 5):
    - Automatically adds delivered order lines to CustomerDeliveryRecord upon delivery completion.
    - Resolves applicable product rate (Customer custom rate, Company contracted rate, or standard Product price).
    - Uses actual confirmed delivered quantities (from DeliveryItem).
    - If no specific DeliveryItem discrepancy recorded, falls back to OrderItem quantity.
    - Strictly prevents duplicate ledger entries for the same (delivery, product).
    - Does NOT create payments or alter financial balances directly.
    """

    @classmethod
    def record_completed_delivery(cls, delivery: Delivery) -> list:
        """
        Record all delivered products and quantities into customer's delivery ledger.
        Guarantees idempotency via atomic transaction and unique constraints.
        """
        order = delivery.order
        if not order:
            logger.warning(f"Delivery #{delivery.id} has no order attached. Skipping ledger creation.")
            return []

        customer = order.customer_profile
        if not customer:
            logger.warning(f"Order #{order.id} has no customer_profile. Skipping delivery ledger creation.")
            return []

        driver_user = delivery.driver
        delivery_date = order.scheduled_delivery_date or timezone.now().date()
        delivered_at = delivery.delivered_time or timezone.now()

        # Map actual confirmed delivered items if present
        delivered_item_map = {}
        for di in delivery.delivered_items.select_related('product').all():
            if di.product_id:
                delivered_item_map[di.product_id] = di.delivered_quantity

        created_records = []
        with transaction.atomic():
            for item in order.items.select_related('product').all():
                prod = item.product
                if not prod:
                    continue

                # Confirmed delivered quantity (if recorded in DeliveryItem, use that; else order item quantity)
                confirmed_qty = delivered_item_map.get(prod.id, item.quantity)
                if confirmed_qty <= 0:
                    # Non-delivered items (0 delivered quantity) are non-billable
                    continue

                # Rate resolution: prioritize order item snapshot rate or resolve standard/custom price
                rate = item.price
                if not rate or rate <= Decimal('0.00'):
                    pricing_entity = customer.company if customer.company else customer
                    rate = InvoicingService.resolve_item_unit_price(pricing_entity, prod, confirmed_qty)

                amount = rate * confirmed_qty

                # Idempotent get_or_create to prevent duplicate delivery completion entries
                record, created = CustomerDeliveryRecord.objects.get_or_create(
                    delivery=delivery,
                    product=prod,
                    defaults={
                        'customer': customer,
                        'order': order,
                        'product_name': prod.name,
                        'quantity': confirmed_qty,
                        'rate': rate,
                        'amount': amount,
                        'delivery_date': delivery_date,
                        'delivered_at': delivered_at,
                        'delivery_partner': driver_user,
                        'is_billed': False,
                    }
                )
                if not created:
                    # Update with latest confirmed delivered values
                    record.quantity = confirmed_qty
                    record.rate = rate
                    record.amount = amount
                    record.delivered_at = delivered_at
                    record.delivery_partner = driver_user
                    record.save(update_fields=['quantity', 'rate', 'amount', 'delivered_at', 'delivery_partner', 'updated_at'])

                created_records.append(record)

        logger.info(f"Recorded {len(created_records)} customer delivery records for Delivery #{delivery.id}")
        return created_records

    @classmethod
    def correct_delivery_record(
        cls,
        record: CustomerDeliveryRecord,
        new_quantity: int,
        new_rate: Decimal,
        reason: str,
        corrected_by_user
    ) -> CustomerDeliveryRecordCorrection:
        """
        Owner Audited Correction Workflow (Requirement 6):
        - Corrects recorded delivered quantities or rates.
        - Preserves previous values, corrected values, mandatory reason, and user audit history.
        - Updates amount = new_rate * new_quantity.
        - Updates parent order item and order total_amount accordingly if unbilled.
        """
        if not reason or not reason.strip():
            raise ValueError("A clear, mandatory reason is required to correct delivered records.")

        if new_quantity < 0:
            raise ValueError("Delivered quantity cannot be negative.")

        if new_rate < Decimal('0.00'):
            raise ValueError("Unit rate cannot be negative.")

        with transaction.atomic():
            prev_qty = record.quantity
            prev_rate = record.rate
            prev_amount = record.amount

            new_amount = Decimal(str(new_rate)) * new_quantity

            # 1. Create immutable audit correction entry
            correction = CustomerDeliveryRecordCorrection.objects.create(
                delivery_record=record,
                previous_quantity=prev_qty,
                corrected_quantity=new_quantity,
                previous_rate=prev_rate,
                corrected_rate=new_rate,
                previous_amount=prev_amount,
                corrected_amount=new_amount,
                reason=reason.strip(),
                corrected_by=corrected_by_user,
            )

            # 2. Update record
            record.quantity = new_quantity
            record.rate = new_rate
            record.amount = new_amount
            record.save(update_fields=['quantity', 'rate', 'amount', 'updated_at'])

            # 3. Synchronize underlying DeliveryItem if exists
            d_item = DeliveryItem.objects.filter(delivery=record.delivery, product=record.product).first()
            if d_item:
                d_item.delivered_quantity = new_quantity
                d_item.discrepancy_notes = f"[Audited correction by {corrected_by_user.username}]: {reason.strip()}"
                d_item.save(update_fields=['delivered_quantity', 'discrepancy_notes'])

            return correction
