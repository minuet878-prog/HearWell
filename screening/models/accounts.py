from datetime import date

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models, transaction
from django.utils import timezone

from screening.models.hearing_aids import AidAndSubsidy
from screening.models.reminders import (
    BenefitReminder,
    BenefitReminderSent,
    RetestReminder,
    RetestReminderSent,
)
from screening.models.submissions import Answer

# Privacy notice (spec phase7_consent_privacy.md). A major revision (what is collected, why,
# or who receives it) raises CONSENT_VERSION, so everyone agrees again; a minor fix only
# moves PRIVACY_UPDATED_ON.
# 2: the 助聽器與補助資料 (#286, spec #284 Q9). 3: the operator's name became 聽伴 (ADR 0039).
# 4: the site moved to a Vultr VPS in Tokyo, so the data's country and who stores it changed,
# and the backups keep deleted data up to 10 days (#452, ADR 0042).
# 5: the 照顧旅程's to-do ticks are kept, so what is collected changed (spec #478, the owner on
# 2026-11-13, phase-2-grill-decisions.md).
# 6: the 重設密碼信 uses the email, Resend in the United States receives it, and the
# forgot-password page keeps hashed IPs and emails for an hour (#526, spec #355).
# 7: signing in with Google keeps Google's code (`sub`) and email as a 登入方式 (spec #505).
# 8: signing in with LINE keeps LINE's code as a 登入方式; version 7 was already live, so it is
# one more (spec #506).
# 9: the 整體統計 is a new use of the health data, with no ticking of its own (spec #733,
# ADR 0069).
CONSENT_VERSION = 9
# The 提問紀錄 (#400) is new data but linked to no one, so only the date moved (ADR 0034); the
# cookie sentence's minor fix for public forms (#431) moved it again (ADR 0014); versions 4, 5,
# 6 and 7 moved it with the version (#452, spec #478, #526, spec #505). Version 8 (#506) has not
# moved it yet: it is set to the day version 8 goes live. A guest's answers stay in the browser
# (spec #492): nothing new is kept, so that sentence needed no version of its own. 意見回饋 (spec
# #633, #641) is new data linked to no one, so only the date moved (ADR 0064), to the day it
# went live (#643). The email 重測提醒 (spec #656, #664) is a new use of the email that each one
# ticks on, so again only the date moved (ADR 0065); set it to the day it goes live. Version 9
# (spec #733) moves it with the version: set it to the day version 9 goes live. Spec #741's
# wording (the guide pages and the hospital search read, the to-do ticks gone) moved only the
# date, to the day it goes live. Spec #794 (#796) names deleting single records and moves only
# the date, to the day it goes live. Spec #829 (#835) points to the 管理紀錄 page and moves only
# the date, to the day it goes live. 是否算過補助 (ADR 0093) moves only the date, to the day it
# goes live.
PRIVACY_UPDATED_ON = date(2026, 12, 23)


class User(AbstractUser):
    # Western calendar year; only the year is collected (data minimisation).
    birth_year = models.PositiveSmallIntegerField(null=True, blank=True)
    # The email as it was when its 確認信 was answered (security check 2026-11-19); the email
    # changed since (by the owner, in the admin) is unconfirmed again. Google's own and the emails
    # already kept when this came in count as confirmed.
    confirmed_email = models.EmailField("確認過的電子郵件", blank=True, default="")

    @property
    def email_confirmed(self):
        """Whether the 重設密碼信 and the 重測提醒 may go to the email."""
        return bool(self.email) and self.confirmed_email == self.email

    @property
    def is_admin(self):
        # Staff or superuser: signs in with a password only and cannot delete itself (spec #505).
        return self.is_staff or self.is_superuser

    @property
    def age(self):
        if self.birth_year is None:
            return None
        return timezone.localdate().year - self.birth_year

    def has_consented(self):
        return self.consents.filter(version__gte=CONSENT_VERSION).exists()

    def give_consent(self):
        Consent.objects.create(user=self, version=CONSENT_VERSION)

    @transaction.atomic
    def delete_with_data(self):
        # Spec phase7_account_deletion.md: the account and everything of it, or nothing.
        # Children first, because every link to the user (and Answer to Submission) is PROTECT.
        self.sign_in_methods.all().delete()  # 登入方式 (spec #505)
        self.report_comparisons.all().delete()
        Answer.objects.filter(submission__user=self).delete()
        self.submissions.all().delete()  # norm_basis is RESTRICT, so linked pairs go together
        self.audiograms.all().delete()  # points go with them (CASCADE)
        self.consents.all().delete()
        self.report_shares.all().delete()
        AidAndSubsidy.objects.filter(user=self).delete()
        self.guide_views.all().delete()
        # The email reminders and what was sent of them (#659, #663, #855).
        RetestReminder.objects.filter(user=self).delete()
        RetestReminderSent.objects.filter(user=self).delete()
        BenefitReminder.objects.filter(user=self).delete()
        BenefitReminderSent.objects.filter(user=self).delete()
        self.delete()


class Consent(models.Model):
    # One row per agreement; older rows stay as proof of what was agreed and when.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="consents"
    )
    version = models.PositiveSmallIntegerField()
    agreed_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user} v{self.version} {self.agreed_at:%Y/%m/%d}"
