import datetime
import logging
from zoneinfo import ZoneInfo
from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from django.db import transaction
from django.db.models import Q
from decimal import Decimal
from .models import (
    Order, OrderItem, PriceOverrideRequest, RecurringOrder, RecurringOrderItem,
    RecurringOrderExecution, GlobalRecurringNotificationSetting,
    DailyDeliverySchedule, DailyDeliveryScheduleItem, DailyDeliveryScheduleSlot, ScheduleCancellationException
)
from .serializers import (
    OrderSerializer,
    OrderCreateSerializer,
    OrderEditSerializer,
    PriceOverrideRequestSerializer,
    RecurringOrderSerializer,
    RecurringOrderCreateUpdateSerializer,
    DailyDeliveryScheduleSerializer,
    DailyDeliveryScheduleWriteSerializer,
    ScheduleCancellationExceptionSerializer,
    GlobalRecurringNotificationSettingSerializer,
)
from billing.invoicing_service import InvoicingService
from billing.serializers import InvoiceDetailSerializer
from accounts.permissions import IsOwnerOrReadOnly, IsOwnerUser
from deliveries.views import OptionalPagination

logger = logging.getLogger(__name__)

class OrderViewSet(viewsets.ModelViewSet):
    """
    Handles orders with role-based access and strict state machine transitions:
    - Customers: can view and create their own orders; can ONLY cancel if still 'pending'.
    - Owners/Admins: full access to view, update statuses following the state machine, manage all orders.
    - Delivery Partners: can view orders assigned to them.
    - Manual Owner Invoicing: invoice_preview and generate_invoice actions.
    """
    queryset = Order.objects.all()
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = OptionalPagination

    ALLOWED_TRANSITIONS = {
        'pending': ['accepted', 'cancelled'],
        'accepted': ['preparing', 'cancelled'],
        'preparing': ['out_for_delivery', 'cancelled'],
        'out_for_delivery': ['delivered', 'cancelled'],
        'delivered': [],
        'cancelled': [],
    }

    def get_serializer_class(self):
        if self.action == 'create':
            return OrderCreateSerializer
        if self.action in ['update', 'partial_update']:
            if hasattr(self, 'request') and self.request and ('items' in self.request.data or 'notes' in self.request.data or 'delivery_address' in self.request.data):
                return OrderEditSerializer
        return OrderSerializer

    def get_queryset(self):
        user = self.request.user
        queryset = Order.objects.select_related('customer', 'company').prefetch_related('items__product').order_by('-created_at')

        if not user or not user.is_authenticated:
            return Order.objects.none()

        if user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner'):
            status_param = self.request.query_params.get('status')
            company_id = self.request.query_params.get('company')
            customer_id = self.request.query_params.get('customer')
            unbilled_param = self.request.query_params.get('unbilled')
            if status_param:
                if status_param == 'delivered':
                    # Support orders explicitly marked delivered or where assigned delivery completed
                    queryset = queryset.filter(Q(status='delivered') | Q(delivery__status='delivered'))
                else:
                    queryset = queryset.filter(status=status_param)
            if company_id:
                queryset = queryset.filter(company_id=company_id)
            if customer_id:
                queryset = queryset.filter(Q(customer_profile_id=customer_id) | Q(customer_id=customer_id))
            search = self.request.query_params.get('search', '').strip()
            if search:
                match = (Q(customer_profile__name__icontains=search) | Q(customer_profile__phone__icontains=search)
                         | Q(company__name__icontains=search))
                number = search.upper().removeprefix('ORD-').lstrip('#')
                if number.isascii() and number.isdigit() and len(number) < 10:
                    match |= Q(id=int(number))
                queryset = queryset.filter(match)
            if self.request.query_params.get('date'):
                # Orders for one day in India: the delivery date, or the order date when none is set
                try:
                    day = datetime.date.fromisoformat(self.request.query_params['date'])
                except ValueError:
                    raise ValidationError({'date': 'Use the format YYYY-MM-DD.'})
                start = datetime.datetime.combine(day, datetime.time.min, tzinfo=ZoneInfo('Asia/Kolkata'))
                queryset = queryset.filter(
                    Q(scheduled_delivery_date=day) |
                    Q(scheduled_delivery_date__isnull=True, created_at__gte=start,
                      created_at__lt=start + datetime.timedelta(days=1)))
            if unbilled_param in ('true', '1', 'True'):
                # Filter for orders that have NO invoice and NO order_billing
                queryset = queryset.filter(invoice__isnull=True, order_billing__isnull=True)
            return queryset

        if hasattr(user, 'profile') and user.profile.role == 'delivery':
            return queryset.filter(
                Q(delivery__driver=user) |
                Q(delivery__driver__partner_profile__user=user) |
                Q(daily_schedule_execution__schedule__delivery_partner__user=user) |
                Q(recurring_execution__recurring_order__delivery_partner__user=user)
            ).distinct()

        # Their own orders, plus orders the owner placed for them
        return queryset.filter(Q(customer=user) | Q(customer_profile__user=user))

    def perform_update(self, serializer):
        user = self.request.user
        instance = serializer.instance
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        is_assigned_driver = hasattr(instance, 'delivery') and instance.delivery and instance.delivery.driver == user

        if 'customer' in self.request.data:
            raise PermissionDenied("Order customer cannot be reassigned.")
        if not is_owner and ('customer_profile' in self.request.data or 'company' in self.request.data):
            raise PermissionDenied("Only the owner can change who an order is billed to.")

        # Prevent editing of delivered or cancelled orders
        if instance.status in ('delivered', 'cancelled'):
            raise ValidationError({'error': f"Cannot modify an order that is already '{instance.status}'."})
        if hasattr(instance, 'delivery') and instance.delivery and instance.delivery.status in ('delivered', 'failed'):
            raise ValidationError({'error': f"Cannot modify an order whose delivery is '{instance.delivery.status}'."})

        # Permissions check: Only Owner, Customer (if pending), or assigned Delivery Partner can update
        if not is_owner and not is_assigned_driver and instance.customer != user:
            raise PermissionDenied("You do not have permission to modify this order.")

        # Prevent delivery partner from modifying in-progress deliveries (picked_up / on_the_way)
        if not is_owner and is_assigned_driver:
            if instance.status in ('preparing', 'out_for_delivery') or (
                hasattr(instance, 'delivery') and instance.delivery and instance.delivery.status in ('picked_up', 'on_the_way')
            ):
                raise ValidationError({'error': "Cannot modify an order that is already in progress. Only upcoming orders can be modified."})

        new_status = self.request.data.get('status')
        current_status = instance.status

        if not is_owner:
            if is_assigned_driver:
                # Delivery Partner can edit upcoming order items/details, but status changes should use cancel-order or delivery status
                if new_status and new_status != current_status:
                    if new_status == 'cancelled':
                        raise ValidationError({'status': "Use the cancel-order action to cancel with a mandatory reason."})
                    else:
                        raise PermissionDenied("Delivery partners update progress status via the delivery service.")
            else:
                # Customer
                if new_status == 'cancelled':
                    if current_status != 'pending':
                        raise ValidationError({
                            'status': f"Cannot cancel order in '{current_status}' status. Only pending orders can be cancelled."
                        })
                    serializer.save(status='cancelled')
                    return
                raise PermissionDenied("Customers can only cancel pending orders. Status cannot be modified.")

        if new_status and new_status != current_status:
            allowed = self.ALLOWED_TRANSITIONS.get(current_status, [])
            if new_status not in allowed:
                raise ValidationError({
                    'status': f"Invalid status transition from '{current_status}' to '{new_status}'. Allowed transitions: {allowed}"
                })

        instance = serializer.save()

        # If updated by assigned Delivery Partner, notify Owner about order detail / slot changes
        if not is_owner and is_assigned_driver:
            try:
                from notifications.services import NotificationService
                c_name = instance.customer_profile.name if instance.customer_profile else instance.customer.username
                NotificationService.on_schedule_modified_by_partner(
                    schedule=getattr(instance, 'daily_schedule_execution', None) and instance.daily_schedule_execution.schedule or None,
                    action_type="Order Delivery Updated",
                    details=f"Order #{instance.id} for {c_name} updated by partner (time: {instance.scheduled_delivery_time or 'standard'})",
                    partner_user=user,
                ) if getattr(instance, 'daily_schedule_execution', None) else NotificationService.send_to_role(
                    role='owner',
                    title=f"Order #{instance.id} Updated by Delivery Partner",
                    body=f"{user.get_full_name() or user.username} updated details for Order #{instance.id} ({c_name}).",
                    data={'type': 'order_updated_by_partner', 'order_id': instance.id, 'screen': 'Orders'}
                )
            except Exception as e:
                logger.warning(f"Failed to notify owner of order update by partner: {e}")

        if new_status and new_status != current_status:
            from notifications.services import NotificationService
            NotificationService.on_order_status_updated(instance)

    def perform_destroy(self, instance):
        user = self.request.user
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        if not is_owner:
            raise PermissionDenied("Only owners or admins can delete orders.")
        if instance.has_invoice:
            raise ValidationError({'error': 'Cannot delete order that has an associated official invoice.'})
        instance.delete()

    @action(detail=True, methods=['post'], url_path='cancel-order')
    def cancel_order(self, request, pk=None):
        """
        Cancel an upcoming order with a mandatory cancellation reason.
        Enforces permissions:
        - Owner/Admin: can cancel any non-completed, non-invoiced order.
        - Assigned Delivery Boy: can cancel only his own assigned upcoming order.
        Completed orders (status='delivered' or delivery status='delivered') cannot be cancelled.
        """
        order = self.get_object()
        user = request.user
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        is_assigned_driver = hasattr(order, 'delivery') and order.delivery and order.delivery.driver == user

        if not is_owner and not is_assigned_driver:
            raise PermissionDenied("You do not have permission to cancel this order.")

        # Prevent cancellation of completed or already cancelled orders
        if order.status in ('delivered', 'cancelled'):
            raise ValidationError({'error': f"Cannot cancel order in '{order.status}' status."})
        if hasattr(order, 'delivery') and order.delivery and order.delivery.status == 'delivered':
            raise ValidationError({'error': "Cannot cancel an order that has already been delivered."})
        if order.has_invoice:
            raise ValidationError({'error': "Cannot cancel an order with an official invoice attached."})

        reason = request.data.get('reason', '').strip()
        if not reason:
            raise ValidationError({'reason': 'Cancellation reason is mandatory.'})

        with transaction.atomic():
            order.status = 'cancelled'
            order.notes = f"{order.notes}\n[Cancelled]: {reason}" if order.notes else f"[Cancelled]: {reason}"
            order.save(update_fields=['status', 'notes', 'updated_at'])

            if hasattr(order, 'delivery') and order.delivery:
                order.delivery.status = 'failed'
                order.delivery.failure_reason = reason
                order.delivery.save(update_fields=['status', 'failure_reason', 'updated_at'])

            from notifications.services import NotificationService
            NotificationService.on_order_status_updated(order)

            # If cancelled by assigned delivery partner, notify Owner with mandatory reason
            if not is_owner and is_assigned_driver:
                c_name = order.customer_profile.name if order.customer_profile else order.customer.username
                NotificationService.send_to_role(
                    role='owner',
                    title=f"Order #{order.id} Cancelled by Partner",
                    body=f"{user.get_full_name() or user.username} cancelled delivery for {c_name}. Reason: {reason}",
                    data={
                        'type': 'order_cancelled_by_partner',
                        'order_id': order.id,
                        'reason': reason,
                        'screen': 'Orders'
                    }
                )

        return Response({
            'success': True,
            'message': f"Order #{order.id} has been cancelled successfully.",
            'order': OrderSerializer(order).data,
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'], url_path='invoice-preview')
    def invoice_preview(self, request, pk=None):
        """
        Owner Review Screen before generating manual invoice:
        - Displays company, ordered quantities, delivered quantities (from DeliveryItem)
        - Highlights discrepancies
        - Recalculates unit prices and approved discounts on the backend
        """
        order = self.get_object()
        user = request.user
        if not (user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')):
            raise PermissionDenied("Only the owner can preview invoice generation.")

        company = order.company
        delivery = getattr(order, 'delivery', None)
        delivered_map = {}
        if delivery:
            for d_item in delivery.delivered_items.all():
                if d_item.product_id:
                    delivered_map[d_item.product_id] = d_item.delivered_quantity

        items_preview = []
        subtotal = Decimal('0.00')
        total_discount = Decimal('0.00')

        for item in order.items.select_related('product').all():
            p = item.product
            ordered_qty = item.quantity
            delivered_qty = delivered_map.get(p.id, ordered_qty) if delivery else ordered_qty
            has_discrepancy = (delivered_qty != ordered_qty)

            # Resolve base price
            base_price = InvoicingService.resolve_item_unit_price(company, p, delivered_qty)

            # Check approved discount
            override = PriceOverrideRequest.objects.filter(
                order=order, product=p, status='APPROVED'
            ).order_by('-decision_timestamp').first()

            effective_price = override.requested_price if override else base_price
            discount_per_unit = max(Decimal('0.00'), base_price - effective_price)
            line_total = effective_price * delivered_qty

            subtotal += (base_price * delivered_qty)
            total_discount += (discount_per_unit * delivered_qty)

            items_preview.append({
                'product_id': p.id,
                'product_name': p.name,
                'ordered_quantity': ordered_qty,
                'delivered_quantity': delivered_qty,
                'has_discrepancy': has_discrepancy,
                'standard_rate': str(base_price),
                'approved_discount_per_unit': str(discount_per_unit),
                'effective_rate': str(effective_price),
                'recommended_quantity': delivered_qty,
                'line_total': str(line_total),
            })

        grand_total = max(Decimal('0.00'), subtotal - total_discount)

        return Response({
            'order_id': order.id,
            'company': {
                'id': company.id if company else None,
                'name': company.name if company else order.customer.username,
                'phone': company.phone if company else getattr(order.customer.profile, 'phone', ''),
            },
            'has_existing_invoice': order.has_invoice,
            'existing_invoice_number': order.invoice.invoice_number if order.has_invoice else None,
            'delivery_status': delivery.status if delivery else 'No delivery assigned',
            'items': items_preview,
            'subtotal': str(subtotal),
            'discount_total': str(total_discount),
            'grand_total': str(grand_total),
        })

    @action(detail=True, methods=['post'], url_path='generate-invoice')
    def generate_invoice(self, request, pk=None):
        """
        Explicit Manual Invoice Generation by Owner:
        - Never automatically called upon order or delivery creation.
        - Idempotent: enforces 1:1 uniqueness (HTTP 409 Conflict if already exists).
        - Validates owner-confirmed quantities and recalculates all totals on backend.
        """
        order = self.get_object()
        user = request.user
        if not (user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')):
            raise PermissionDenied("Only the owner can generate official invoices.")

        if order.has_invoice:
            return Response({
                'error': f"Invoice #{order.invoice.invoice_number} already exists for this order.",
                'invoice_id': order.invoice.id,
                'invoice_number': order.invoice.invoice_number,
            }, status=status.HTTP_409_CONFLICT)

        items_payload = request.data.get('items', [])
        notes = request.data.get('notes', '')

        # If items not provided, default to order's actual delivered quantities
        if not items_payload:
            delivery = getattr(order, 'delivery', None)
            delivered_map = {}
            if delivery:
                for d in delivery.delivered_items.all():
                    if d.product_id:
                        delivered_map[d.product_id] = d.delivered_quantity

            items_payload = [
                {
                    'product_id': it.product_id,
                    'quantity': delivered_map.get(it.product_id, it.quantity)
                }
                for it in order.items.all() if it.product_id
            ]

        invoice = InvoicingService.generate_manual_invoice(
            order=order,
            confirmed_items=items_payload,
            owner_user=user,
            notes=notes,
            discount_amount=request.data.get('discount_amount'),
            due_date=request.data.get('due_date'),
        )

        return Response(InvoiceDetailSerializer(invoice).data, status=status.HTTP_201_CREATED)


class PriceOverrideRequestViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Owner-Only Discount and Price Override approval queue:
    - View pending requests
    - Approve or reject with review notes
    Read-only apart from `review`, so a requester cannot approve or change their own request.
    """
    queryset = PriceOverrideRequest.objects.select_related('order', 'product', 'requested_by', 'reviewed_by').all().order_by('-created_at')
    serializer_class = PriceOverrideRequestSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner'):
            status_param = self.request.query_params.get('status')
            if status_param:
                return self.queryset.filter(status=status_param.upper())
            return self.queryset
        return self.queryset.filter(requested_by=user)

    @action(detail=True, methods=['post'])
    def review(self, request, pk=None):
        """
        Owner reviews price override request:
        Body: { "decision": "APPROVED" | "REJECTED", "notes": "..." }
        """
        override_request = self.get_object()
        user = request.user
        if not (user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')):
            raise PermissionDenied("Only the owner can approve or reject price overrides.")

        decision = request.data.get('decision', '').upper()
        if decision not in ('APPROVED', 'REJECTED'):
            raise ValidationError({'decision': "Decision must be 'APPROVED' or 'REJECTED'."})

        notes = request.data.get('notes', '')

        override_request.status = decision
        override_request.reviewed_by = user
        override_request.decision_timestamp = timezone.now()
        override_request.review_notes = notes
        override_request.save(update_fields=['status', 'reviewed_by', 'decision_timestamp', 'review_notes'])

        return Response(PriceOverrideRequestSerializer(override_request).data)


class RecurringOrderViewSet(viewsets.ModelViewSet):
    """
    Recurring Orders Management:
    - Template creation for regular customers (daily or specific weekdays)
    - Pause / Resume recurring schedule
    - Skip a specific date
    - Generate today's actual Order with duplicate prevention
    - Delivery partner assignment
    - Template edits apply to future orders only
    """
    queryset = RecurringOrder.objects.select_related(
        'customer', 'customer_profile', 'company', 'delivery_partner'
    ).prefetch_related('items__product', 'executions').order_by('-created_at')
    # Templates set customers and prices and create orders, so only the owner may change or run them
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrReadOnly]

    def get_serializer_class(self):
        if self.action in ('create', 'update', 'partial_update'):
            return RecurringOrderCreateUpdateSerializer
        return RecurringOrderSerializer

    def get_queryset(self):
        user = self.request.user
        if not user or not user.is_authenticated:
            return RecurringOrder.objects.none()

        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        qs = self.queryset
        if not is_owner:
            qs = qs.filter(Q(customer=user) | Q(customer_profile__user=user))

        # Filters: customer, is_paused
        cust_id = self.request.query_params.get('customer')
        if cust_id:
            qs = qs.filter(customer_profile_id=cust_id)
        is_paused = self.request.query_params.get('is_paused')
        if is_paused is not None:
            qs = qs.filter(is_paused=(is_paused.lower() in ('true', '1')))
        return qs

    @action(detail=True, methods=['post'], url_path='pause')
    def pause(self, request, pk=None):
        rec_order = self.get_object()
        rec_order.is_paused = True
        rec_order.save(update_fields=['is_paused'])
        return Response({'status': 'paused', 'id': rec_order.id})

    @action(detail=True, methods=['post'], url_path='resume')
    def resume(self, request, pk=None):
        rec_order = self.get_object()
        rec_order.is_paused = False
        rec_order.save(update_fields=['is_paused'])
        return Response({'status': 'resumed', 'id': rec_order.id})

    @action(detail=True, methods=['post'], url_path='skip-date')
    def skip_date(self, request, pk=None):
        """
        Skip a specific date for this recurring order:
        Body: { "date": "YYYY-MM-DD" }
        """
        rec_order = self.get_object()
        date_str = request.data.get('date')
        if not date_str:
            date_str = timezone.now().date().isoformat()

        dates = list(rec_order.skipped_dates or [])
        if date_str not in dates:
            dates.append(date_str)
            rec_order.skipped_dates = dates
            rec_order.save(update_fields=['skipped_dates'])
        return Response({'status': 'skipped', 'date': date_str, 'skipped_dates': rec_order.skipped_dates})

    @action(detail=True, methods=['post'], url_path='unskip-date')
    def unskip_date(self, request, pk=None):
        """
        Remove a date from skipped dates:
        Body: { "date": "YYYY-MM-DD" }
        """
        rec_order = self.get_object()
        date_str = request.data.get('date')
        if not date_str:
            date_str = timezone.now().date().isoformat()

        dates = [d for d in (rec_order.skipped_dates or []) if d != date_str]
        rec_order.skipped_dates = dates
        rec_order.save(update_fields=['skipped_dates'])
        return Response({'status': 'unskipped', 'date': date_str, 'skipped_dates': rec_order.skipped_dates})

    @action(detail=True, methods=['post'], url_path='generate-order')
    def generate_order(self, request, pk=None):
        """
        Generates today's actual order from this template after Owner review.
        - Strictly prevents duplicates for the same (recurring_order, execution_date).
        - Resolves pricing via InvoicingService.resolve_item_unit_price.
        - Automatically creates associated Delivery container with assigned delivery partner.
        - Does NOT generate an invoice (invoice creation remains manual and owner initiated).
        """
        rec_order = self.get_object()
        date_param = request.data.get('date')
        if date_param:
            import datetime
            try:
                target_date = datetime.date.fromisoformat(date_param)
            except ValueError:
                raise ValidationError({'date': 'Invalid date format. Expected YYYY-MM-DD.'})
        else:
            target_date = timezone.now().date()

        # 1. Duplicate check
        existing_exec = RecurringOrderExecution.objects.filter(
            recurring_order=rec_order,
            execution_date=target_date
        ).select_related('order').first()

        if existing_exec:
            return Response({
                'already_generated': True,
                'message': f"Order #{existing_exec.order_id} has already been generated for {target_date}.",
                'order': OrderSerializer(existing_exec.order).data
            }, status=status.HTTP_200_OK)

        # 2. Check items
        items = rec_order.items.select_related('product').all()
        if not items.exists():
            raise ValidationError({'detail': 'Recurring order template has no items.'})

        # 3. Create actual order atomically
        from django.db import transaction
        from billing.invoicing_service import InvoicingService
        from deliveries.models import Delivery
        from notifications.services import NotificationService

        pricing_entity = rec_order.customer_profile or rec_order.company

        with transaction.atomic():
            total = Decimal('0.00')
            order = Order.objects.create(
                customer=rec_order.customer,
                customer_profile=rec_order.customer_profile,
                company=rec_order.company,
                status='pending',
                total_amount=Decimal('0.00'),
                delivery_address=rec_order.delivery_address,
                notes=rec_order.notes or f"Generated from Recurring Order #{rec_order.id}",
            )

            for it in items:
                # Use snapshot agreed unit price if specified on recurring template, otherwise resolve rate
                if it.unit_price and it.unit_price > 0:
                    order_item_price = it.unit_price
                else:
                    order_item_price = InvoicingService.resolve_item_unit_price(
                        pricing_entity, it.product, it.quantity
                    )
                OrderItem.objects.create(
                    order=order,
                    product=it.product,
                    quantity=it.quantity,
                    price=order_item_price
                )
                total += (order_item_price * it.quantity)

            order.total_amount = total
            order.save(update_fields=['total_amount'])

            # Create delivery assignment
            driver_user = rec_order.delivery_partner.user if (rec_order.delivery_partner and rec_order.delivery_partner.user) else None
            delivery = Delivery.objects.create(
                order=order,
                driver=driver_user,
                status='assigned'
            )
            if driver_user:
                NotificationService.on_delivery_assigned(delivery)

            # Record execution ledger for duplicate prevention
            exec_record = RecurringOrderExecution.objects.create(
                recurring_order=rec_order,
                order=order,
                execution_date=target_date
            )

            # Notify Owner of new order
            NotificationService.on_order_created(order)

        return Response({
            'success': True,
            'message': f"Order #{order.id} generated successfully for {target_date}.",
            'order': OrderSerializer(order).data,
            'execution_id': exec_record.id,
        }, status=status.HTTP_201_CREATED)


class GlobalRecurringNotificationSettingViewSet(viewsets.ViewSet):
    """
    Singleton API for Global Recurring Notification Settings (Phase 2A):
    - GET: Retrieve current global settings (Order generation time, Owner & Partner notification times, switches, timezone)
    - PATCH / PUT: Update global settings with strict owner validation & time hierarchy checking
    - Only authorized business owners or staff can view/modify
    """
    permission_classes = [permissions.IsAuthenticated, IsOwnerUser]

    def list(self, request):
        settings_obj = GlobalRecurringNotificationSetting.get_settings()
        serializer = GlobalRecurringNotificationSettingSerializer(settings_obj)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def partial_update(self, request, pk=None):
        settings_obj = GlobalRecurringNotificationSetting.get_settings()
        serializer = GlobalRecurringNotificationSettingSerializer(
            settings_obj, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_200_OK)

    def update(self, request, pk=None):
        return self.partial_update(request, pk)


# ============================================================================
# APPROVED FEATURE: DAILY DELIVERY SCHEDULE VIEWSET
# Customer-specific scheduled delivery workflow with fixed partner assignment
# ============================================================================

class DailyDeliveryScheduleViewSet(viewsets.ModelViewSet):
    """
    CRUD and Operations for Customer Daily Delivery Schedules.
    - Owner can create, edit, deactivate, or delete schedules.
    - Assigned Delivery Partners can view and manage future slots/pause/resume for their own assigned customers.
    - Date-specific skip: cancel_date action.
    - On-demand date run: generate_date action.
    """
    permission_classes = [permissions.IsAuthenticated]
    queryset = DailyDeliverySchedule.objects.select_related(
        'customer_profile', 'customer_user', 'delivery_partner', 'delivery_partner__user'
    ).prefetch_related('items', 'items__product', 'slots', 'slots__product', 'cancellation_exceptions').all()

    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update']:
            return DailyDeliveryScheduleWriteSerializer
        return DailyDeliveryScheduleSerializer

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()

        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        if not is_owner:
            # Delivery Partner can only access schedules where they are the fixed assigned partner
            qs = qs.filter(delivery_partner__user=user)

        customer_id = self.request.query_params.get('customer')
        if customer_id:
            qs = qs.filter(customer_profile_id=customer_id)
        is_active = self.request.query_params.get('is_active')
        if is_active is not None:
            qs = qs.filter(is_active=is_active.lower() in ['true', '1'])
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        if not is_owner:
            raise PermissionDenied("Only the business owner can create new recurring customer schedules.")
        serializer.save()

    def perform_update(self, serializer):
        user = self.request.user
        instance = serializer.instance
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        is_assigned_driver = instance.delivery_partner and instance.delivery_partner.user == user

        if not is_owner and not is_assigned_driver:
            raise PermissionDenied("You can only manage schedules assigned to you.")

        # If Delivery Partner is editing:
        # Prevent partner from changing fixed delivery partner or customer profile
        if not is_owner and is_assigned_driver:
            if 'delivery_partner_id' in self.request.data and self.request.data['delivery_partner_id'] != instance.delivery_partner_id:
                raise PermissionDenied("Delivery partners cannot reassign delivery partner.")
            if 'customer_id' in self.request.data and self.request.data['customer_id'] != instance.customer_profile_id:
                raise PermissionDenied("Delivery partners cannot change customer profile.")

        updated_schedule = serializer.save()

        # Notify Owner if change made by delivery partner
        if not is_owner and is_assigned_driver:
            try:
                from notifications.services import NotificationService
                NotificationService.on_schedule_modified_by_partner(
                    schedule=updated_schedule,
                    action_type="Schedule Updated",
                    details=f"Slots / schedule updated for {updated_schedule.customer_profile.name if updated_schedule.customer_profile else 'customer'}",
                    partner_user=user,
                )
            except Exception as e:
                logger.warning(f"Failed to notify owner of schedule edit by partner: {e}")

    def perform_destroy(self, instance):
        user = self.request.user
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        if not is_owner:
            raise PermissionDenied("Only owners can delete delivery schedules.")
        instance.delete()

    @action(detail=True, methods=['post'], url_path='pause-schedule')
    def pause_schedule(self, request, pk=None):
        """
        Pause or Resume recurring schedule slots for future deliveries.
        Can be performed by Owner or the assigned Delivery Partner.
        Applies strictly to future deliveries; historical & existing orders are untouched.
        Notifies Owner if performed by Delivery Partner.
        """
        schedule = self.get_object()
        user = request.user
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        is_assigned_driver = schedule.delivery_partner and schedule.delivery_partner.user == user

        if not is_owner and not is_assigned_driver:
            raise PermissionDenied("You can only manage schedules assigned to you.")

        pause_val = request.data.get('pause', None)
        if pause_val is None:
            # Toggle
            schedule.is_active = not schedule.is_active
        else:
            schedule.is_active = not bool(pause_val)

        schedule.save(update_fields=['is_active', 'updated_at'])

        status_label = "Active (Resumed)" if schedule.is_active else "Paused"
        if not is_owner and is_assigned_driver:
            try:
                from notifications.services import NotificationService
                NotificationService.on_schedule_modified_by_partner(
                    schedule=schedule,
                    action_type="Schedule Paused" if not schedule.is_active else "Schedule Resumed",
                    details=f"Schedule set to {status_label} for upcoming deliveries",
                    partner_user=user,
                )
            except Exception as e:
                logger.warning(f"Failed to notify owner: {e}")

        return Response({
            'success': True,
            'is_active': schedule.is_active,
            'message': f"Schedule for {schedule.customer_profile.name if schedule.customer_profile else 'Customer'} is now {status_label}.",
            'schedule': DailyDeliveryScheduleSerializer(schedule).data,
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='update-slots')
    def update_slots(self, request, pk=None):
        """
        Delivery Boy / Owner direct action to update recurring slots:
        - slots: [{'delivery_time': 'HH:MM:SS', 'product_id': int, 'quantity': int, 'unit_price': optional}]
        Applies only to future deliveries.
        Notifies Owner if performed by Delivery Partner.
        """
        schedule = self.get_object()
        user = request.user
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        is_assigned_driver = schedule.delivery_partner and schedule.delivery_partner.user == user

        if not is_owner and not is_assigned_driver:
            raise PermissionDenied("You can only manage schedules assigned to you.")

        slots_data = request.data.get('slots', [])
        if not slots_data:
            raise ValidationError({'slots': 'At least one slot must be provided.'})

        # Same checks and price rules as editing the schedule itself
        serializer = DailyDeliveryScheduleWriteSerializer(
            schedule, data={'slots': slots_data}, partial=True, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        serializer.save()

        if not is_owner and is_assigned_driver:
            try:
                from notifications.services import NotificationService
                NotificationService.on_schedule_modified_by_partner(
                    schedule=schedule,
                    action_type="Slots Updated",
                    details=f"Updated {len(slots_data)} delivery slot(s) for future deliveries",
                    partner_user=user,
                )
            except Exception as e:
                logger.warning(f"Failed to notify owner: {e}")

        fresh = self.get_queryset().get(id=schedule.id)
        return Response({
            'success': True,
            'message': "Recurring schedule slots updated for future deliveries.",
            'schedule': DailyDeliveryScheduleSerializer(fresh).data,
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='cancel-date')
    def cancel_date(self, request, pk=None):
        """
        Owner Action: 'Cancel Today's Delivery' or a specific date's delivery.
        CASE A: Order not generated yet -> records ScheduleCancellationException.
        CASE B: Order already generated -> marks specific Order as cancelled, notifies partner.
        Future dates remain completely active.
        """
        schedule = self.get_object()
        date_param = request.data.get('date')
        reason = request.data.get('reason', '')

        if not date_param:
            import zoneinfo
            tz = zoneinfo.ZoneInfo('Asia/Kolkata')
            target_date = timezone.now().astimezone(tz).date()
        else:
            import datetime
            try:
                target_date = datetime.date.fromisoformat(date_param)
            except ValueError:
                raise ValidationError({'date': 'Invalid date format. Expected YYYY-MM-DD.'})

        from orders.daily_schedule_service import DailyScheduleService
        try:
            result = DailyScheduleService.cancel_date_delivery(schedule, target_date, reason)
            return Response(result, status=status.HTTP_200_OK)
        except ValueError as ve:
            return Response({'error': str(ve)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='generate-now')
    def generate_now(self, request, pk=None):
        """
        Owner Action: On-demand manual order generation trigger for a schedule and date.
        Respects idempotency, fixed partner assignment, and cancellation exceptions.
        """
        schedule = self.get_object()
        date_param = request.data.get('date')

        if not date_param:
            import zoneinfo
            tz = zoneinfo.ZoneInfo('Asia/Kolkata')
            target_date = timezone.now().astimezone(tz).date()
        else:
            import datetime
            try:
                target_date = datetime.date.fromisoformat(date_param)
            except ValueError:
                raise ValidationError({'date': 'Invalid date format. Expected YYYY-MM-DD.'})

        from orders.daily_schedule_service import DailyScheduleService
        from orders.models import DailyScheduleOrderExecution

        # Check existing execution
        existing = DailyScheduleOrderExecution.objects.filter(
            schedule=schedule, delivery_date=target_date
        ).select_related('order').first()

        if existing:
            return Response({
                'already_generated': True,
                'message': f"Order #{existing.order_id} has already been generated for {target_date}.",
                'order': OrderSerializer(existing.order).data,
            }, status=status.HTTP_200_OK)

        if not schedule.is_eligible_for_date(target_date):
            return Response({
                'error': f"Schedule #{schedule.id} is not eligible for {target_date} (check active status, weekdays, start/end dates, or date cancellation exception)."
            }, status=status.HTTP_400_BAD_REQUEST)

        order = DailyScheduleService._create_scheduled_order(schedule, target_date)
        if not order:
            return Response({'error': 'Failed to create order (no items configured or race condition).'}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'success': True,
            'message': f"Order #{order.id} generated successfully for {target_date}.",
            'order': OrderSerializer(order).data,
        }, status=status.HTTP_201_CREATED)



