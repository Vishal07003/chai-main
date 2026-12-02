from rest_framework import serializers
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from .models import UserProfile
from .otp_service import OtpProviderService
from .permissions import is_owner


def clean_new_phone(value):
    """Returns the 10-digit form used for login, or fails if it is invalid or already registered."""
    phone = OtpProviderService.clean_phone(value)
    if len(phone) != 10:
        raise serializers.ValidationError("Please enter a valid 10-digit mobile number.")
    if UserProfile.objects.filter(phone=phone).exists():
        raise serializers.ValidationError("A user with this phone number already exists.")
    return phone


class UserProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserProfile
        fields = ['phone', 'role', 'address', 'created_at']
        read_only_fields = ['role', 'created_at']

class UserSerializer(serializers.ModelSerializer):
    profile = UserProfileSerializer(read_only=True)

    class Meta:
        model = User
        fields = ['id', 'username', 'email', 'first_name', 'last_name', 'profile']
        read_only_fields = ['id', 'username']

class UserProfileUpdateSerializer(serializers.ModelSerializer):
    first_name = serializers.CharField(source='user.first_name', required=False)
    last_name = serializers.CharField(source='user.last_name', required=False)
    email = serializers.EmailField(source='user.email', required=False)

    class Meta:
        model = UserProfile
        fields = ['phone', 'address', 'first_name', 'last_name', 'email']

    def validate_phone(self, value):
        # The phone is the login identity, so only the owner may change it here (it is not checked by OTP)
        if value == self.instance.phone:
            return value
        if OtpProviderService.clean_phone(value) == OtpProviderService.clean_phone(self.instance.phone):
            return self.instance.phone
        if not is_owner(self.instance.user):
            raise serializers.ValidationError("Please contact the owner to change your mobile number.")
        return clean_new_phone(value)

    def update(self, instance, validated_data):
        user_data = validated_data.pop('user', {})
        user = instance.user
        for attr, value in user_data.items():
            setattr(user, attr, value)
        user.save()

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance

class AccountSerializer(serializers.ModelSerializer):
    """Every login, for the owner's account list. Only is_active can be changed."""
    name = serializers.CharField(source='get_full_name', read_only=True)
    phone = serializers.CharField(source='profile.phone', read_only=True, default=None)
    role = serializers.SerializerMethodField()
    customer_name = serializers.CharField(source='customer_record.name', read_only=True, default=None)

    class Meta:
        model = User
        fields = ['id', 'username', 'name', 'phone', 'role', 'customer_name', 'is_active', 'date_joined']
        read_only_fields = ['id', 'username', 'date_joined']

    def get_role(self, obj):
        return 'owner' if is_owner(obj) else getattr(getattr(obj, 'profile', None), 'role', 'customer')


class CustomerLoginSerializer(serializers.Serializer):
    """Checks the user ID and password the owner gives a customer. instance = the existing login, if any."""
    username = serializers.CharField(
        max_length=150, required=False, validators=[User.username_validator])
    password = serializers.CharField(required=False, allow_blank=True, trim_whitespace=False, max_length=128)

    def validate_username(self, value):
        others = User.objects.filter(username__iexact=value)
        if self.instance:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            raise serializers.ValidationError("This user ID is already taken.")
        return value

    def validate(self, attrs):
        if not self.instance and not attrs.get('username'):
            raise serializers.ValidationError({'username': "Enter a user ID."})
        if attrs.get('password'):
            username = attrs.get('username') or self.instance.username
            try:
                validate_password(attrs['password'], User(username=username))
            except DjangoValidationError as e:
                raise serializers.ValidationError({'password': e.messages})
        return attrs
