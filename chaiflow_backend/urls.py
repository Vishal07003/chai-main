from django.contrib import admin
from django.urls import path, re_path, include
from django.http import JsonResponse
from django.conf import settings
from django.views.static import serve
from rest_framework_simplejwt.views import TokenRefreshView
from accounts.views import (
    RoleTokenObtainPairView,
    UnifiedRequestOtpView,
    UnifiedVerifyOtpView,
    DeliveryRequestOtpView,
    DeliveryVerifyOtpView,
)

def panel(request, path='index.html'):
    """The owner panel (plain files in panel/). It has no data of its own: everything comes from the API."""
    response = serve(request, path or 'index.html', document_root=settings.BASE_DIR / 'panel')
    # Only the panel's own code can run, so even a bug that let HTML through could not run a script
    response['Content-Security-Policy'] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; connect-src 'self'; "
        "img-src 'self' http: https:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    response['Cache-Control'] = 'no-cache'  # check for a new version each time
    return response


def health_check(request):
    return JsonResponse({'status': 'ok', 'service': 'chaiflow_api'})

urlpatterns = [
    path('admin/', admin.site.urls),
    path('panel/', panel, name='panel'),
    path('panel/<path:path>', panel),
    path('api/v1/', health_check, name='api_health_check'),

    # Single canonical declaration of JWT Authentication with strict role validation
    path('api/v1/auth/token/', RoleTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/v1/auth/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),

    # UNIFIED SINGLE MOBILE OTP LOGIN (Automatic role detection)
    path('api/v1/auth/request-otp/', UnifiedRequestOtpView.as_view(), name='unified_request_otp'),
    path('api/v1/auth/verify-otp/', UnifiedVerifyOtpView.as_view(), name='unified_verify_otp'),

    # Dedicated Delivery Partner Endpoints (aliases for compatibility)
    path('api/v1/auth/delivery/request-otp/', DeliveryRequestOtpView.as_view(), name='delivery_request_otp'),
    path('api/v1/auth/delivery/verify-otp/', DeliveryVerifyOtpView.as_view(), name='delivery_verify_otp'),

    # Basant Foods Modules
    path('api/v1/accounts/', include('accounts.urls')),
    path('api/v1/customers/', include('billing.customer_urls')),
    path('api/v1/products/', include('products.urls')),
    path('api/v1/orders/', include('orders.urls')),
    path('api/v1/deliveries/', include('deliveries.urls')),
    path('api/v1/billing/', include('billing.urls')),
    path('api/v1/notifications/', include('notifications.urls')),
    path('api/v1/reports/', include('reports.urls')),

    # Product photos. Django's static() helper does nothing when DEBUG is off, so they would not load.
    # ponytail: fine for a few photos; let nginx serve /media/ if traffic grows.
    re_path(r'^media/(?P<path>.*)$', serve, {'document_root': settings.MEDIA_ROOT}),
    # Django admin's styles (made by collectstatic)
    re_path(r'^static/(?P<path>.*)$', serve, {'document_root': settings.STATIC_ROOT}),
]
