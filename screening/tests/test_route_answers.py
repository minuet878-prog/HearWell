from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from screening.fitting_route import fitting_state
from screening.models import AidAndSubsidy, GuideChapterView, User
from screening.tests import test_guide_summary
from screening.tests.helpers import consented_user

# The home page's card, the one place these are asked since ADR 0093.
HOME_CARD = "/#journey-now"
PTA_55 = test_guide_summary.PTA_55


def marks(user, slug):
    """#779: the stop's state on the 選配路線, in the words the route marked it with before my
    guide stopped drawing it (已完成, 您在這裡, 不適用, in that order)."""
    state = fitting_state(user, timezone.localdate())
    found = (
        ("已完成", slug in state.done),
        ("您在這裡", slug == state.stop),
        ("不適用", slug in state.not_applicable),
    )
    return [mark for mark, on in found if on]


class RouteAnswerTests(TestCase):
    """#293 (spec #291 acceptance 7, 28): one POST takes a stop's answer, for request.user
    only, signed in and consented, and goes back to where it was asked, the home page's card."""

    def setUp(self):
        self.user = consented_user(username="answering_user")
        self.client.force_login(self.user)

    def post(self, certificate="yes", next_url=HOME_CARD, client=None, stop="assessment"):
        data = {"stop": stop, "certificate": certificate, "next": next_url}
        return (client or self.client).post(reverse("route_answer"), data)

    def certificate(self, user=None):
        aid = AidAndSubsidy.for_user(user or self.user)
        return aid and aid.certificate

    def test_each_answer_is_kept_and_goes_back_to_where_it_was_asked(self):
        for answer in ("yes", "applying", "no_subsidy"):
            with self.subTest(answer=answer):
                response = self.post(answer)
                self.assertRedirects(response, HOME_CARD, fetch_redirect_response=False)
                self.assertEqual(self.certificate(), answer)
        self.assertEqual(AidAndSubsidy.objects.count(), 1)

    def test_without_a_next_or_with_another_site_s_it_goes_to_the_home_page(self):
        # ADR 0093: the chapters ask nothing at their feet any more, so the card's page it is.
        for next_url in ("", "https://example.com/guide"):
            with self.subTest(next_url=next_url):
                response = self.post("applying", next_url=next_url)
                self.assertRedirects(response, "/", fetch_redirect_response=False)
                self.assertEqual(self.certificate(), "applying")

    def test_only_the_signed_in_user_s_answer_changes(self):
        other = consented_user(username="other_answering_user")
        AidAndSubsidy.objects.create(user=other, certificate="applying", ear="left")
        self.post("no_subsidy")
        self.assertEqual(self.certificate(other), "applying")
        self.assertEqual(AidAndSubsidy.for_user(other).ear, "left")
        self.assertEqual(self.certificate(), "no_subsidy")

    def test_answering_keeps_the_other_answers(self):
        AidAndSubsidy.objects.create(user=self.user, ear="both", subsidy="disability", level="mid")
        self.post("yes")
        aid = AidAndSubsidy.for_user(self.user)
        self.assertEqual((aid.ear, aid.subsidy, aid.level), ("both", "disability", "mid"))

    def test_signed_out_goes_to_log_in_and_keeps_nothing(self):
        self.client.logout()
        response = self.post()
        self.assertTrue(response["Location"].startswith(reverse("login")))
        self.assertFalse(AidAndSubsidy.objects.exists())

    def test_without_consent_goes_to_the_consent_page_and_keeps_nothing(self):
        user = User.objects.create_user(username="not_consented_user")
        self.client.force_login(user)
        response = self.post()
        self.assertTrue(response["Location"].startswith(reverse("consent")))
        self.assertFalse(AidAndSubsidy.objects.exists())

    def test_without_the_csrf_token_it_is_refused(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(self.post(client=client).status_code, 403)
        self.assertFalse(AidAndSubsidy.objects.exists())

    def test_only_post(self):
        self.assertEqual(self.client.get(reverse("route_answer")).status_code, 405)

    def test_the_response_is_never_cached(self):
        self.assertIn("no-store", self.post()["Cache-Control"])

    def test_a_stop_without_a_question_is_refused(self):
        # After-fitting and form 25 are asked on 我的進度 alone (ADR 0093).
        for stop in ("before-you-go", "after-fitting", "form-25", "payout", "nonsense", ""):
            with self.subTest(stop=stop):
                self.assertEqual(self.post(stop=stop).status_code, 400)
        self.assertFalse(AidAndSubsidy.objects.exists())

    def test_an_answer_not_offered_is_refused_and_keeps_nothing(self):
        AidAndSubsidy.objects.create(user=self.user, certificate="yes", form_9_done=True)
        for stop, field, answer in (
            ("assessment", "certificate", "maybe"),
            ("assessment", "certificate", ""),
            ("form-9", "form_9_done", "maybe"),
            ("notice", "approved_ears", "three"),
        ):
            with self.subTest(field=field, answer=answer):
                data = {"stop": stop, field: answer}
                self.assertEqual(self.client.post(reverse("route_answer"), data).status_code, 400)
        aid = AidAndSubsidy.for_user(self.user)
        self.assertEqual((aid.certificate, aid.form_9_done, aid.approved_ears), ("yes", True, ""))


class RouteQuestionTests(TestCase):
    """#293 (spec #291 acceptance 6, 7, 18, 20): the certificate's answer moves the 選配路線 on.
    #779: my guide no longer draws the route, so its state is read where every page reads it;
    the question is the home page's card's, and 我的進度's (test_guide_progress)."""

    def setUp(self):
        self.user = consented_user(username="route_question_user")
        self.client.force_login(self.user)
        self.make(PTA_55, PTA_55)
        GuideChapterView.objects.create(user=self.user, chapter="before-you-go")

    make = test_guide_summary.GuideSummaryTests.make

    def marks(self, slug):
        return marks(self.user, slug)

    def test_no_certificate_short_of_the_threshold_is_below_the_standard(self):
        # The owner, 2026-12-22: 我的進度's 未達補助標準但想嘗試助聽器, as an estimate keeps it.
        test_guide_summary.GuideSummaryTests.make(self, (45,) * 4, (45,) * 4)
        self.answer("no_subsidy")
        self.assertEqual(AidAndSubsidy.for_user(self.user).certificate, "below")

    def answer(self, certificate):
        data = {"stop": "assessment", "certificate": certificate, "next": HOME_CARD}
        self.client.post(reverse("route_answer"), data)

    def test_having_one_marks_it_done_and_moves_on_to_form_9(self):
        self.answer("yes")
        self.assertEqual(self.marks("assessment"), ["已完成"])
        self.assertEqual(self.marks("form-9"), ["您在這裡"])

    def test_applying_stays_here(self):
        self.answer("applying")
        self.assertEqual(self.marks("assessment"), ["您在這裡"])

    def test_not_applying_folds_the_subsidy_s_stops_away_none_not_applicable(self):
        # #596 (spec #593 acceptance 8, ADR 0063): in place of four pale 不適用 stops.
        self.answer("no_subsidy")
        state = fitting_state(self.user, timezone.localdate())
        for slug in ("form-9", "notice", "form-25", "payout"):
            with self.subTest(stop=slug):
                self.assertNotIn(slug, state.stops)
        self.assertEqual(self.marks("types-and-prices"), ["您在這裡"])
        self.assertEqual(state.not_applicable, frozenset())

    def test_changing_to_applying_takes_the_done_away(self):
        self.answer("yes")
        self.answer("applying")
        self.assertEqual(self.marks("assessment"), ["您在這裡"])
        self.assertEqual(self.marks("form-9"), [])


def migrate_to(targets):
    """The models as they stood at targets, the test database migrated there."""
    executor = MigrationExecutor(connection)
    executor.migrate(list(targets))
    return executor.loader.project_state(list(targets)).apps


class CertificateRewordMigrationTests(TransactionTestCase):
    """#597 (spec #593 acceptance 25): the certificate's answers reworded, every stored value
    kept as it was."""

    before = (("screening", "0035_signinmethod_line"),)
    after = (("screening", "0036_certificate_answers_reworded"),)

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_every_answer_keeps_its_value(self):
        apps = migrate_to(self.before)
        old_user, old_aid = (
            apps.get_model("screening", "User"),
            apps.get_model("screening", "AidAndSubsidy"),
        )
        stored = {"has_one": "yes", "applying": "applying", "none": "no_subsidy", "blank": ""}
        for name, answer in stored.items():
            old_aid.objects.create(user=old_user.objects.create(username=name), certificate=answer)
        new_aid = migrate_to(self.after).get_model("screening", "AidAndSubsidy")
        self.assertEqual(dict(new_aid.objects.values_list("user__username", "certificate")), stored)


class CertificateMigrationTests(TransactionTestCase):
    """#293, spec #291 Q17: in the one 0027, #284's yes / not yet becomes the three answers;
    還沒有 stays at the stop."""

    before = (("screening", "0026_aid_and_subsidy"),)
    after = (("screening", "0027_route_progress"),)

    def _migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(list(targets))
        return executor.loader.project_state(list(targets)).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_yes_is_yes_not_yet_is_applying_and_unanswered_stays_so(self):
        apps = self._migrate(self.before)
        old_user, old_aid = (
            apps.get_model("screening", "User"),
            apps.get_model("screening", "AidAndSubsidy"),
        )
        for name, answer in (("has_one", True), ("not_yet", False), ("unanswered", None)):
            user = old_user.objects.create(username=name)
            old_aid.objects.create(user=user, has_certificate=answer)
        new_aid = self._migrate(self.after).get_model("screening", "AidAndSubsidy")
        certificates = dict(new_aid.objects.values_list("user__username", "certificate"))
        self.assertEqual(certificates, {"has_one": "yes", "not_yet": "applying", "unanswered": ""})


class Form9AndNoticeRouteTests(TestCase):
    """#294 (spec #291 acceptance 8, 9, 18): 九號表 and 等待核定公文 answered one press each, the
    notice's three questions one after another. #779: my guide no longer draws the route, so
    its state is read as every page reads it; the questions are the home page's card's."""

    def setUp(self):
        self.user = consented_user(username="form_9_route_user")
        self.client.force_login(self.user)
        self.make(PTA_55, PTA_55)
        GuideChapterView.objects.create(user=self.user, chapter="before-you-go")
        AidAndSubsidy.objects.create(user=self.user, certificate="yes")

    make = test_guide_summary.GuideSummaryTests.make
    marks = RouteQuestionTests.marks

    def answer(self, stop, name, value, next_url=None):
        data = {"stop": stop, name: value}
        if next_url:
            data["next"] = next_url
        return self.client.post(reverse("route_answer"), data)

    def aid(self):
        return AidAndSubsidy.for_user(self.user)

    def test_done_moves_on_to_the_notice(self):
        response = self.answer("form-9", "form_9_done", "True")
        self.assertRedirects(response, "/?done=form-9#journey-now", fetch_redirect_response=False)
        self.assertIs(self.aid().form_9_done, True)
        self.assertEqual(self.marks("form-9"), ["已完成"])
        self.assertEqual(self.marks("notice"), ["您在這裡"])

    def test_form_9_not_yet_stays_here(self):
        self.answer("form-9", "form_9_done", "False")
        self.assertIs(self.aid().form_9_done, False)
        self.assertEqual(self.marks("form-9"), ["您在這裡"])

    def test_not_yet_after_done_takes_the_done_away(self):
        self.answer("form-9", "form_9_done", "True")
        self.answer("form-9", "form_9_done", "False")
        self.assertEqual(self.marks("form-9"), ["您在這裡"])

    def at_the_notice(self):
        AidAndSubsidy.objects.filter(user=self.user).update(form_9_done=True)

    def test_received_then_the_ears_then_the_level_and_only_then_is_done(self):
        self.at_the_notice()
        response = self.answer("notice", "notice_received", "True")
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertEqual(self.marks("notice"), ["您在這裡"])
        self.answer("notice", "approved_ears", "both")
        self.assertEqual(self.marks("notice"), ["您在這裡"])
        self.answer("notice", "level", "mid")
        self.assertEqual(self.marks("notice"), ["已完成"])
        self.assertEqual(self.marks("types-and-prices"), ["您在這裡"])
        aid = self.aid()
        self.assertEqual((aid.notice_received, aid.approved_ears, aid.level), (True, "both", "mid"))

    def test_notice_not_yet_stays_here(self):
        self.at_the_notice()
        self.answer("notice", "notice_received", "False")
        self.assertIs(self.aid().notice_received, False)
        self.assertEqual(self.marks("notice"), ["您在這裡"])

    def test_changing_to_not_yet_takes_the_done_away_and_clears_what_it_approved(self):
        self.at_the_notice()
        AidAndSubsidy.objects.filter(user=self.user).update(
            notice_received=True, approved_ears="both", level="mid"
        )
        self.answer("notice", "notice_received", "False")
        self.assertEqual(self.marks("notice"), ["您在這裡"])
        aid = self.aid()
        self.assertEqual((aid.notice_received, aid.approved_ears, aid.level), (False, "", ""))
