from django.urls import path
from .views import AccountListView, AccountStatusView, CurrentUserProfileView, SendOtpView, ResendOtpView, VerifyOtpView

urlpatterns = [
    # There is no public sign-up: the owner creates customer logins (customers/<id>/login/)
    path('users/', AccountListView.as_view(), name='account-list'),
    path('users/<int:pk>/', AccountStatusView.as_view(), name='account-status'),
    path('profile/', CurrentUserProfileView.as_view(), name='current-user-profile'),

    # OTP Provider Endpoints
    path('otp/send/', SendOtpView.as_view(), name='otp-send'),
    path('otp/resend/', ResendOtpView.as_view(), name='otp-resend'),
    path('otp/verify/', VerifyOtpView.as_view(), name='otp-verify'),
]
