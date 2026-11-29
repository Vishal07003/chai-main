from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from django.utils import timezone
from django.db.models import Q
from .models import (
    Delivery,
    DeliveryItem,
    DeliveryPartner,
    DeliverySchedule,
    DeliveryLocationLog,
    DeliveryStatusHistory,
)
from .serializers import (
    DeliverySerializer,
    DeliveryItemSerializer,
    DeliveryPartnerSerializer,
    DeliveryScheduleSerializer,
    DeliveryLocationLogSerializer,
    DeliveryStatusHistorySerializer,
)

class OptionalPagination(PageNumberPagination):
    """
    PageNumberPagination that only paginates if 'page' query param is provided.
    If 'page' is omitted, returns the standard unpaginated list for full backwards compatibility.
    Supports 'page_size' parameter (10, 20, 30, max 100, default 20).
    """
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100

    def paginate_queryset(self, queryset, request, view=None):
        if 'page' not in request.query_params:
            return None
        return super().paginate_queryset(queryset, request, view)

class DeliveryViewSet(viewsets.ModelViewSet):
    """
    Delivery management:
    - Owners/Staff: view all deliveries, assign/reassign drivers, view history.
    - Drivers: view ONLY deliveries assigned to them; update delivery status and recorded quantities.
    - Simplified Lifecycle: pending/assigned -> picked_up -> delivered.
    """
    queryset = Delivery.objects.all()
    serializer_class = DeliverySerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = OptionalPagination

    ALLOWED_STATUS_TRANSITIONS = {
        'assigned': ['accepted', 'picked_up', 'failed'],
        'pending': ['accepted', 'picked_up', 'failed'],
        'accepted': ['picked_up', 'failed'],
        'picked_up': ['delivered', 'failed'],
        'on_the_way': ['delivered', 'failed'],
        'delivered': [],
        'failed': [],
    }

    def get_queryset(self):
        user = self.request.user
        queryset = Delivery.objects.select_related('order', 'order__customer', 'order__company', 'driver', 'driver__profile').prefetch_related('delivered_items', 'status_history').order_by('-updated_at')

        if not user or not user.is_authenticated:
            return Delivery.objects.none()

        if user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner'):
            driver_id = self.request.query_params.get('driver')
            order_id = self.request.query_params.get('order')
            status_param = self.request.query_params.get('status')
            if driver_id:
                # Support querying by User ID (driver_id) or DeliveryPartner ID
                queryset = queryset.filter(
                    Q(driver_id=driver_id) |
                    Q(driver__partner_profile__id=driver_id)
                )
            if order_id:
                queryset = queryset.filter(order_id=order_id)
            if status_param:
                if status_param == 'history':
                    queryset = queryset.filter(status__in=['delivered', 'failed'])
                else:
                    queryset = queryset.filter(status=status_param)
            return queryset

        if hasattr(user, 'profile') and user.profile.role == 'delivery':
            status_param = self.request.query_params.get('status')
            partner_qs = queryset.filter(
                Q(driver=user) |
                Q(driver__partner_profile__user=user)
            ).distinct()
            if status_param == 'history':
                return partner_qs.filter(status__in=['delivered', 'failed'])
            elif status_param:
                return partner_qs.filter(status=status_param)
            return partner_qs

        return queryset.filter(order__customer=user)

    def perform_update(self, serializer):
        user = self.request.user
        instance = serializer.instance
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        is_assigned_driver = instance.driver == user

        if not is_owner and not is_assigned_driver:
            raise PermissionDenied("You do not have permission to modify this delivery.")

        if not is_owner and is_assigned_driver:
            if 'driver' in self.request.data:
                raise PermissionDenied("Drivers cannot reassign deliveries.")

        new_status = self.request.data.get('status')
        current_status = instance.status

        # Validate status transitions
        if new_status and new_status != current_status and not is_owner:
            allowed = self.ALLOWED_STATUS_TRANSITIONS.get(current_status, [])
            if new_status not in allowed:
                raise ValidationError({
                    'status': f"Invalid status transition from '{current_status}' to '{new_status}'. Allowed: {allowed}"
                })

        extra_fields = {}
        if new_status == 'picked_up' and not instance.pickup_time:
            extra_fields['pickup_time'] = timezone.now()
        elif new_status == 'delivered' and not instance.delivered_time:
            extra_fields['delivered_time'] = timezone.now()

        previous_driver = instance.driver
        updated_delivery = serializer.save(**extra_fields)

        # Synchronize order status if delivery reaches final state
        if new_status and updated_delivery.order:
            if new_status == 'delivered' and updated_delivery.order.status != 'delivered':
                updated_delivery.order.status = 'delivered'
                updated_delivery.order.save(update_fields=['status', 'updated_at'])
            elif new_status == 'failed' and updated_delivery.order.status != 'cancelled':
                updated_delivery.order.status = 'cancelled'
                updated_delivery.order.save(update_fields=['status', 'updated_at'])

        # Audit log state transition
        if new_status and new_status != current_status:
            DeliveryStatusHistory.objects.create(
                delivery=updated_delivery,
                from_status=current_status,
                to_status=new_status,
                changed_by=user,
                notes=self.request.data.get('notes', '')
            )
            from notifications.services import NotificationService
            if new_status == 'delivered':
                # Automatic Customer Delivery Ledger Recording (Requirement 4 & 5)
                try:
                    from billing.delivery_ledger_service import DeliveryLedgerService
                    DeliveryLedgerService.record_completed_delivery(updated_delivery)
                except Exception as e:
                    import logging
                    logging.getLogger(__name__).error(f"Failed to record customer delivery ledger for delivery #{updated_delivery.id}: {e}")

                NotificationService.on_delivery_completed(updated_delivery)

        # Trigger FCM notification when driver is assigned or changed
        if updated_delivery.driver and updated_delivery.driver != previous_driver:
            from notifications.services import NotificationService
            if previous_driver:
                NotificationService.on_delivery_reassigned(previous_driver, updated_delivery)
            NotificationService.on_delivery_assigned(updated_delivery)

    def perform_destroy(self, instance):
        user = self.request.user
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        if is_owner:
            instance.delete()
            return
        raise PermissionDenied("Only owners can delete delivery records.")

    @action(detail=True, methods=['post'], url_path='location-ping')
    def location_ping(self, request, pk=None):
        """
        Record real-time or buffered GPS coordinates from the assigned delivery partner.
        Accepts single ping or array of buffered offline pings:
        Body: { "latitude": 12.9716, "longitude": 77.5946, "accuracy": 5.0, "speed": 15.2, "recorded_at": "ISO" }
        or: { "pings": [ {...}, {...} ] }
        """
        delivery = self.get_object()
        user = request.user
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')

        if not is_owner and delivery.driver != user:
            raise PermissionDenied("Only the assigned driver can send location pings for this delivery.")

        # Ignore location pings if delivery is already delivered or failed (privacy rule)
        if delivery.status in ('delivered', 'failed'):
            return Response({
                'message': f"Delivery is '{delivery.status}'. Location updates are terminated.",
                'active_tracking': False,
            })

        pings_data = request.data.get('pings')
        if not pings_data:
            pings_data = [request.data]

        saved_logs = []
        latest_lat = None
        latest_lng = None

        for p in pings_data:
            lat = p.get('latitude')
            lng = p.get('longitude')
            if lat is None or lng is None:
                continue

            rec_time_str = p.get('recorded_at')
            rec_time = timezone.now()
            if rec_time_str:
                try:
                    from dateutil.parser import parse
                    rec_time = parse(rec_time_str)
                    if timezone.is_naive(rec_time):
                        rec_time = timezone.make_aware(rec_time)
                except Exception:
                    rec_time = timezone.now()

            log = DeliveryLocationLog.objects.create(
                delivery=delivery,
                driver=user,
                latitude=float(lat),
                longitude=float(lng),
                accuracy=p.get('accuracy'),
                speed=p.get('speed'),
                recorded_at=rec_time,
            )
            saved_logs.append(log)
            latest_lat = float(lat)
            latest_lng = float(lng)

        if latest_lat is not None and latest_lng is not None:
            delivery.current_lat = latest_lat
            delivery.current_lng = latest_lng
            delivery.save(update_fields=['current_lat', 'current_lng', 'updated_at'])

        return Response({
            'success': True,
            'pings_recorded': len(saved_logs),
            'current_lat': latest_lat,
            'current_lng': latest_lng,
            'active_tracking': True,
        }, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='record-delivered-quantities')
    def record_delivered_quantities(self, request, pk=None):
        """
        Record actual delivered quantities before marking delivered.
        Body: { "items": [ { "product_id": 1, "delivered_quantity": 28, "discrepancy_notes": "2 spilled" } ] }
        """
        delivery = self.get_object()
        user = request.user
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')

        if not is_owner and delivery.driver != user:
            raise PermissionDenied("Only the assigned driver or owner can record delivered quantities.")

        items_payload = request.data.get('items', [])
        saved_items = []

        for item_data in items_payload:
            pid = item_data.get('product_id')
            delivered_qty = int(item_data.get('delivered_quantity', 0))
            notes = item_data.get('discrepancy_notes', '')

            # Match with order item ordered quantity
            order_item = delivery.order.items.filter(product_id=pid).first()
            ordered_qty = order_item.quantity if order_item else delivered_qty

            d_item, _ = DeliveryItem.objects.update_or_create(
                delivery=delivery,
                product_id=pid,
                defaults={
                    'ordered_quantity': ordered_qty,
                    'delivered_quantity': delivered_qty,
                    'discrepancy_notes': notes,
                }
            )
            saved_items.append(d_item)

        return Response(DeliveryItemSerializer(saved_items, many=True).data)

    @action(detail=True, methods=['get'], url_path='tracking-history')
    def tracking_history(self, request, pk=None):
        """
        Owner/Driver tracking details:
        Returns location breadcrumbs and status transition timeline.
        """
        delivery = self.get_object()
        logs = delivery.location_logs.all().order_by('-recorded_at')[:100]
        history = delivery.status_history.all().order_by('created_at')

        return Response({
            'delivery_id': delivery.id,
            'status': delivery.status,
            'driver': {
                'id': delivery.driver.id,
                'name': f"{delivery.driver.first_name} {delivery.driver.last_name}".strip() or delivery.driver.username,
                'phone': getattr(getattr(delivery.driver, 'profile', None), 'phone', ''),
            } if delivery.driver else None,
            'current_lat': delivery.current_lat,
            'current_lng': delivery.current_lng,
            'updated_at': delivery.updated_at,
            'pickup_time': delivery.pickup_time,
            'delivered_time': delivery.delivered_time,
            'location_logs': DeliveryLocationLogSerializer(logs, many=True).data,
            'status_history': DeliveryStatusHistorySerializer(history, many=True).data,
        })


class DeliveryPartnerViewSet(viewsets.ModelViewSet):
    """
    Fleet Partner CRUD for Owners and driver profile monitoring.
    Owner can create partners, update vehicle details, and activate/deactivate accounts.
    Automatically provisions/links User and UserProfile with role='delivery'.
    """
    queryset = DeliveryPartner.objects.all()
    serializer_class = DeliveryPartnerSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = super().get_queryset()

        if user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner'):
            status_param = self.request.query_params.get('status')
            if status_param:
                queryset = queryset.filter(status=status_param.upper())
            return queryset

        # Driver viewing own partner profile
        if hasattr(user, 'profile') and user.profile.role == 'delivery':
            return queryset.filter(user=user)

        return queryset.none()

    def perform_create(self, serializer):
        user = self.request.user
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        if not is_owner:
            raise PermissionDenied("Only business owners can create and register Delivery Partners.")

        phone = serializer.validated_data.get('phone', '').strip()
        from accounts.otp_service import OtpProviderService
        clean_mobile = OtpProviderService.clean_phone(phone)
        if not clean_mobile or len(clean_mobile) != 10:
            raise ValidationError({'phone': 'Please enter a valid 10-digit mobile number.'})

        name = serializer.validated_data.get('name', '').strip()
        if not name:
            raise ValidationError({'name': 'Partner full name is required.'})

        # Check duplicate mobile number
        from accounts.models import UserProfile
        from django.contrib.auth.models import User

        if UserProfile.objects.filter(phone=clean_mobile).exclude(role='delivery').exists():
            raise ValidationError({'phone': 'This mobile number is already registered under another account.'})

        if DeliveryPartner.objects.filter(phone=clean_mobile).exists():
            raise ValidationError({'phone': 'A delivery partner with this mobile number is already registered.'})

        # Find or create User and UserProfile
        driver_user = None
        existing_profile = UserProfile.objects.filter(phone=clean_mobile).first()
        if existing_profile:
            driver_user = existing_profile.user
            existing_profile.role = 'delivery'
            existing_profile.save(update_fields=['role'])
            if name:
                parts = name.split(' ')
                driver_user.first_name = parts[0]
                driver_user.last_name = ' '.join(parts[1:]) if len(parts) > 1 else ''
                driver_user.save(update_fields=['first_name', 'last_name'])
        else:
            base_username = f"driver_{clean_mobile}"
            username = base_username
            counter = 1
            while User.objects.filter(username=username).exists():
                username = f"{base_username}_{counter}"
                counter += 1

            driver_user = User.objects.create_user(
                username=username,
                first_name=name.split(' ')[0] if name else '',
                last_name=' '.join(name.split(' ')[1:]) if ' ' in name else '',
            )
            UserProfile.objects.create(
                user=driver_user,
                phone=clean_mobile,
                role='delivery',
            )

        serializer.save(user=driver_user, phone=clean_mobile, is_active=True)

    def perform_update(self, serializer):
        user = self.request.user
        is_owner = user.is_staff or user.is_superuser or (hasattr(user, 'profile') and user.profile.role == 'owner')
        partner = serializer.instance

        if not is_owner and partner.user != user:
            raise PermissionDenied("You do not have permission to modify this delivery partner profile.")

        # If owner updates is_active, sync user.is_active as well
        instance = serializer.save()
        if is_owner and 'is_active' in serializer.validated_data and instance.user:
            instance.user.is_active = serializer.validated_data['is_active']
            instance.user.save(update_fields=['is_active'])


class DeliveryScheduleViewSet(viewsets.ModelViewSet):
    """
    Route and delivery schedule management
    """
    queryset = DeliverySchedule.objects.all()
    serializer_class = DeliveryScheduleSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        status_param = self.request.query_params.get('status')
        date_param = self.request.query_params.get('date')
        if status_param:
            queryset = queryset.filter(status=status_param.upper())
        if date_param:
            queryset = queryset.filter(scheduled_date=date_param)
        return queryset
