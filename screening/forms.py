import hashlib
import time
import unicodedata
from urllib.parse import urlsplit

from django import forms
from django.conf import settings
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordResetForm,
    SetPasswordForm,
    UserCreationForm,
)
from django.core.cache import caches
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.forms import BaseFormSet, formset_factory
from django.template import loader
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from rest_framework.throttling import BaseThrottle

from screening import family_deadlines
from screening.fitting_route import PROGRESS_ANSWERS, Progress, progress
from screening.models import (
    FEEDBACK_MAX_LENGTH,
    AidAndSubsidy,
    AidEar,
    AidLevel,
    Answer,
    ApprovedEars,
    Certificate,
    Question,
    Submission,
    Subsidy,
    User,
    shared_days,
)
from screening.questionnaires.definition import (
    HEARING_AID,
    LIFE_IMPACT,
    LISTENING,
    TINNITUS,
    UNSURE,
)
from screening.subsidy_check import QUESTIONS as SUBSIDY_QUESTIONS

ROC_OFFSET = 1911  # 民國 year + 1911 = Western year

# Issue #151: the site's own words for the rules AUTH_PASSWORD_VALIDATORS checks, in the same
# order; the validators still decide, and their error messages are unchanged.
PASSWORD_RULES = ("至少 8 個字", "不要全部是數字", "不要跟您的使用者名稱太像", "不要用太常見的密碼")
# The site's own words in place of Django's username help; its validator and 150 limit stay.
USERNAME_HELP = "登入時要輸入的名字，可以用中文、英文或數字，不要有空格。不用寫真實姓名。"
# The help under a new password: the register page and, since #527, the
# page that sets a new password from a 重設密碼信.
PASSWORD_HELP = format_html(
    "<ul>{}</ul>",
    format_html_join("", "<li>{}</li>", ((rule,) for rule in PASSWORD_RULES)),
)


def this_roc_year():
    """This year in 民國 years; less a 民國 birth year, it is User.age."""
    return timezone.localdate().year - ROC_OFFSET


def latest_roc_birth_year():
    """The latest 民國 birth year registering accepts: someone who turns 18 this year."""
    return this_roc_year() - 18


def give_birth_year_checks(field):
    """What the page's green tick and age under 出生年 read: #332 (spec #326 D6) checks against
    the latest year registering accepts; spec #611 J4 (#615) takes the birth year from this year,
    as User.age."""
    field.widget.attrs["data-max"] = latest_roc_birth_year()
    field.widget.attrs["data-this-year"] = this_roc_year()


class NoLabelSuffix:
    """Field names without Django's colon after them, the same on every form (#354)."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("label_suffix", "")
        super().__init__(*args, **kwargs)


class RegisterForm(NoLabelSuffix, UserCreationForm):
    email = forms.EmailField(
        label="電子郵件",
        # What the account's email column holds: longer is the form's error, not a database one.
        max_length=User._meta.get_field("email").max_length,
        help_text="忘記密碼時，用這個信箱確認是您本人。",
    )
    roc_birth_year = forms.CharField(
        label="出生年（選填）",
        required=False,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "maxlength": 3}),
    )

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "email")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        # Never keep UserCreationForm's default autofocus on username: normal entry leaves Tab for
        # the skip link, and errors move autofocus to the first invalid field (focus_first_error).
        self.fields["username"].widget.attrs.pop("autofocus", None)
        self.fields["username"].help_text = USERNAME_HELP
        self.fields["password1"].help_text = PASSWORD_HELP
        self.fields["password2"].help_text = ""
        give_birth_year_checks(self.fields["roc_birth_year"])

    def focus_first_error(self):
        # Match register.html's field order (roc_birth_year sits last).
        order = [*(n for n in self.fields if n != "roc_birth_year"), "roc_birth_year"]
        for name in order:
            if name in self.errors:
                self.fields[name].widget.attrs["autofocus"] = True
                return

    def clean_roc_birth_year(self):
        value = self.cleaned_data["roc_birth_year"]
        if not value:
            return None
        max_roc = latest_roc_birth_year()
        # isdecimal() accepts exactly what int() accepts; isdigit() also lets through "²".
        if not value.isdecimal() or not 1 <= int(value) <= max_roc:
            raise forms.ValidationError(f"請輸入民國 1 到 {max_roc} 年之間的數字")
        return int(value)

    def save(self, commit=True):
        user = super().save(commit=False)
        roc = self.cleaned_data["roc_birth_year"]
        user.birth_year = None if roc is None else roc + ROC_OFFSET
        if commit:
            user.save()
        return user


class GoogleNameForm(NoLabelSuffix, forms.ModelForm):
    """Spec #505 acceptance 5, 6: the name and birth year of an account made with Google, with
    the register form's fields, words and checks; no password, and the email is Google's."""

    roc_birth_year = RegisterForm.base_fields["roc_birth_year"]

    class Meta:
        model = User
        fields = ("username",)
        field_classes = UserCreationForm.Meta.field_classes  # UsernameField, as registering

    clean_username = UserCreationForm.clean_username
    clean_roc_birth_year = RegisterForm.clean_roc_birth_year

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        self.fields["username"].help_text = USERNAME_HELP
        give_birth_year_checks(self.fields["roc_birth_year"])

    def save(self, *, email, confirmed):
        user = super().save(commit=False)
        roc = self.cleaned_data["roc_birth_year"]
        user.birth_year = None if roc is None else roc + ROC_OFFSET
        user.email = email
        if confirmed:
            user.confirmed_email = email
        user.set_unusable_password()
        user.save()
        return user


class LineNameForm(GoogleNameForm):
    """Spec #506 acceptance 5-8 (the #539 mockup W4, W5): LINE gives no email, so one may be
    typed, checked as registering checks it; an email already on an account is fine (LINE does
    not know people by email)."""

    email = forms.EmailField(
        label="電子郵件（選填）",
        required=False,
        # What the account's email column holds (cross-review of #506, Spec 7).
        max_length=User._meta.get_field("email").max_length,
        help_text="LINE 帳號不見時，可以用這個信箱設密碼登入。不填也可以。",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
    )


# Spec #355: the 重設密碼信 is answered by mail to the owner's mailbox.
HELP_ADDRESS = "hearwellweb@gmail.com"


# #528 (spec #355): one address may send the forgot-password page 10 times an hour, whether the
# email is registered or not, and one email gets at most 3 重設密碼信 an hour.
TOO_MANY_RESETS = "試太多次了，請一小時後再試"
RESETS_PER_ADDRESS = 10
RESETS_PER_EMAIL = 3


RESET_WINDOW = 60 * 60


def _attempts_key(kind, value):
    # A hash, so the cache table never holds an address or an email as typed; an email in any
    # letter case counts as one.
    return f"{kind}:{hashlib.sha256(value.lower().encode()).hexdigest()}"


def attempts(kind, value):
    """How many in the window; it starts at the first attempt."""
    count, _ = caches["password_reset"].get(_attempts_key(kind, value), (0, None))
    return count


def add_attempt(kind, value, window=RESET_WINDOW):
    # The window's end is kept with the count, so a later attempt does not move it. Reading and
    # writing are two steps, so requests at the very same moment may count once between them;
    # the owner accepted the limits being about right (2026-11-13) over a new table for it.
    key = _attempts_key(kind, value)
    now = time.time()
    count, ends = caches["password_reset"].get(key, (0, now + window))
    caches["password_reset"].set(key, (count + 1, ends), timeout=ends - now)


# Failed sign-ins (the owner's pick, 2026-11-19): 5 for one username in 15 minutes, from any
# address, and 20 from one address in an hour, whatever the usernames. Past either, the password
# is not checked at all, even the right one. Someone can hold up another's username for 15
# minutes by typing it wrong; the owner accepted that over guessing without end.
TOO_MANY_SIGN_INS = "試太多次了，請稍後再試"
SIGN_INS_PER_NAME = 5
SIGN_INS_PER_ADDRESS = 20
NAME_WINDOW = 15 * 60


def _address(request):
    # The address as the guest scoring limit takes it (NUM_PROXIES: X-Forwarded-For's last,
    # which Nginx adds).
    return BaseThrottle().get_ident(request)


def sign_ins_held_up(username, request):
    return (
        attempts("sign-in-name", username) >= SIGN_INS_PER_NAME
        or attempts("sign-in-address", _address(request)) >= SIGN_INS_PER_ADDRESS
    )


def count_failed_sign_in(username, request):
    add_attempt("sign-in-name", username, window=NAME_WINDOW)
    add_attempt("sign-in-address", _address(request))


class CountedSignIn:
    """Mixed into the site's and the admin's login forms, before Django's AuthenticationForm."""

    def clean(self):
        username = self.cleaned_data.get("username") or ""
        if sign_ins_held_up(username, self.request):
            raise forms.ValidationError(TOO_MANY_SIGN_INS, code="too_many")
        try:
            return super().clean()
        except forms.ValidationError as error:
            if error.code == "invalid_login":
                count_failed_sign_in(username, self.request)
            raise


class LoginForm(NoLabelSuffix, CountedSignIn, AuthenticationForm):
    pass


class AdminLoginForm(NoLabelSuffix, CountedSignIn, AdminAuthenticationForm):
    pass


def may_reset_password(user):
    """Spec #355: ordinary active accounts only; an administrator resets on the server."""
    return user.is_active and not user.is_staff and not user.is_superuser


def _same_email(typed, stored):
    # Django's own check after its case-insensitive query: letters that only look alike after
    # NFKC folding must still match, so a look-alike address cannot reach someone else's account.
    return (
        unicodedata.normalize("NFKC", typed).casefold()
        == unicodedata.normalize("NFKC", stored).casefold()
    )


class ResetEmailNotSent(Exception):
    """#529: the mail service did not take a 重設密碼信."""


UNCONFIRMED_EMAIL = f"這個信箱還沒確認，沒辦法寄重設密碼信。請寫信到 {HELP_ADDRESS}，我們幫您處理。"


class ForgotPasswordForm(NoLabelSuffix, PasswordResetForm):
    """Spec #355: every ordinary account on the email gets a 重設密碼信, with or without a
    password (one made with Google or LINE gains one); staff, superusers and inactive accounts
    read as not registered, which the page says outright (ADR 0038)."""

    email = forms.EmailField(
        label="電子郵件",
        max_length=254,
        widget=forms.EmailInput(attrs={"autocomplete": "email", "class": "form-control"}),
    )

    def _accounts(self, email):
        users = User.objects.filter(email__iexact=email)
        return [
            user for user in users if may_reset_password(user) and _same_email(email, user.email)
        ]

    def get_users(self, email):
        # Only to an email its owner confirmed (security check 2026-11-19): a mistyped one, or
        # someone else's, would let that mailbox set the account's password.
        return [user for user in self._accounts(email) if user.email_confirmed]

    def clean_email(self):
        email = self.cleaned_data["email"]
        if not self._accounts(email):
            raise forms.ValidationError("這個信箱沒有註冊，請檢查有沒有打錯")
        return email

    def clean(self):
        email = self.cleaned_data.get("email")
        if email and attempts("email", email) >= RESETS_PER_EMAIL:
            raise forms.ValidationError(TOO_MANY_RESETS)
        # docs/design/email-confirmation-mockup.html 5: in the red box above the field.
        if email and not self.get_users(email):
            raise forms.ValidationError(UNCONFIRMED_EMAIL)
        return self.cleaned_data

    def save(self, **options):
        # The link's address from SITE_URL, never from the request's Host header, like the
        # sign-in callbacks and the 重測提醒信; without it (development) the page's own address.
        if settings.SITE_URL:
            site = urlsplit(settings.SITE_URL)
            options |= {"domain_override": site.netloc, "use_https": site.scheme == "https"}
        return super().save(**options)

    def send_mail(
        self,
        subject_template_name,
        email_template_name,
        context,
        from_email,
        to_email,
        html_email_template_name=None,
    ):
        # Django's, with replies going to the owner's mailbox and a failed send passed on.
        subject = "".join(loader.render_to_string(subject_template_name, context).splitlines())
        message = EmailMultiAlternatives(
            subject,
            loader.render_to_string(email_template_name, context),
            from_email,
            [to_email],
            reply_to=[HELP_ADDRESS],
        )
        message.attach_alternative(
            loader.render_to_string(html_email_template_name, context), "text/html"
        )
        # Django's own catches every failure to send and only logs it; the page must say so (#529).
        try:
            message.send()
        except Exception as error:
            raise ResetEmailNotSent from error


class SetNewPasswordForm(NoLabelSuffix, SetPasswordForm):
    """Spec #355: Django's 新密碼 and 新密碼確認 with the register page's rules and help."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"
        self.fields["new_password1"].help_text = PASSWORD_HELP


def answer_choices(question):
    return question.questionnaire.definition.choices(question.question_number)


def offers_not_applicable(question):
    """Whether the question lists 「不適用」, whose answer is an empty score."""
    return "na" in dict(answer_choices(question))


class PasswordConfirmForm(NoLabelSuffix, forms.Form):
    # The password asked for before deleting the account or confirming it is you (#510).
    # strip=False like Django's login and register forms: spaces are part of a password.
    password = forms.CharField(strip=False, error_messages={"required": "請輸入密碼"})

    def __init__(self, *args, request, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request
        self.user = request.user

    def clean_password(self):
        password = self.cleaned_data["password"]
        # Counted with the username's and the address's sign-ins, so neither page is a way round
        # the other.
        if sign_ins_held_up(self.user.username, self.request):
            raise forms.ValidationError(TOO_MANY_SIGN_INS)
        if not self.user.check_password(password):
            count_failed_sign_in(self.user.username, self.request)
            raise forms.ValidationError("密碼不正確")
        return password


class AddEmailForm(NoLabelSuffix, forms.Form):
    """#660 (spec #656 acceptance 8, 9): the email of an account without one, checked as
    registering checks it; nothing is sent to confirm it (Q10)."""

    email = forms.EmailField(
        label="電子郵件",
        # What the account's email column holds: longer is the form's error, not a database one.
        max_length=User._meta.get_field("email").max_length,
        help_text="請再看一次有沒有打錯，我們會寄一封確認信到這個信箱。",
        widget=forms.EmailInput(attrs={"autocomplete": "email", "class": "form-control"}),
    )

    def save(self, user):
        """Add the email to the account, only while it still has none: it is added once."""
        email = User.objects.normalize_email(self.cleaned_data["email"])
        User.objects.filter(pk=user.pk, email="").update(email=email)


class BirthYearForm(NoLabelSuffix, forms.Form):
    """#854: an account's birth year, filled in, changed or cleared from account settings, with
    the register form's field and checks."""

    roc_birth_year = RegisterForm.base_fields["roc_birth_year"]

    clean_roc_birth_year = RegisterForm.clean_roc_birth_year

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["roc_birth_year"]
        field.label = "民國出生年（選填）"
        field.widget.attrs["class"] = "form-control"
        give_birth_year_checks(field)
        if self.errors:
            field.widget.attrs["autofocus"] = True

    def save(self, user):
        roc = self.cleaned_data["roc_birth_year"]
        user.birth_year = None if roc is None else roc + ROC_OFFSET
        user.save(update_fields=["birth_year"])


class AnswerForm(NoLabelSuffix, forms.Form):
    score = forms.TypedChoiceField(
        coerce=int,
        widget=forms.RadioSelect(attrs={"class": "choice-group"}),
        error_messages={"required": "這一題還沒有回答"},
    )
    question_id = forms.ModelChoiceField(
        queryset=Question.objects.all(), widget=forms.HiddenInput()
    )

    def __init__(self, *args, choices=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["score"].choices = choices
        self.fields["score"].coerce = lambda value: None if value == "na" else int(value)


class HearingAidForm(NoLabelSuffix, forms.Form):
    wearing_hearing_aid = forms.TypedChoiceField(
        # 沒戴 first, as the wizard and React page (#362); the values saved are unchanged.
        choices=((False, "沒戴"), (True, "有戴")),
        coerce=lambda value: value == "True",
        widget=forms.RadioSelect(attrs={"class": "choice-group"}),
    )

    def __init__(self, *args, message, **kwargs):
        # message: the questionnaire's own (Definition.wearing_error), asked as its question is.
        super().__init__(*args, **kwargs)
        self.fields["wearing_hearing_aid"].error_messages.update(
            {"required": message, "invalid_choice": message}
        )


class BaseAnswerFormSet(BaseFormSet):
    def __init__(
        self,
        *args,
        questions,
        **kwargs,
    ):
        self.questions = questions
        # A questionnaire has a fixed set of questions, so no form may be left blank. Django lets
        # "extra" forms (index >= INITIAL_FORMS) pass empty; a tampered TOTAL_FORMS then reached
        # clean() with no question_id and returned 500.
        kwargs["form_kwargs"] = {**kwargs.get("form_kwargs", {}), "empty_permitted": False}
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        # Forms past the real questions (tampered TOTAL_FORMS) get no choices, so they fail.
        if index is not None and index < len(self.questions):
            kwargs["choices"] = answer_choices(self.questions[index])
        return kwargs

    def clean(self):
        if any(self.errors):
            raise forms.ValidationError("表單資料有誤，請重新確認每一題的作答")
        expected = [question.id for question in self.questions]
        submitted = []
        for form in self:
            submitted.append(form.cleaned_data["question_id"].id)
        if len(submitted) != len(set(submitted)):
            raise forms.ValidationError("重複題目")
        elif set(submitted) != set(expected):
            raise forms.ValidationError("有題目沒有作答")

    def save(self, user, questionnaire, **extra):
        # All or nothing: no submission without its answers.
        with transaction.atomic():
            submission = Submission.objects.create(user=user, questionnaire=questionnaire, **extra)
            Answer.objects.bulk_create(
                Answer(
                    submission=submission,
                    question=form.cleaned_data["question_id"],
                    score=form.cleaned_data["score"],
                )
                for form in self
            )
        return submission


AnswerFormSet = formset_factory(AnswerForm, formset=BaseAnswerFormSet, extra=0)


class AgeGroupForm(NoLabelSuffix, forms.Form):
    # The answers' values, also used when the birth year already tells the age (#152).
    ADULT, OLDER = "adult", "older"
    age_group = forms.ChoiceField(
        label="您目前的實際年齡？",
        choices=((ADULT, "18–64 歲"), (OLDER, "65 歲以上")),
        # One answer per row, the whole row a tap target, as on the answer page (#362).
        widget=forms.RadioSelect(attrs={"class": "choice-group choice-stack"}),
        error_messages={"required": "請選擇您的年齡區間"},
    )


class ConcernForm(NoLabelSuffix, forms.Form):
    # The recommendation wizard's first question (ADR 0030).
    concern = forms.ChoiceField(
        label="您最想了解什麼？",
        choices=(
            (LIFE_IMPACT, "聽不清楚對生活、心情的影響"),
            (TINNITUS, "耳鳴的困擾"),
            (LISTENING, "吵雜地方、多人說話聽不懂"),
            (HEARING_AID, "助聽器戴得好不好"),
            (UNSURE, "不確定"),
        ),
        # One answer per row, the whole row a tap target, as on the answer page (#362).
        widget=forms.RadioSelect(attrs={"class": "choice-group choice-stack"}),
        error_messages={"required": "請選擇您最想了解的事"},
    )


class ComparisonRecordField(forms.ModelChoiceField):
    # The Taipei dates this questionnaire's comparable records share; set by the form.
    shared_days = frozenset()

    def label_from_instance(self, obj):
        result = obj.questionnaire.definition.comparison.record_result(obj)
        when = timezone.localtime(obj.created_at)
        shown = when.strftime("%Y/%m/%d %H:%M" if when.date() in self.shared_days else "%Y/%m/%d")
        return f"{shown}・{result}"


class HhiComparisonForm(NoLabelSuffix, forms.Form):
    # Radio cards (#190). Nothing is saved until the user presses save (ADR 0003); with no saved
    # pair, a side with only one record has it chosen, two or more wait for the user (F2).
    unaided = ComparisonRecordField(
        label="沒戴助聽器時",
        queryset=Submission.objects.none(),
        widget=forms.RadioSelect(attrs={"class": "choice-group choice-stack"}),
    )
    aided = ComparisonRecordField(
        label="戴助聽器時",
        queryset=Submission.objects.none(),
        widget=forms.RadioSelect(attrs={"class": "choice-group choice-stack"}),
    )

    def __init__(self, *args, user, questionnaire, **kwargs):
        super().__init__(*args, **kwargs)
        records = user.submissions.filter(questionnaire=questionnaire).select_related(
            "questionnaire"
        )
        records = questionnaire.definition.comparison.records(records)
        days = shared_days(
            records.filter(wearing_hearing_aid__isnull=False).values_list("created_at", flat=True)
        )
        choose_lone_records = not self.initial  # no saved pair
        for name, wearing in (("unaided", False), ("aided", True)):
            self.fields[name].queryset = records.filter(wearing_hearing_aid=wearing)
            self.fields[name].shared_days = days
            if choose_lone_records:
                # Two are enough to tell a lone record; chosen through initial, as a saved pair is.
                first_two = list(self.fields[name].queryset.values_list("pk", flat=True)[:2])
                if len(first_two) == 1:
                    self.initial[name] = first_two[0]


class CertificateForm(NoLabelSuffix, forms.ModelForm):
    # The certificate question (spec #291 Q2): one press of an answer sends it. 未達補助標準 is
    # 我的進度's to choose (ADR 0093).
    certificate = forms.ChoiceField(
        label="您有聽覺機能的身心障礙證明嗎？",
        help_text="第二類 b230、s260，或舊制 02",
        choices=[choice for choice in Certificate.choices if choice[0] != Certificate.BELOW],
    )

    class Meta:
        model = AidAndSubsidy
        fields = ("certificate",)


def _done_or_not_yet(label, done):
    # #294: 完成了 / 收到了, or 還沒, kept as True or False.
    return forms.TypedChoiceField(
        label=label, choices=((True, done), (False, "還沒")), coerce=lambda value: value == "True"
    )


class Form9Form(NoLabelSuffix, forms.ModelForm):
    form_9_done = _done_or_not_yet("九號表完成了嗎？", "完成了")

    class Meta:
        model = AidAndSubsidy
        fields = ("form_9_done",)


class NoticeForm(NoLabelSuffix, forms.ModelForm):
    notice_received = _done_or_not_yet("收到核定公文了嗎？", "收到了")

    class Meta:
        model = AidAndSubsidy
        fields = ("notice_received",)


class ApprovedEarsForm(NoLabelSuffix, forms.ModelForm):
    approved_ears = forms.ChoiceField(label="核定的是單耳還是雙耳？", choices=ApprovedEars.choices)

    class Meta:
        model = AidAndSubsidy
        fields = ("approved_ears",)


class ApprovedLevelForm(NoLabelSuffix, forms.ModelForm):
    level = forms.ChoiceField(label="補助的等級是？", choices=AidLevel.choices)

    class Meta:
        model = AidAndSubsidy
        fields = ("level",)


def _radios(label, choices, css="choice-group"):
    # Not required for the browser: only the ones the chosen step asks count (clean).
    return forms.ChoiceField(
        label=label,
        choices=choices,
        required=False,
        widget=forms.RadioSelect(attrs={"class": css}),
    )


class ProgressForm(NoLabelSuffix, forms.Form):
    """我的進度 (ADR 0093): how far the user has got, then only what that step asks, the notice's
    ears and level or the hearing aids'. The page's CSS shows the questions by the step chosen;
    what is sent with any other step is not read."""

    step = forms.ChoiceField(
        label="您現在到哪一步？",
        choices=Progress.choices,
        error_messages={"required": "請選擇現在到哪一步"},
        widget=forms.RadioSelect(attrs={"class": "choice-group choice-stack"}),
    )
    approved_ears = _radios("核定的是單耳還是雙耳？", ApprovedEars.choices)
    fitted_on = forms.DateField(
        label="這副助聽器哪一天開始戴？",
        help_text="可以看購買收據或保固書上的日期",
        required=False,
        widget=forms.DateInput(
            format="%Y-%m-%d", attrs={"type": "date", "class": "form-control form-control-lg"}
        ),
    )
    ear = _radios("戴哪一耳？", AidEar.choices)
    subsidy = _radios("有沒有用身障補助買？", Subsidy.choices)
    level = _radios("補助的等級是？", AidLevel.choices, "choice-group choice-stack")
    form_25_done = _radios("二十五號表完成了嗎？", ((True, "完成了"), (False, "還沒")))

    def __init__(self, *args, aid, wearing, step=None, **kwargs):
        self.aid = aid
        initial = {
            name: getattr(aid, name)
            for name in ("approved_ears", "fitted_on", "ear", "subsidy", "level", "form_25_done")
        }
        if aid.notice_received and not aid.subsidy:
            initial["subsidy"] = Subsidy.DISABILITY  # what the notice says
        super().__init__(
            *args, initial=initial | {"step": step or progress(aid, wearing)}, **kwargs
        )
        self.fields["fitted_on"].widget.attrs["max"] = timezone.localdate().isoformat()

    def clean_fitted_on(self):
        fitted_on = self.cleaned_data["fitted_on"]
        if fitted_on and fitted_on > timezone.localdate():
            raise forms.ValidationError("開始配戴日期不能是未來")
        return fitted_on

    def clean(self):
        cleaned_data = super().clean()
        step = cleaned_data.get("step")
        asked = {
            Progress.NOTICE: {
                "approved_ears": "請選擇單耳或雙耳",
                "level": "請選擇補助的等級",
            },
            Progress.WEARING: {
                "fitted_on": "請選擇開始戴的日期",
                "subsidy": "請選擇有沒有用身障補助",
            },
        }.get(step, {})
        for name in set(self.errors) - {"step"}:
            if step != Progress.WEARING and name not in asked:
                del self.errors[name]  # left in a question this step does not show
        for name, words in asked.items():
            if name not in self.errors and not cleaned_data.get(name):
                self.add_error(name, words)
        return cleaned_data

    def save(self):
        data, aid = self.cleaned_data, self.aid
        step = data["step"]
        if step == Progress.WEARING:
            aid.fitted_on, aid.ear, aid.subsidy = data["fitted_on"], data["ear"], data["subsidy"]
            if aid.subsidy == Subsidy.DISABILITY:
                aid.certificate = Certificate.YES  # it is only given to someone with one
                aid.form_25_done = {"True": True, "False": False}.get(data["form_25_done"])
            else:
                aid.notice_received = aid.form_25_done = None
        else:
            aid.certificate, aid.form_9_done, aid.notice_received = PROGRESS_ANSWERS[step]
            aid.approved_ears = data["approved_ears"]
            aid.fitted_on, aid.ear, aid.subsidy, aid.form_25_done = None, "", "", None
        aid.level = data["level"]
        aid.clean()  # drops the ears and level that go with neither the notice nor the subsidy
        aid.save()


def _deadline_date(label):
    # autocomplete="off": on a shared phone the browser should not offer the last person's days.
    return forms.DateField(
        label=label,
        required=False,
        error_messages={"invalid": family_deadlines.INVALID_ERROR},
        widget=forms.DateInput(
            format="%Y-%m-%d",
            attrs={
                "type": "date",
                "autocomplete": "off",
                "class": "form-control form-control-lg",
            },
        ),
    )


class DeadlineForm(NoLabelSuffix, forms.Form):
    # 期限試算 (#432, spec #426). No max on the inputs: the browser would stop a future day with a
    # bubble of its own instead of the page's error.
    form_9_on = _deadline_date(family_deadlines.FORM_9_LABEL)
    notice_on = _deadline_date(family_deadlines.NOTICE_LABEL)
    fitted_on = _deadline_date(family_deadlines.FITTED_LABEL)

    def clean(self):
        cleaned_data = super().clean()
        today = timezone.localdate()
        for name, day in list(cleaned_data.items()):  # add_error takes the field out of it
            if day and day > today:
                self.add_error(name, family_deadlines.FUTURE_ERROR)
        if not self.errors and not any(cleaned_data.values()):
            raise forms.ValidationError(family_deadlines.BLANK_ERROR)
        return cleaned_data


# The stops the home page's card asks (#293, #745), by slug: each stop's questions in the order
# they are asked, one at a time (#294: the notice's three). 我的進度 (ProgressForm) asks the rest.
STOP_QUESTIONS = {
    "assessment": (CertificateForm,),
    "form-9": (Form9Form,),
    "notice": (NoticeForm, ApprovedEarsForm, ApprovedLevelForm),
}


class SubsidyCheckForm(NoLabelSuffix, forms.Form):
    # #431 (spec #426): the questions are subsidy_check.py's, all five to be answered. Not marked
    # required for the browser: unanswered ones reach the page's own summary, as text anyone can
    # read and links to each, rather than a bubble on the first one.
    use_required_attribute = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        unanswered = "這一題還沒有回答"
        for question in SUBSIDY_QUESTIONS:
            self.fields[question.name] = forms.ChoiceField(
                label=question.label,
                choices=question.choices,
                # One answer per row, the whole row a tap target, as on the answer page (#362).
                widget=forms.RadioSelect(attrs={"class": "choice-group choice-stack"}),
                error_messages={"required": unanswered, "invalid_choice": unanswered},
            )


class SubsidyEstimateForm(NoLabelSuffix, forms.Form):
    # #775 (spec #774): the one subsidy_estimate.py question on screen. Not marked required for
    # the browser, as 補助檢核: 上一題 is sent without an answer, and one left out is said on the
    # page itself.
    use_required_attribute = False

    def __init__(self, question, *args, **kwargs):
        super().__init__(*args, **kwargs)
        unanswered = "請選一個答案。"
        self.fields[question.name] = forms.ChoiceField(
            label=question.label,
            choices=question.choices,
            widget=forms.RadioSelect(attrs={"class": "choice-group choice-stack"}),
            error_messages={"required": unanswered, "invalid_choice": unanswered},
        )


# Spec #633 (#637): one address may send 5 意見回饋 an hour, counted as the forgot-password page
# counts (attempts, add_attempt); the whole site keeps at most 100 a day, Taipei time.
FEEDBACKS_PER_ADDRESS = 5
FEEDBACKS_PER_DAY = 100
TOO_MANY_FEEDBACKS_AN_HOUR = "這一小時送太多次了，請一小時後再試。您寫的字還在下面。"


class FeedbackForm(NoLabelSuffix, forms.Form):
    # Spec #633 (#636): the 意見回饋 page's form; the words are the owner's to change (#634
    # mockup, marked draft).
    text = forms.CharField(
        label="想跟我們說的話",
        max_length=FEEDBACK_MAX_LENGTH,
        help_text=f"最多 {FEEDBACK_MAX_LENGTH:,} 字",
        error_messages={
            "required": "請先寫下想說的話",
            "max_length": "請縮短到 %(limit_value)d 字以內，現在是 %(show_value)d 字",
        },
    )
    email = forms.EmailField(
        label="Email（選填）",
        required=False,
        help_text="想收到回覆才填。",
        error_messages={"invalid": "Email 格式不對，請檢查，或清空不填"},
    )
    # Spec #633 Q9: a box people never see and screen readers skip (feedback.html); only a robot
    # fills it, and is told it was sent (views.feedback).
    website = forms.CharField(required=False)


class QaQuestionForm(NoLabelSuffix, forms.Form):
    # #399 (spec #396): a typed question for the Q&A assistant, up to 200 characters, the only
    # guard against floods (spec #396 Out of Scope).
    question = forms.CharField(
        label="請輸入您想問的事",
        max_length=200,
        # #400 (ADR 0034): said where the question is typed, to everyone, signed in or not.
        help_text=(
            "您打的問題會匿名保存 90 天，用來補充題目；請不要輸入姓名、電話、身分證字號、病歷號碼。"
        ),
        error_messages={
            "required": "請輸入您想問的事，再按「找答案」",
            "max_length": "請縮短到 %(limit_value)d 字以內，現在是 %(show_value)d 字",
        },
    )

    @classmethod
    def showing(cls, hints):
        """An empty box with the hints a posted question got (its errors' get_json_data()).

        #399: a blank or too long question also goes back with Post/Redirect/Get, and only
        its hints are kept on the way, never the question itself.
        """
        form = cls(data={})
        form.errors["question"] = form.error_class(
            [forms.ValidationError(hint["message"], code=hint["code"]) for hint in hints]
        )
        return form
