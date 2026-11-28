import hashlib
import logging

from django.conf import settings
from rest_framework.response import Response

from rest_framework.exceptions import AuthenticationFailed
from rest_framework.throttling import AnonRateThrottle, SimpleRateThrottle
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.views import TokenObtainPairView

from users.models import User
from users.otp import issue_code

log = logging.getLogger('serims.security')


class LoginIPThrottle(AnonRateThrottle):
  """One address spraying many accounts."""
  scope = 'login_ip'
  rate = '30/min'


class LoginEmailThrottle(SimpleRateThrottle):
  """Many addresses hammering one account."""
  scope = 'login_email'
  rate = '5/min'

  def get_cache_key(self, request, view):
    email = str(request.data.get('email', '')).strip().lower()
    if not email:
      return None
    digest = hashlib.sha256(email.encode()).hexdigest()
    return self.cache_format % {'scope': self.scope, 'ident': digest}


class ThrottledLoginView(TokenObtainPairView):
  throttle_classes = [LoginIPThrottle, LoginEmailThrottle]

  def post(self, request, *args, **kwargs):
    try:
      response = super().post(request, *args, **kwargs)
    except (AuthenticationFailed, InvalidToken, TokenError):
      email = str(request.data.get('email', '')).strip().lower()[:100]
      log.warning('login_failed ip=%s email=%s', request.META.get('REMOTE_ADDR'), email)
      raise
    return self._gate(request, response)

  def _gate(self, request, response):
    # Only reached when the password was correct, so this reveals nothing to a guesser.
    if settings.EMAIL_VERIFICATION_REQUIRED and response.status_code == 200:
      email = str(request.data.get('email', '')).strip()
      user = User.objects.filter(email__iexact=email).first()
      if user and not user.email_verified:
        issue_code(user)  # no-op inside the 60-second cooldown
        return Response(
          {'detail': 'Verify your email to continue.', 'code': 'email_not_verified'}, status=403
        )
    return response
