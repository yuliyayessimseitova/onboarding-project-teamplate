from django.conf import settings
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import UserProfile


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def ensure_profile(sender, instance, created, raw=False, **kwargs):
    # raw=True — загрузка из резервной копии (loaddata): профиль придёт из той же копии, дубль не создаём.
    if created and not raw:
        UserProfile.objects.get_or_create(user=instance)
