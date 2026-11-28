import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from notifications.account_mail import send_verification_code
from .models import EmailOTP

CODE_TTL = timedelta(minutes=10)
RESEND_COOLDOWN = timedelta(seconds=60)
MAX_ATTEMPTS = 5


def _hash(user, code):
    return hmac.new(settings.SECRET_KEY.encode(), f'{user.pk}:{code}'.encode(), hashlib.sha256).hexdigest()


def issue_code(user):
    # Returns False (and sends nothing) if a code went out under a minute ago.
    now = timezone.now()
    existing = EmailOTP.objects.filter(user=user).first()
    if existing and now - existing.last_sent_at < RESEND_COOLDOWN:
        return False
    code = f'{secrets.randbelow(1_000_000):06d}'
    EmailOTP.objects.update_or_create(user=user, defaults={
        'code_hash': _hash(user, code), 'expires_at': now + CODE_TTL,
        'attempts': 0, 'last_sent_at': now,
    })
    send_verification_code(user, code)
    return True


def check_code(user, code):
    # Returns 'ok', 'invalid', 'expired' or 'locked'.
    otp = EmailOTP.objects.filter(user=user).first()
    if not otp:
        return 'expired'
    if otp.attempts >= MAX_ATTEMPTS:
        return 'locked'
    if timezone.now() > otp.expires_at:
        return 'expired'
    otp.attempts += 1
    otp.save(update_fields=['attempts'])
    if hmac.compare_digest(otp.code_hash, _hash(user, code)):
        otp.delete()
        user.email_verified = True
        user.save(update_fields=['email_verified'])
        return 'ok'
    return 'invalid'
