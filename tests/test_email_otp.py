import pytest
from datetime import timedelta
from django.utils import timezone
from rest_framework.test import APIClient

from users.models import EmailOTP, User

pytestmark = pytest.mark.django_db
EMAIL = 'new.person@example.com'


@pytest.fixture
def sent(monkeypatch):
  box = []
  monkeypatch.setattr('users.otp.send_verification_code', lambda user, code: box.append(code) or True)
  return box


def signup(client=None):
  return (client or APIClient()).post('/api/auth/register/', {
    'full_name': 'New Person', 'email': EMAIL, 'phone_number': '', 'password': 'Str0ng-pass-93!',
  }, format='json')


def verify(code, client=None):
  return (client or APIClient()).post('/api/auth/verify-email/', {'email': EMAIL, 'code': code}, format='json')


def test_signup_is_unchanged_while_the_switch_is_off(sent, settings):
  settings.EMAIL_VERIFICATION_REQUIRED = False
  r = signup()
  assert r.status_code == 201 and r.data['verification_required'] is False
  assert User.objects.get(email=EMAIL).email_verified is True
  assert sent == []


def test_signup_sends_a_code_and_the_right_code_verifies(sent, settings):
  settings.EMAIL_VERIFICATION_REQUIRED = True
  assert signup().data['verification_required'] is True
  assert User.objects.get(email=EMAIL).email_verified is False
  assert len(sent) == 1 and len(sent[0]) == 6
  r = verify(sent[0])
  assert r.status_code == 200 and r.data['access'] and r.data['refresh']
  assert User.objects.get(email=EMAIL).email_verified is True
  assert verify(sent[0]).status_code == 400  # a used code does not work twice


def test_a_wrong_code_is_refused(sent, settings):
  settings.EMAIL_VERIFICATION_REQUIRED = True
  signup()
  assert verify('000000' if sent[0] != '000000' else '111111').status_code == 400
  assert User.objects.get(email=EMAIL).email_verified is False


def test_five_wrong_attempts_lock_the_code(sent, settings):
  settings.EMAIL_VERIFICATION_REQUIRED = True
  signup()
  wrong = '000000' if sent[0] != '000000' else '111111'
  for _ in range(5):
    verify(wrong)
  assert verify(sent[0]).status_code == 400  # even the right code is now refused


def test_an_expired_code_is_refused(sent, settings):
  settings.EMAIL_VERIFICATION_REQUIRED = True
  signup()
  EmailOTP.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
  assert verify(sent[0]).status_code == 400


def test_resend_is_rate_limited_and_does_not_reveal_accounts(sent, settings):
  settings.EMAIL_VERIFICATION_REQUIRED = True
  signup()
  c = APIClient()
  assert c.post('/api/auth/resend-code/', {'email': EMAIL}, format='json').status_code == 200
  assert len(sent) == 1  # inside the 60-second cooldown
  EmailOTP.objects.update(last_sent_at=timezone.now() - timedelta(minutes=2))
  c.post('/api/auth/resend-code/', {'email': EMAIL}, format='json')
  assert len(sent) == 2
  r = c.post('/api/auth/resend-code/', {'email': 'nobody@example.com'}, format='json')
  assert r.status_code == 200


def test_unverified_user_cannot_sign_in_until_verified(sent, settings):
  settings.EMAIL_VERIFICATION_REQUIRED = True
  signup()
  c = APIClient()
  good = {'email': EMAIL, 'password': 'Str0ng-pass-93!'}
  r = c.post('/api/auth/login/', good, format='json')
  assert r.status_code == 403 and r.data['code'] == 'email_not_verified'
  assert c.post('/api/auth/login/', {'email': EMAIL, 'password': 'wrong'}, format='json').status_code == 401
  verify(sent[0])
  assert c.post('/api/auth/login/', good, format='json').status_code == 200
