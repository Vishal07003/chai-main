from rest_framework import serializers
from decimal import Decimal
from django.db import transaction
from django.utils import timezone
from .models import (
    Order, OrderItem, PriceOverrideRequest, RecurringOrder, RecurringOrderItem,
    RecurringOrderExecution, GlobalRecurringNotificationSetting,
    DailyDeliverySchedule, DailyDeliveryScheduleItem, DailyDeliveryScheduleSlot,
    ScheduleCancellationException
)
from products.models import Product
from products.serializers import ProductSerializer
from accounts.models import trusted_user_for_phone
from accounts.permissions import is_owner


def schedule_item_price(user, schedule, row, product, agreed_prices):
    """
    Unit price for a schedule line. Only the owner may choose it. For anyone else the already agreed
    price is kept, and a newly added product uses the customer's price list.
    """
    if is_owner(user):
        return row.get('unit_price') or product.price or Decimal('0.00')
    if product.id in agreed_prices:
        return agreed_prices[product.id]
    from billing.invoicing_service import InvoicingService
    return InvoicingService.resolve_item_unit_price(schedule.customer_profile, product, row['quantity'])


class OrderItemReadSerializer(serializers.ModelSerializer):
    product_details = ProductSerializer(source='product', read_only=True)
    product_name = serializers.SerializerMethodField()
    product_name_hi = serializers.SerializerMethodField()
    unit_price = serializers.DecimalField(source='price', max_digits=10, decimal_places=2, read_only=True)
    ordered_quantity = serializers.IntegerField(source='quantity', read_only=True)
    delivered_quantity = serializers.SerializerMethodField()
    has_discrepancy = serializers.SerializerMethodField()

    class Meta:
        model = OrderItem
        fields = [
            'id', 'product', 'product_name', 'product_name_hi', 'product_details', 'quantity', 'ordered_quantity',
            'delivered_quantity', 'has_discrepancy', 'price', 'unit_price'
        ]
        read_only_fields = fields

    def get_product_name(self, obj):
        return obj.product.name if obj.product else 'Item'

    def get_product_name_hi(self, obj):
        return obj.product.name_hi if obj.product else ''

    def get_delivered_quantity(self, obj):
        delivery = getattr(obj.order, 'delivery', None)
        if delivery:
            d_item = delivery.delivered_items.filter(product_id=obj.product_id).first()
            if d_item:
                return d_item.delivered_quantity
        return obj.quantity

    def get_has_discrepancy(self, obj):
        deliv_qty = self.get_delivered_quantity(obj)
        return deliv_qty != obj.quantity

class OrderItemWriteSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    quantity = serializers.IntegerField(min_value=1)
    requested_price = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, min_value=Decimal('0'))
    discount_reason = serializers.CharField(required=False, allow_blank=True)

class OrderSerializer(serializers.ModelSerializer):
    order_number = serializers.SerializerMethodField()
    items = OrderItemReadSerializer(many=True, read_only=True)
    customer_name = serializers.SerializerMethodField()
    customer_name_hi = serializers.SerializerMethodField()
    delivery_address_hi = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()
    customer_avatar_url = serializers.SerializerMethodField()
    delivery_partner_id = serializers.SerializerMethodField()
    delivery_partner_name = serializers.SerializerMethodField()
    delivery_status = serializers.SerializerMethodField()
    has_invoice = serializers.BooleanField(read_only=True)
    invoice_number = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            'id', 'order_number', 'customer', 'customer_profile', 'customer_name', 'customer_name_hi', 'customer_phone', 'customer_avatar_url', 'company',
            'status', 'total_amount', 'delivery_address', 'delivery_address_hi', 'notes',
            'scheduled_delivery_date', 'scheduled_delivery_time',
            'delivery_partner_id', 'delivery_partner_name', 'delivery_status',
            'has_invoice', 'invoice_number', 'order_type', 'created_at', 'updated_at', 'items'
        ]
        read_only_fields = ['id', 'order_number', 'customer', 'customer_name', 'customer_phone', 'customer_avatar_url', 'delivery_partner_id', 'delivery_partner_name', 'delivery_status', 'total_amount', 'has_invoice', 'invoice_number', 'order_type', 'created_at', 'updated_at']

    order_type = serializers.SerializerMethodField()

    def get_customer_avatar_url(self, obj):
        name = self.get_customer_name(obj) or 'Customer'
        import urllib.parse
        encoded = urllib.parse.quote(name)
        return f"https://ui-avatars.com/api/?name={encoded}&background=0E6B2C&color=FFF&bold=true"

    def get_order_number(self, obj):
        return f"ORD-{obj.id:04d}" if obj.id else f"ORD-{obj.id}"

    def get_order_type(self, obj):
        if hasattr(obj, 'daily_schedule_execution') and obj.daily_schedule_execution is not None:
            return 'Scheduled'
        if hasattr(obj, 'recurring_execution') and obj.recurring_execution is not None:
            return 'Scheduled'
        return 'One-Time'

    def get_customer_name_hi(self, obj):
        return obj.customer_profile.name_hi if obj.customer_profile else ''

    def get_delivery_address_hi(self, obj):
        # Only when the order goes to the customer's saved address; a typed one-off address has no Hindi.
        profile = obj.customer_profile
        if profile and profile.address_hi and (obj.delivery_address or '').strip() == (profile.address or '').strip():
            return profile.address_hi
        return ''

    def get_customer_name(self, obj):
        if obj.customer_profile:
            return obj.customer_profile.name
        if obj.company:
            return obj.company.name
        return obj.customer.get_full_name() or obj.customer.username

    def get_customer_phone(self, obj):
        if obj.customer_profile and obj.customer_profile.phone:
            return obj.customer_profile.phone
        if obj.company and obj.company.phone:
            return obj.company.phone
        if hasattr(obj.customer, 'profile') and obj.customer.profile.phone:
            return obj.customer.profile.phone
        return ''

    def get_delivery_partner_id(self, obj):
        if hasattr(obj, 'delivery') and obj.delivery and obj.delivery.driver:
            return obj.delivery.driver.id
        return None

    def get_delivery_partner_name(self, obj):
        if hasattr(obj, 'delivery') and obj.delivery and obj.delivery.driver:
            driver = obj.delivery.driver
            if hasattr(driver, 'partner_profile') and driver.partner_profile:
                return driver.partner_profile.name
            full_name = f"{driver.first_name} {driver.last_name}".strip()
            return full_name or driver.username
        return None

    def get_delivery_status(self, obj):
        if hasattr(obj, 'delivery') and obj.delivery:
            return obj.delivery.status
        return None

    def get_invoice_number(self, obj):
        if hasattr(obj, 'invoice') and obj.invoice:
            return obj.invoice.invoice_number
        return None

class OrderEditSerializer(serializers.ModelSerializer):
    """
    Serializer for editing upcoming orders (by Owner or assigned Delivery Partner).
    Permitted modifications: items (quantities), notes, delivery_address, scheduled_delivery_time.
    Preserves pricing entity and automatically recalculates item pricing and total_amount.
    """
    items = OrderItemWriteSerializer(many=True, required=False)

    class Meta:
        model = Order
        fields = [
            'id', 'delivery_address', 'notes', 'scheduled_delivery_date',
            'scheduled_delivery_time', 'items'
        ]

    def validate_items(self, value):
        if value is not None and len(value) == 0:
            raise serializers.ValidationError("Order must include at least one item.")
        return value

    def update(self, instance, validated_data):
        items_data = validated_data.pop('items', None)

        with transaction.atomic():
            for attr, val in validated_data.items():
                setattr(instance, attr, val)

            if items_data is not None:
                # Only the owner may set prices; anyone else keeps the prices already agreed on the order
                user_is_owner = is_owner(self.context['request'].user)
                agreed_prices = {} if user_is_owner else dict(instance.items.values_list('product_id', 'price'))
                instance.items.all().delete()

                product_ids = [item['product_id'] for item in items_data]
                products = {p.id: p for p in Product.objects.filter(id__in=product_ids)}

                from billing.invoicing_service import InvoicingService
                pricing_entity = instance.customer_profile or instance.company

                total = Decimal('0.00')
                for item_data in items_data:
                    pid = item_data['product_id']
                    qty = item_data['quantity']
                    req_price = item_data.get('requested_price') if user_is_owner else agreed_prices.get(pid)

                    if pid not in products:
                        raise serializers.ValidationError({'items': f"Product ID {pid} does not exist."})

                    product = products[pid]
                    standard_rate = InvoicingService.resolve_item_unit_price(pricing_entity, product, qty)
                    final_price = standard_rate if req_price is None else req_price

                    OrderItem.objects.create(
                        order=instance,
                        product=product,
                        quantity=qty,
                        price=final_price
                    )
                    total += (final_price * qty)

                instance.total_amount = total

            instance.save()

        return instance

class OrderCreateSerializer(serializers.ModelSerializer):
    customer_id = serializers.IntegerField(required=False, allow_null=True)
    company_id = serializers.IntegerField(required=False, allow_null=True)
    delivery_partner_id = serializers.IntegerField(required=False, allow_null=True)
    scheduled_delivery_date = serializers.DateField(required=False, allow_null=True)
    scheduled_delivery_time = serializers.TimeField(required=False, allow_null=True)
    items = OrderItemWriteSerializer(many=True, write_only=True)

    class Meta:
        model = Order
        fields = [
            'id', 'customer_id', 'company_id', 'delivery_partner_id',
            'delivery_address', 'notes', 'scheduled_delivery_date',
            'scheduled_delivery_time', 'items'
        ]

    def validate_items(self, value):
        if not value:
            raise serializers.ValidationError("Order must include at least one item.")
        return value

    def validate(self, attrs):
        customer_id = attrs.get('customer_id')
        company_id = attrs.get('company_id')
        user = self.context['request'].user if 'request' in self.context else None

        # If user is owner/staff placing an order, require explicit registered customer profile.
        # Corporate entity selection (company_id) is optional and does not replace customer selection.
        is_staff_or_owner = user and (user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner'))
        is_delivery = user and hasattr(user, 'profile') and user.profile.role == 'delivery'

        if is_staff_or_owner or is_delivery:
            if not customer_id:
                raise serializers.ValidationError({
                    'customer_id': "A registered customer must be selected to create an order."
                })
        else:
            # A customer account orders only for itself. Accepting these would bill someone else
            # and show their name, phone and address.
            for field in ('customer_id', 'company_id', 'delivery_partner_id'):
                if attrs.get(field):
                    raise serializers.ValidationError({field: "Only the business can set this."})
            # Their own record gives them their agreed prices and puts the order on their monthly bill
            record = getattr(user, 'customer_record', None)
            if record:
                customer_id = attrs['customer_id'] = record.id

        # If placed by Delivery Partner, enforce that delivery_partner_id is their own profile
        if is_delivery:
            from deliveries.models import DeliveryPartner
            partner = DeliveryPartner.objects.filter(user=user).first()
            if not partner:
                raise serializers.ValidationError({'delivery_partner_id': "No delivery partner profile linked to your account."})
            # Force assigned partner to be themselves
            attrs['delivery_partner_id'] = partner.id
            # Prices on partner-placed orders come only from the server price list:
            # a partner may not request a discount by sending requested_price.
            for item in attrs.get('items', []):
                item.pop('requested_price', None)

        if customer_id:
            from billing.models import Customer
            try:
                Customer.objects.get(id=customer_id)
            except Customer.DoesNotExist:
                raise serializers.ValidationError({'customer_id': 'Selected customer does not exist.'})

        if company_id:
            from billing.models import Company
            try:
                Company.objects.get(id=company_id)
            except Company.DoesNotExist:
                raise serializers.ValidationError({'company_id': 'Selected company does not exist.'})

        return attrs

    def create(self, validated_data):
        items_data = validated_data.pop('items')
        customer_id = validated_data.pop('customer_id', None)
        company_id = validated_data.pop('company_id', None)
        delivery_partner_id = validated_data.pop('delivery_partner_id', None)
        user = self.context['request'].user

        customer_profile = None
        if customer_id:
            from billing.models import Customer
            try:
                customer_profile = Customer.objects.get(id=customer_id)
            except Customer.DoesNotExist:
                raise serializers.ValidationError({'customer_id': 'Customer does not exist.'})

        company = None
        if company_id:
            from billing.models import Company
            try:
                company = Company.objects.get(id=company_id)
            except Company.DoesNotExist:
                raise serializers.ValidationError({'company_id': 'Company does not exist.'})
        elif customer_profile and customer_profile.company:
            company = customer_profile.company

        # If delivery address not provided, default to customer address
        delivery_address = validated_data.get('delivery_address') or (customer_profile.address if customer_profile else '') or 'Walk-in / Stalls'
        validated_data['delivery_address'] = delivery_address

        with transaction.atomic():
            total = Decimal('0.00')
            order = Order.objects.create(
                customer=user,
                customer_profile=customer_profile,
                company=company,
                total_amount=Decimal('0.00'),
                **validated_data
            )

            product_ids = [item['product_id'] for item in items_data]
            products = {p.id: p for p in Product.objects.filter(id__in=product_ids)}

            from billing.invoicing_service import InvoicingService

            pricing_entity = customer_profile or company

            for item_data in items_data:
                pid = item_data['product_id']
                qty = item_data['quantity']
                req_price = item_data.get('requested_price')
                disc_reason = item_data.get('discount_reason', '')

                if pid not in products:
                    raise serializers.ValidationError({'items': f"Product ID {pid} does not exist."})

                product = products[pid]
                standard_rate = InvoicingService.resolve_item_unit_price(pricing_entity, product, qty)

                # If a discounted rate is requested, create a pending approval request
                final_item_price = standard_rate
                order_item = OrderItem.objects.create(
                    order=order,
                    product=product,
                    quantity=qty,
                    price=final_item_price
                )

                if req_price is not None and req_price < standard_rate:
                    PriceOverrideRequest.objects.create(
                        order=order,
                        order_item=order_item,
                        product=product,
                        standard_price=standard_rate,
                        requested_price=req_price,
                        discount_amount=(standard_rate - req_price) * qty,
                        quantity=qty,
                        reason=disc_reason or 'Special client pricing request',
                        status='PENDING',
                        requested_by=user,
                    )

                total += (final_item_price * qty)

            order.total_amount = total
            order.save(update_fields=['total_amount'])

            # Create initial delivery assignment container (without invoice generation)
            from deliveries.models import Delivery, DeliveryPartner
            driver_user = None
            if delivery_partner_id:
                try:
                    partner = DeliveryPartner.objects.select_related('user').get(id=delivery_partner_id)
                    driver_user = partner.user
                except DeliveryPartner.DoesNotExist:
                    pass

            delivery, _ = Delivery.objects.get_or_create(
                order=order,
                defaults={
                    'driver': driver_user,
                    'status': 'assigned' if driver_user else 'assigned'
                }
            )
            if driver_user and delivery.driver != driver_user:
                delivery.driver = driver_user
                delivery.save(update_fields=['driver'])

            # Trigger FCM notification to Owner
            from notifications.services import NotificationService
            NotificationService.on_order_created(order)

            # When an order is created with an assigned Delivery Partner:
            # - Immediate delivery (no future delivery date/time specified, or scheduled for today within 30 min):
            #   notify assigned partner immediately.
            # - Future delivery (scheduled delivery date > today or delivery time > now + 30 mins):
            #   deferred to 30 mins prior to delivery time.
            if driver_user:
                import zoneinfo
                from datetime import datetime, timedelta
                kolkata_tz = zoneinfo.ZoneInfo('Asia/Kolkata')
                now_dt = timezone.now().astimezone(kolkata_tz)
                today = now_dt.date()

                is_immediate = True
                if order.scheduled_delivery_date and order.scheduled_delivery_date > today:
                    is_immediate = False
                elif order.scheduled_delivery_date == today and order.scheduled_delivery_time:
                    target_dt = datetime.combine(today, order.scheduled_delivery_time, tzinfo=kolkata_tz)
                    if target_dt > now_dt + timedelta(minutes=30):
                        is_immediate = False

                if is_immediate:
                    NotificationService.on_delivery_assigned(delivery)

        return order


class PriceOverrideRequestSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    requested_by_name = serializers.CharField(source='requested_by.username', read_only=True)
    reviewed_by_name = serializers.CharField(source='reviewed_by.username', read_only=True)

    class Meta:
        model = PriceOverrideRequest
        fields = [
            'id', 'order', 'order_item', 'product', 'product_name',
            'standard_price', 'requested_price', 'discount_amount',
            'quantity', 'reason', 'status', 'requested_by', 'requested_by_name',
            'reviewed_by', 'reviewed_by_name', 'decision_timestamp', 'review_notes', 'created_at'
        ]
        read_only_fields = [
            'id', 'order', 'order_item', 'product', 'standard_price',
            'discount_amount', 'quantity', 'requested_by', 'requested_by_name',
            'reviewed_by', 'reviewed_by_name', 'decision_timestamp', 'created_at'
        ]


class RecurringOrderItemSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    product_price = serializers.CharField(source='product.price', read_only=True)

    class Meta:
        model = RecurringOrderItem
        fields = ['id', 'product', 'product_name', 'product_price', 'quantity', 'unit_price']


class RecurringOrderItemWriteSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    quantity = serializers.IntegerField(min_value=1)
    unit_price = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, allow_null=True, min_value=Decimal('0'))


class GlobalRecurringNotificationSettingSerializer(serializers.ModelSerializer):
    class Meta:
        model = GlobalRecurringNotificationSetting
        fields = [
            'id', 'order_generation_time', 'owner_notification_time', 'partner_notification_time',
            'owner_notification_enabled', 'partner_notification_enabled', 'timezone', 'updated_at'
        ]
        read_only_fields = ['id', 'updated_at']

    def validate(self, attrs):
        instance = getattr(self, 'instance', None)
        gen_time = attrs.get('order_generation_time', getattr(instance, 'order_generation_time', None))
        owner_time = attrs.get('owner_notification_time', getattr(instance, 'owner_notification_time', None))
        partner_time = attrs.get('partner_notification_time', getattr(instance, 'partner_notification_time', None))

        if gen_time and owner_time and owner_time < gen_time:
            raise serializers.ValidationError({
                'owner_notification_time': 'Owner notification time cannot be earlier than order generation time.'
            })

        if gen_time and partner_time and partner_time < gen_time:
            raise serializers.ValidationError({
                'partner_notification_time': 'Delivery partner notification time cannot be earlier than order generation time.'
            })

        tz_val = attrs.get('timezone', getattr(instance, 'timezone', None))
        if tz_val:
            import zoneinfo
            try:
                zoneinfo.ZoneInfo(tz_val)
            except Exception:
                raise serializers.ValidationError({'timezone': f"Invalid timezone '{tz_val}'."})

        return attrs


class RecurringOrderSerializer(serializers.ModelSerializer):
    items = RecurringOrderItemSerializer(many=True, read_only=True)
    customer_name = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()
    delivery_partner_name = serializers.SerializerMethodField()
    is_scheduled_today = serializers.SerializerMethodField()
    today_order_generated = serializers.SerializerMethodField()
    today_order_id = serializers.SerializerMethodField()
    effective_notification_schedule = serializers.SerializerMethodField()

    class Meta:
        model = RecurringOrder
        fields = [
            'id', 'customer', 'customer_profile', 'customer_name', 'customer_phone',
            'company', 'delivery_partner', 'delivery_partner_name',
            'delivery_address', 'frequency', 'weekdays', 'is_paused', 'skipped_dates',
            'auto_approve', 'notes', 'created_at', 'updated_at', 'items',
            'is_scheduled_today', 'today_order_generated', 'today_order_id',
            'use_global_notification_settings', 'custom_order_generation_time',
            'custom_owner_notification_time', 'custom_partner_notification_time',
            'owner_notification_enabled', 'partner_notification_enabled',
            'effective_notification_schedule'
        ]
        read_only_fields = ['id', 'customer', 'created_at', 'updated_at', 'effective_notification_schedule']

    def get_effective_notification_schedule(self, obj):
        global_settings = GlobalRecurringNotificationSetting.get_settings()
        if obj.use_global_notification_settings:
            return {
                'is_custom': False,
                'order_generation_time': str(global_settings.order_generation_time),
                'owner_notification_time': str(global_settings.owner_notification_time),
                'partner_notification_time': str(global_settings.partner_notification_time),
                'owner_notification_enabled': global_settings.owner_notification_enabled,
                'partner_notification_enabled': global_settings.partner_notification_enabled,
                'timezone': global_settings.timezone,
            }
        else:
            return {
                'is_custom': True,
                'order_generation_time': str(obj.custom_order_generation_time) if obj.custom_order_generation_time else str(global_settings.order_generation_time),
                'owner_notification_time': str(obj.custom_owner_notification_time) if obj.custom_owner_notification_time else str(global_settings.owner_notification_time),
                'partner_notification_time': str(obj.custom_partner_notification_time) if obj.custom_partner_notification_time else str(global_settings.partner_notification_time),
                'owner_notification_enabled': obj.owner_notification_enabled,
                'partner_notification_enabled': obj.partner_notification_enabled,
                'timezone': global_settings.timezone,
            }

    def get_customer_name(self, obj):
        if obj.customer_profile:
            return obj.customer_profile.name
        if obj.company:
            return obj.company.name
        return obj.customer.get_full_name() or obj.customer.username

    def get_customer_phone(self, obj):
        if obj.customer_profile:
            return obj.customer_profile.phone
        if obj.company:
            return obj.company.phone
        return getattr(getattr(obj.customer, 'profile', None), 'phone', '')

    def get_delivery_partner_name(self, obj):
        return obj.delivery_partner.name if obj.delivery_partner else None

    def get_is_scheduled_today(self, obj):
        return obj.is_scheduled_for_date(timezone.now().date())

    def get_today_order_generated(self, obj):
        today = timezone.now().date()
        return obj.executions.filter(execution_date=today).exists()

    def get_today_order_id(self, obj):
        today = timezone.now().date()
        exec_obj = obj.executions.filter(execution_date=today).first()
        return exec_obj.order_id if exec_obj else None


class RecurringOrderCreateUpdateSerializer(serializers.ModelSerializer):
    customer_id = serializers.IntegerField(required=False, allow_null=True)
    delivery_partner_id = serializers.IntegerField(required=False, allow_null=True)
    items = RecurringOrderItemWriteSerializer(many=True, write_only=True)

    class Meta:
        model = RecurringOrder
        fields = [
            'id', 'customer_id', 'delivery_partner_id', 'delivery_address',
            'frequency', 'weekdays', 'is_paused', 'auto_approve', 'notes', 'items',
            'use_global_notification_settings', 'custom_order_generation_time',
            'custom_owner_notification_time', 'custom_partner_notification_time',
            'owner_notification_enabled', 'partner_notification_enabled'
        ]

    def validate(self, attrs):
        use_global = attrs.get(
            'use_global_notification_settings',
            getattr(self.instance, 'use_global_notification_settings', True) if self.instance else True
        )
        if not use_global:
            gen_time = attrs.get(
                'custom_order_generation_time',
                getattr(self.instance, 'custom_order_generation_time', None) if self.instance else None
            )
            owner_time = attrs.get(
                'custom_owner_notification_time',
                getattr(self.instance, 'custom_owner_notification_time', None) if self.instance else None
            )
            partner_time = attrs.get(
                'custom_partner_notification_time',
                getattr(self.instance, 'custom_partner_notification_time', None) if self.instance else None
            )

            if not gen_time:
                raise serializers.ValidationError({
                    'custom_order_generation_time': 'Order generation time is required when custom notification schedule is enabled.'
                })
            if not owner_time:
                raise serializers.ValidationError({
                    'custom_owner_notification_time': 'Owner notification time is required when custom notification schedule is enabled.'
                })
            if not partner_time:
                raise serializers.ValidationError({
                    'custom_partner_notification_time': 'Delivery partner notification time is required when custom notification schedule is enabled.'
                })

            if gen_time and owner_time and owner_time < gen_time:
                raise serializers.ValidationError({
                    'custom_owner_notification_time': 'Owner notification time cannot be earlier than order generation time.'
                })
            if gen_time and partner_time and partner_time < gen_time:
                raise serializers.ValidationError({
                    'custom_partner_notification_time': 'Delivery partner notification time cannot be earlier than order generation time.'
                })
        return attrs

    def validate_items(self, value):
        if not value:
            raise serializers.ValidationError("Recurring order must have at least one product item.")
        return value

    def create(self, validated_data):
        items_data = validated_data.pop('items')
        customer_id = validated_data.pop('customer_id', None)
        partner_id = validated_data.pop('delivery_partner_id', None)
        request_user = self.context['request'].user

        customer_profile = None
        target_user = request_user
        if customer_id:
            from billing.models import Customer
            try:
                customer_profile = Customer.objects.get(id=customer_id)
            except Customer.DoesNotExist:
                raise serializers.ValidationError({'customer_id': 'Customer does not exist.'})
            # Link to customer's user account if its phone is proven, else owner
            target_user = trusted_user_for_phone(customer_profile.phone) or request_user

        delivery_partner = None
        if partner_id:
            from deliveries.models import DeliveryPartner
            try:
                delivery_partner = DeliveryPartner.objects.get(id=partner_id)
            except DeliveryPartner.DoesNotExist:
                raise serializers.ValidationError({'delivery_partner_id': 'Delivery partner does not exist.'})

        delivery_address = validated_data.get('delivery_address') or (customer_profile.address if customer_profile else '') or 'Walk-in / Stalls'
        validated_data['delivery_address'] = delivery_address

        with transaction.atomic():
            rec_order = RecurringOrder.objects.create(
                customer=target_user,
                customer_profile=customer_profile,
                company=customer_profile.company if customer_profile else None,
                delivery_partner=delivery_partner,
                **validated_data
            )

            product_ids = [item['product_id'] for item in items_data]
            products = {p.id: p for p in Product.objects.filter(id__in=product_ids)}

            for item in items_data:
                pid = item['product_id']
                if pid not in products:
                    raise serializers.ValidationError({'items': f"Product ID {pid} does not exist."})
                prod = products[pid]
                item_unit_price = item.get('unit_price')
                if item_unit_price is None or item_unit_price <= 0:
                    item_unit_price = prod.price or Decimal('0.00')

                RecurringOrderItem.objects.create(
                    recurring_order=rec_order,
                    product=prod,
                    quantity=item['quantity'],
                    unit_price=item_unit_price
                )

        return rec_order

    def update(self, instance, validated_data):
        items_data = validated_data.pop('items', None)
        partner_id = validated_data.pop('delivery_partner_id', None)
        customer_id = validated_data.pop('customer_id', None)

        if partner_id is not None:
            if partner_id == 0 or partner_id == '' or partner_id is None:
                instance.delivery_partner = None
            else:
                from deliveries.models import DeliveryPartner
                try:
                    instance.delivery_partner = DeliveryPartner.objects.get(id=partner_id)
                except DeliveryPartner.DoesNotExist:
                    raise serializers.ValidationError({'delivery_partner_id': 'Delivery partner does not exist.'})

        if customer_id is not None:
            if customer_id == 0 or customer_id == '':
                instance.customer_profile = None
                instance.company = None
            else:
                from billing.models import Customer
                try:
                    cust_obj = Customer.objects.get(id=customer_id)
                    instance.customer_profile = cust_obj
                    instance.company = cust_obj.company
                    # Link to customer's user account if its phone is proven, else owner. Never keep the
                    # previous account: it could belong to a different customer.
                    instance.customer = trusted_user_for_phone(cust_obj.phone) or self.context['request'].user
                except Customer.DoesNotExist:
                    raise serializers.ValidationError({'customer_id': 'Customer does not exist.'})

        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()

            # Update items if provided (Future orders only - does not affect historical orders)
            if items_data is not None:
                instance.items.all().delete()
                product_ids = [item['product_id'] for item in items_data]
                products = {p.id: p for p in Product.objects.filter(id__in=product_ids)}
                for item in items_data:
                    pid = item['product_id']
                    if pid not in products:
                        raise serializers.ValidationError({'items': f"Product ID {pid} does not exist."})
                    prod = products[pid]
                    item_unit_price = item.get('unit_price')
                    if item_unit_price is None or item_unit_price <= 0:
                        item_unit_price = prod.price or Decimal('0.00')

                    RecurringOrderItem.objects.create(
                        recurring_order=instance,
                        product=prod,
                        quantity=item['quantity'],
                        unit_price=item_unit_price
                    )

        return instance


# ============================================================================
# APPROVED FEATURE: DAILY DELIVERY SCHEDULE SERIALIZERS
# ============================================================================

class DailyDeliveryScheduleSlotSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    product_price = serializers.DecimalField(source='product.price', max_digits=10, decimal_places=2, read_only=True)

    class Meta:
        model = DailyDeliveryScheduleSlot
        fields = ['id', 'delivery_time', 'product', 'product_name', 'product_price', 'quantity', 'unit_price']


class DailyDeliveryScheduleSlotWriteSerializer(serializers.Serializer):
    delivery_time = serializers.TimeField()
    product_id = serializers.IntegerField()
    quantity = serializers.IntegerField(min_value=1)
    unit_price = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True, default=Decimal('0.00'), min_value=Decimal('0'))


class DailyDeliveryScheduleItemSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    product_price = serializers.DecimalField(source='product.price', max_digits=10, decimal_places=2, read_only=True)

    class Meta:
        model = DailyDeliveryScheduleItem
        fields = ['id', 'product', 'product_name', 'product_price', 'quantity', 'unit_price']


class DailyDeliveryScheduleItemWriteSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    quantity = serializers.IntegerField(min_value=1)
    unit_price = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True, default=Decimal('0.00'), min_value=Decimal('0'))


class ScheduleCancellationExceptionSerializer(serializers.ModelSerializer):
    class Meta:
        model = ScheduleCancellationException
        fields = ['id', 'cancelled_date', 'reason', 'created_at']


class DailyDeliveryScheduleSerializer(serializers.ModelSerializer):
    items = DailyDeliveryScheduleItemSerializer(many=True, read_only=True)
    slots = DailyDeliveryScheduleSlotSerializer(many=True, read_only=True)
    cancellation_exceptions = ScheduleCancellationExceptionSerializer(many=True, read_only=True)
    customer_name = serializers.CharField(source='customer_profile.name', read_only=True)
    customer_phone = serializers.CharField(source='customer_profile.phone', read_only=True)
    delivery_partner_name = serializers.CharField(source='delivery_partner.name', read_only=True)
    delivery_partner_phone = serializers.CharField(source='delivery_partner.phone', read_only=True)
    next_scheduled_delivery = serializers.SerializerMethodField()

    class Meta:
        model = DailyDeliverySchedule
        fields = [
            'id', 'customer_profile', 'customer_name', 'customer_phone',
            'delivery_partner', 'delivery_partner_name', 'delivery_partner_phone',
            'delivery_time', 'notification_lead_time_minutes', 'weekdays',
            'delivery_address', 'start_date', 'end_date', 'is_active', 'notes',
            'created_at', 'updated_at', 'items', 'slots', 'cancellation_exceptions',
            'next_scheduled_delivery'
        ]

    def get_next_scheduled_delivery(self, obj) -> str:
        """Finds next eligible delivery date within next 14 days."""
        from datetime import date, timedelta
        from django.utils import timezone
        import zoneinfo
        tz = zoneinfo.ZoneInfo('Asia/Kolkata')
        today = timezone.now().astimezone(tz).date()

        for offset in range(0, 15):
            candidate = today + timedelta(days=offset)
            if obj.is_eligible_for_date(candidate):
                return candidate.isoformat()
        return None


class DailyDeliveryScheduleWriteSerializer(serializers.ModelSerializer):
    customer_id = serializers.IntegerField(write_only=True)
    delivery_partner_id = serializers.IntegerField(write_only=True)
    items = DailyDeliveryScheduleItemWriteSerializer(many=True, write_only=True, required=False)
    slots = DailyDeliveryScheduleSlotWriteSerializer(many=True, write_only=True, required=False)

    class Meta:
        model = DailyDeliverySchedule
        fields = [
            'id', 'customer_id', 'delivery_partner_id', 'delivery_time',
            'notification_lead_time_minutes', 'weekdays', 'delivery_address',
            'start_date', 'end_date', 'is_active', 'notes', 'items', 'slots'
        ]

    def validate(self, attrs):
        from billing.models import Customer
        from deliveries.models import DeliveryPartner

        customer_id = attrs.get('customer_id')
        if customer_id:
            try:
                cust = Customer.objects.select_related('company').get(id=customer_id)
                self.context['validated_customer'] = cust
            except Customer.DoesNotExist:
                raise serializers.ValidationError({'customer_id': 'Customer profile does not exist.'})

        partner_id = attrs.get('delivery_partner_id')
        if partner_id:
            try:
                partner = DeliveryPartner.objects.get(id=partner_id)
                self.context['validated_partner'] = partner
            except DeliveryPartner.DoesNotExist:
                raise serializers.ValidationError({'delivery_partner_id': 'Delivery partner does not exist.'})

        items = attrs.get('items', [])
        slots = attrs.get('slots', [])
        if not items and not slots and self.instance is None:
            raise serializers.ValidationError({'items': 'At least one delivery item or slot is required.'})

        # Several products may share a delivery time (one order per time is generated);
        # only the same product twice at the same time is invalid (matches the DB constraint).
        if slots:
            keys = [(str(s['delivery_time'])[:5], s['product_id']) for s in slots]
            if len(keys) != len(set(keys)):
                raise serializers.ValidationError({'slots': 'Each product can be added only once per delivery time.'})

        return attrs

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        slots_data = validated_data.pop('slots', [])
        validated_data.pop('customer_id', None)
        validated_data.pop('delivery_partner_id', None)

        customer = self.context['validated_customer']
        partner = self.context['validated_partner']

        target_user = trusted_user_for_phone(customer.phone) or self.context['request'].user

        address = validated_data.pop('delivery_address', None) or customer.address or ''

        # If slots are provided and delivery_time is not explicitly set or needs default, take first slot time
        if slots_data and ('delivery_time' not in validated_data or not validated_data['delivery_time']):
            validated_data['delivery_time'] = slots_data[0]['delivery_time']

        with transaction.atomic():
            schedule = DailyDeliverySchedule.objects.create(
                customer_profile=customer,
                customer_user=target_user,
                delivery_partner=partner,
                delivery_address=address,
                **validated_data
            )

            all_product_ids = [it['product_id'] for it in items_data] + [s['product_id'] for s in slots_data]
            products = {p.id: p for p in Product.objects.filter(id__in=set(all_product_ids))}

            for it in items_data:
                pid = it['product_id']
                if pid not in products:
                    raise serializers.ValidationError({'items': f"Product {pid} does not exist."})
                prod = products[pid]
                uprice = it.get('unit_price') or prod.price or Decimal('0.00')
                DailyDeliveryScheduleItem.objects.create(
                    schedule=schedule,
                    product=prod,
                    quantity=it['quantity'],
                    unit_price=uprice
                )

            for s in slots_data:
                pid = s['product_id']
                if pid not in products:
                    raise serializers.ValidationError({'slots': f"Product {pid} does not exist."})
                prod = products[pid]
                uprice = s.get('unit_price') or prod.price or Decimal('0.00')
                DailyDeliveryScheduleSlot.objects.create(
                    schedule=schedule,
                    delivery_time=s['delivery_time'],
                    product=prod,
                    quantity=s['quantity'],
                    unit_price=uprice
                )

        return schedule

    def update(self, instance, validated_data):
        items_data = validated_data.pop('items', None)
        slots_data = validated_data.pop('slots', None)
        validated_data.pop('customer_id', None)
        partner_id = validated_data.pop('delivery_partner_id', None)

        if 'validated_customer' in self.context:
            customer = self.context['validated_customer']
            instance.customer_profile = customer
            instance.customer_user = trusted_user_for_phone(customer.phone) or self.context['request'].user

        if partner_id and 'validated_partner' in self.context:
            instance.delivery_partner = self.context['validated_partner']

        with transaction.atomic():
            for attr, val in validated_data.items():
                setattr(instance, attr, val)
            instance.save()

            user = self.context['request'].user
            if items_data is not None:
                agreed_prices = dict(instance.items.values_list('product_id', 'unit_price'))
                instance.items.all().delete()
                product_ids = [it['product_id'] for it in items_data]
                products = {p.id: p for p in Product.objects.filter(id__in=product_ids)}
                for it in items_data:
                    pid = it['product_id']
                    if pid not in products:
                        raise serializers.ValidationError({'items': f"Product {pid} does not exist."})
                    prod = products[pid]
                    uprice = schedule_item_price(user, instance, it, prod, agreed_prices)
                    DailyDeliveryScheduleItem.objects.create(
                        schedule=instance,
                        product=prod,
                        quantity=it['quantity'],
                        unit_price=uprice
                    )

            if slots_data is not None:
                agreed_prices = dict(instance.slots.values_list('product_id', 'unit_price'))
                instance.slots.all().delete()
                slot_product_ids = [s['product_id'] for s in slots_data]
                products = {p.id: p for p in Product.objects.filter(id__in=slot_product_ids)}
                for s in slots_data:
                    pid = s['product_id']
                    if pid not in products:
                        raise serializers.ValidationError({'slots': f"Product {pid} does not exist."})
                    prod = products[pid]
                    uprice = schedule_item_price(user, instance, s, prod, agreed_prices)
                    DailyDeliveryScheduleSlot.objects.create(
                        schedule=instance,
                        delivery_time=s['delivery_time'],
                        product=prod,
                        quantity=s['quantity'],
                        unit_price=uprice
                    )

        return instance

