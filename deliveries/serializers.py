import math
from rest_framework import serializers
from .models import (
    Delivery,
    DeliveryItem,
    DeliveryPartner,
    DeliverySchedule,
    DeliveryLocationLog,
    DeliveryStatusHistory,
)
from orders.serializers import OrderSerializer
from django.contrib.auth.models import User

class DriverSummarySerializer(serializers.ModelSerializer):
    phone = serializers.ReadOnlyField(source='profile.phone')

    class Meta:
        model = User
        fields = ['id', 'username', 'first_name', 'last_name', 'phone']

class DeliveryItemSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)

    class Meta:
        model = DeliveryItem
        fields = [
            'id', 'delivery', 'product', 'product_name',
            'ordered_quantity', 'delivered_quantity', 'discrepancy_notes',
            'has_discrepancy',
        ]
        read_only_fields = ['id', 'product_name', 'has_discrepancy']

class DeliveryLocationLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeliveryLocationLog
        fields = ['id', 'delivery', 'driver', 'latitude', 'longitude', 'accuracy', 'speed', 'recorded_at']
        read_only_fields = ['id', 'driver']

class FiniteFloatField(serializers.FloatField):
    """FloatField accepts 'nan' and 'inf', which min/max checks don't reliably reject."""
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not math.isfinite(value):
            self.fail('invalid')
        return value

class LocationPingSerializer(serializers.Serializer):
    latitude = FiniteFloatField(min_value=-90, max_value=90)
    longitude = FiniteFloatField(min_value=-180, max_value=180)
    accuracy = FiniteFloatField(required=False, allow_null=True)
    speed = FiniteFloatField(required=False, allow_null=True)
    # Plain text: a bad time falls back to now, so one bad value doesn't lose a batch of offline pings
    recorded_at = serializers.CharField(required=False, allow_null=True, allow_blank=True)

class DeliveredQuantitySerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    delivered_quantity = serializers.IntegerField(min_value=0, default=0)
    discrepancy_notes = serializers.CharField(required=False, allow_blank=True, default='')

class DeliveryStatusHistorySerializer(serializers.ModelSerializer):
    changed_by_name = serializers.CharField(source='changed_by.username', read_only=True)

    class Meta:
        model = DeliveryStatusHistory
        fields = ['id', 'delivery', 'from_status', 'to_status', 'changed_by', 'changed_by_name', 'notes', 'created_at']
        read_only_fields = ['id', 'changed_by', 'changed_by_name', 'created_at']

class DeliverySerializer(serializers.ModelSerializer):
    order_details = OrderSerializer(source='order', read_only=True)
    driver_details = DriverSummarySerializer(source='driver', read_only=True)
    delivered_items = DeliveryItemSerializer(many=True, read_only=True)
    status_history = DeliveryStatusHistorySerializer(many=True, read_only=True)

    class Meta:
        model = Delivery
        fields = [
            'id', 'order', 'order_details', 'driver', 'driver_details',
            'status', 'pickup_time', 'delivered_time', 'current_lat',
            'current_lng', 'failure_reason', 'updated_at',
            'delivered_items', 'status_history',
        ]
        read_only_fields = ['id', 'order', 'updated_at', 'delivered_items', 'status_history']

    def validate_driver(self, value):
        if value is not None and hasattr(value, 'profile') and value.profile.role != 'delivery':
            raise serializers.ValidationError("Assigned user must have the 'delivery' role.")
        return value

class DeliveryPartnerSerializer(serializers.ModelSerializer):
    active_deliveries_count = serializers.SerializerMethodField()

    class Meta:
        model = DeliveryPartner
        fields = [
            'id', 'user', 'name', 'phone', 'emergency_phone',
            'license_number', 'vehicle_type', 'vehicle_model',
            'number_plate', 'location', 'status', 'is_active', 'avatar_url',
            'active_deliveries_count', 'created_at',
        ]
        # `user` is the login account: the server links it, requests must never change it
        read_only_fields = ['id', 'user', 'active_deliveries_count', 'created_at']

    def get_active_deliveries_count(self, obj):
        if obj.user:
            return Delivery.objects.filter(driver=obj.user).exclude(status__in=['delivered', 'failed']).count()
        return 0

class DeliveryScheduleSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeliverySchedule
        fields = [
            'id', 'time_slot', 'title', 'customer_name', 'address',
            'partner', 'partner_name', 'status', 'items_count',
            'scheduled_date', 'created_at',
        ]
        read_only_fields = ['id', 'scheduled_date', 'created_at']
