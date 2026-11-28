from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from .models import User
from .otp import check_code, issue_code

MESSAGES = {
    'invalid': 'That code is not correct.',
    'expired': 'That code has expired. Request a new one.',
    'locked': 'Too many wrong attempts. Request a new code.',
}


class VerifyThrottle(AnonRateThrottle):
    rate = '30/hour'


class ResendThrottle(AnonRateThrottle):
    rate = '10/hour'


class VerifyEmailView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [VerifyThrottle]

    def post(self, request):
        email = str(request.data.get('email', '')).strip()
        code = str(request.data.get('code', '')).strip()
        user = User.objects.filter(email__iexact=email).first()
        result = check_code(user, code) if user and not user.email_verified else 'invalid'
        if result != 'ok':
            return Response({'detail': MESSAGES[result]}, status=400)
        refresh = RefreshToken.for_user(user)
        return Response({'access': str(refresh.access_token), 'refresh': str(refresh)})


class ResendCodeView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [ResendThrottle]

    def post(self, request):
        email = str(request.data.get('email', '')).strip()
        user = User.objects.filter(email__iexact=email, email_verified=False).first()
        if user:
            issue_code(user)
        # Same answer either way, so this cannot be used to find out who has an account.
        return Response({'detail': 'If that account needs verifying, a new code has been sent.'})
