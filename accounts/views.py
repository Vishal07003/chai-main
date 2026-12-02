from rest_framework import generics, status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from django.contrib.auth.models import User
from django.db import transaction
from .permissions import IsOwnerUser, is_owner
from .serializers import AccountSerializer, UserSerializer, UserProfileUpdateSerializer
from .models import UserProfile
from .otp_service import OtpProviderService
from deliveries.models import DeliveryPartner
from deliveries.serializers import DeliveryPartnerSerializer


class RoleTokenObtainPairSerializer(TokenObtainPairSerializer):
    """
    Legacy/Fallback username+password endpoint for Owner access only.
    Delivery Partners must authenticate via Mobile OTP.
    """
    def validate(self, attrs):
        data = super().validate(attrs)
        user = self.user
        profile = getattr(user, 'profile', None)
        user_role = profile.role if profile else ('owner' if user.is_staff or user.is_superuser else 'customer')

        target_role = self.context['request'].data.get('target_role')
        if target_role:
            target_role = target_role.lower().strip()
            if target_role in ['owner', 'admin']:
                if user_role != 'owner' and not (user.is_staff or user.is_superuser):
                    raise AuthenticationFailed("This account is not authorized for Owner access.")
            elif target_role in ['delivery', 'delivery_partner']:
                raise AuthenticationFailed("Delivery Partners must authenticate via Mobile OTP.")

        data['user'] = UserSerializer(user).data
        return data


class RoleTokenObtainPairView(TokenObtainPairView):
    """
    POST /api/v1/auth/token/
    Owner login endpoint with strict role validation.
    """
    serializer_class = RoleTokenObtainPairSerializer
    throttle_scope = 'login'


# =====================================================================
# UNIFIED MOBILE OTP AUTHENTICATION WITH AUTOMATIC ROLE DETECTION
# =====================================================================

class UnifiedRequestOtpView(APIView):
    """
    POST /api/v1/auth/request-otp/
    Single common OTP request endpoint for the entire Basant Foods mobile application.
    Identifies the registered account, verifies active status, and dispatches OTP.
    
    Request: { "phone": "9876543210" } or { "mobile_number": "9876543210" }
    """
    permission_classes = [AllowAny]
    throttle_scope = 'otp_send'

    def post(self, request):
        phone_input = request.data.get('phone') or request.data.get('mobile_number')
        if not phone_input:
            return Response({'error': 'Mobile number is required.'}, status=status.HTTP_400_BAD_REQUEST)

        clean_mobile = OtpProviderService.clean_phone(phone_input)
        if not clean_mobile or len(clean_mobile) != 10:
            return Response({'error': 'Please enter a valid 10-digit mobile number.'}, status=status.HTTP_400_BAD_REQUEST)

        # Look up registered profile
        profile = UserProfile.objects.filter(phone=clean_mobile).select_related('user').first()
        if not profile or not profile.user:
            return Response({
                'error': 'This mobile number is not registered. Please contact the business administrator.'
            }, status=status.HTTP_404_NOT_FOUND)

        user = profile.user
        if not user.is_active:
            return Response({
                'error': 'This account has been deactivated. Please contact the administrator.'
            }, status=status.HTTP_403_FORBIDDEN)

        # If Delivery Partner, confirm partner profile is active
        if profile.role == 'delivery':
            partner = DeliveryPartner.objects.filter(user=user).first()
            if partner and hasattr(partner, 'is_active') and not partner.is_active:
                return Response({
                    'error': 'This delivery partner account has been deactivated by the owner.'
                }, status=status.HTTP_403_FORBIDDEN)

        # Dispatch OTP via provider
        result = OtpProviderService.send_otp(clean_mobile)
        if result.get('success'):
            return Response({
                'success': True,
                'message': result.get('message'),
                'session_id': result.get('session_id'),
                'cooldown_seconds': result.get('cooldown_seconds', 60),
            }, status=status.HTTP_200_OK)
        else:
            return Response({
                'success': False,
                'error': result.get('message'),
                'cooldown_seconds': result.get('cooldown_seconds', 0),
            }, status=status.HTTP_429_TOO_MANY_REQUESTS if 'wait' in result.get('message', '').lower() else status.HTTP_400_BAD_REQUEST)


class UnifiedVerifyOtpView(APIView):
    """
    POST /api/v1/auth/verify-otp/
    Single common OTP verification endpoint for the entire Basant Foods mobile application.
    Verifies 6-digit OTP, automatically detects actual database role (Owner vs Delivery Partner),
    and issues JWT tokens without trusting any frontend role parameter.

    Request: { "phone": "9876543210", "otp": "123456", "session_id": "optional" }
    """
    permission_classes = [AllowAny]
    throttle_scope = 'otp_verify'

    def post(self, request):
        phone_input = request.data.get('phone') or request.data.get('mobile_number')
        otp_code = request.data.get('otp')
        session_id = request.data.get('session_id', '')

        if not phone_input or not otp_code:
            return Response({'error': 'Mobile number and 6-digit OTP code are required.'}, status=status.HTTP_400_BAD_REQUEST)

        clean_mobile = OtpProviderService.clean_phone(phone_input)
        clean_otp = str(otp_code).strip()

        # Securely identify registered account
        profile = UserProfile.objects.filter(phone=clean_mobile).select_related('user').first()
        if not profile or not profile.user:
            return Response({
                'error': 'Unregistered account. Verification cannot proceed.'
            }, status=status.HTTP_404_NOT_FOUND)

        user = profile.user
        if not user.is_active:
            return Response({
                'error': 'This account has been deactivated. Access denied.'
            }, status=status.HTTP_403_FORBIDDEN)

        # Validate Delivery Partner specific active status
        partner_obj = None
        if profile.role == 'delivery':
            partner_obj = DeliveryPartner.objects.filter(user=user).first()
            if partner_obj and hasattr(partner_obj, 'is_active') and not partner_obj.is_active:
                return Response({
                    'error': 'This delivery partner account has been deactivated by the owner.'
                }, status=status.HTTP_403_FORBIDDEN)

        # Verify OTP
        with transaction.atomic():
            verify_result = OtpProviderService.verify_otp(clean_mobile, session_id, clean_otp)
            if not verify_result.get('success'):
                return Response({'error': verify_result.get('message')}, status=status.HTTP_400_BAD_REQUEST)

            # Automatic database role resolution
            if user.is_staff or user.is_superuser or profile.role == 'owner':
                resolved_role = 'owner'
            elif profile.role == 'delivery':
                resolved_role = 'delivery'
            else:
                resolved_role = 'customer'

            refresh = RefreshToken.for_user(user)
            user_data = UserSerializer(user).data
            partner_data = DeliveryPartnerSerializer(partner_obj).data if partner_obj else None

        return Response({
            'success': True,
            'message': f'Authenticated successfully as {resolved_role.title()}.',
            'role': resolved_role,
            'user': user_data,
            'partner': partner_data,
            'tokens': {
                'refresh': str(refresh),
                'access': str(refresh.access_token),
            }
        }, status=status.HTTP_200_OK)


# =====================================================================
# Dedicated Delivery Partner & Legacy Routes (Preserved for compatibility)
# =====================================================================

class DeliveryRequestOtpView(UnifiedRequestOtpView):
    pass

class DeliveryVerifyOtpView(UnifiedVerifyOtpView):
    pass

class SendOtpView(UnifiedRequestOtpView):
    def post(self, request):
        response = super().post(request)
        if response.status_code == status.HTTP_200_OK:
            response.data['user_exists'] = True  # kept for older app versions; unregistered numbers get 404
        return response

class ResendOtpView(SendOtpView):
    pass

class VerifyOtpView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = 'otp_verify'
    def post(self, request):
        phone_input = request.data.get('phone') or request.data.get('mobile_number')
        otp_code = request.data.get('otp')
        session_id = request.data.get('session_id', '')

        if not phone_input or not otp_code:
            return Response({'error': 'Phone number and OTP code are required.'}, status=status.HTTP_400_BAD_REQUEST)

        clean_mobile = OtpProviderService.clean_phone(phone_input)
        clean_otp = str(otp_code).strip()
        verify_result = OtpProviderService.verify_otp(clean_mobile, session_id, clean_otp)
        if not verify_result.get('success'):
            return Response({'error': verify_result.get('message')}, status=status.HTTP_400_BAD_REQUEST)

        target_role = request.data.get('target_role')
        if target_role:
            target_role = target_role.lower().strip()

        with transaction.atomic():
            profile = UserProfile.objects.filter(phone=clean_mobile).select_related('user').first()
            if profile:
                user = profile.user
                if not user.is_active or DeliveryPartner.objects.filter(user=user, is_active=False).exists():
                    return Response({'error': 'This account has been deactivated. Access denied.'}, status=status.HTTP_403_FORBIDDEN)
                if target_role in ['owner', 'admin'] and profile.role != 'owner' and not (user.is_staff or user.is_superuser):
                    return Response({'error': 'This account is not authorized for Owner access.'}, status=status.HTTP_403_FORBIDDEN)
                elif target_role in ['delivery', 'delivery_partner'] and profile.role != 'delivery':
                    return Response({'error': 'This account is not authorized for Delivery Partner access.'}, status=status.HTTP_403_FORBIDDEN)
            else:
                # Accounts are only created by the owner
                return Response({'error': 'This mobile number is not registered. Please contact the business administrator.'}, status=status.HTTP_403_FORBIDDEN)

        refresh = RefreshToken.for_user(user)
        return Response({
            'success': True,
            'user': UserSerializer(user).data,
            'tokens': {'refresh': str(refresh), 'access': str(refresh.access_token)}
        }, status=status.HTTP_200_OK)


# =====================================================================
# Accounts (owner) and Profile
# =====================================================================

class AccountListView(generics.ListAPIView):
    """GET /api/v1/accounts/users/ - every login (owner only)."""
    queryset = User.objects.select_related('profile', 'customer_record').order_by('-is_active', 'username')
    permission_classes = [IsAuthenticated, IsOwnerUser]
    serializer_class = AccountSerializer


class AccountStatusView(generics.UpdateAPIView):
    """PATCH /api/v1/accounts/users/<id>/ { "is_active": false } - turn a login on or off (owner only)."""
    queryset = AccountListView.queryset
    permission_classes = [IsAuthenticated, IsOwnerUser]
    serializer_class = AccountSerializer
    http_method_names = ['patch', 'options']

    def perform_update(self, serializer):
        if is_owner(serializer.instance):
            raise PermissionDenied("Owner logins can't be turned off here.")
        with transaction.atomic():
            user = serializer.save()
            DeliveryPartner.objects.filter(user=user).update(is_active=user.is_active)


class CurrentUserProfileView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if not user.is_active:
            raise AuthenticationFailed("This user account has been deactivated.")

        if hasattr(user, 'profile') and user.profile.role == 'delivery':
            partner = DeliveryPartner.objects.filter(user=user).first()
            if partner and hasattr(partner, 'is_active') and not partner.is_active:
                raise AuthenticationFailed("This delivery partner account has been deactivated by the owner.")

        serializer = UserSerializer(user)
        return Response(serializer.data)

    def patch(self, request):
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
        serializer = UserProfileUpdateSerializer(profile, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        request.user.refresh_from_db()
        return Response(UserSerializer(request.user).data)
