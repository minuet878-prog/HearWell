"""#750 (spec #741, canvas ProResult): the result page's semicircle gauge, in place of ticket #158's
score position bar: one arc for each level by the questionnaire's own thresholds, a knob where the
score is, the scale's two ends; hidden from screen readers, which read the score and level."""

import re

from django.test import TestCase
from django.urls import reverse

from screening.models import Answer, Category, Question, Questionnaire, Submission
from screening.tests.helpers import consented_user, fake_definition, register

BAND = re.compile(r'<span class="score-ruler-band ([^"]+)" style="width: ([\d.]+)%"></span>')
DOT = re.compile(r'<span class="score-ruler-dot" style="left: ([\d.]+)%"></span>')


def result_box(page):
    """The result box: score, level, unified horizontal scale and line against last time."""
    return page[page.index('<div class="result-banner') : page.index('<section class="hero-card"')]


class GaugeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = consented_user(username="gauge_user")
        cls.hhie_s = Questionnaire.objects.create(questionnaire_name="HHIE-S", code="hhie-s")
        cls.hhie_questions = Question.objects.bulk_create(
            Question(
                questionnaire=cls.hhie_s,
                question_text=f"第{i}題",
                question_number=i,
                category=Category.EMOTIONAL if i <= 5 else Category.SOCIAL,
            )
            for i in range(1, 11)
        )
        cls.hhia_s = Questionnaire.objects.create(questionnaire_name="HHIA-S", code="hhia-s")
        cls.hhia_questions = Question.objects.bulk_create(
            Question(
                questionnaire=cls.hhia_s,
                question_text=f"第{i}題",
                question_number=i,
                category=Category.EMOTIONAL if i <= 5 else Category.SOCIAL,
            )
            for i in range(1, 11)
        )
        cls.unknown = Questionnaire.objects.create(
            questionnaire_name="未設定門檻問卷", code="unconfigured"
        )
        cls.unknown_question = Question.objects.create(
            questionnaire=cls.unknown, question_text="第一題", question_number=1
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.enterContext(register(fake_definition("unconfigured")))

    def _submit(self, questionnaire, questions, scores):
        submission = Submission.objects.create(user=self.user, questionnaire=questionnaire)
        Answer.objects.bulk_create(
            Answer(submission=submission, question=question, score=score)
            for question, score in zip(questions, scores, strict=True)
        )
        return submission

    def _hhie_s(self, total):
        scores = [4] * (total // 4) + [2] * (total % 4 // 2)
        scores += [0] * (10 - len(scores))
        return self._submit(self.hhie_s, self.hhie_questions, scores)

    def _get(self, submission):
        return self.client.get(reverse("result", args=[submission.id])).content.decode()

    def test_the_knob_is_where_the_score_is_on_the_arc(self):
        # Unified horizontal scale: dot sits at score / ceiling %.
        for total, percent in ((12, "30.00"), (0, "0.00"), (20, "50.00"), (40, "100.00")):
            with self.subTest(total=total):
                self.assertEqual(DOT.findall(self._get(self._hhie_s(total))), [percent])

    def test_each_level_s_arc_runs_between_its_thresholds(self):
        questionnaire = Questionnaire.objects.create(questionnaire_name="假問卷", code="fake-level")
        question = Question.objects.create(
            questionnaire=questionnaire, question_text="第一題", question_number=1
        )
        definition = fake_definition(
            "fake-level",
            thresholds=((10, "低", "low"), (20, "高", "high")),
            advice={"low": "低建議", "high": "高建議"},
        )
        with register(definition):
            page = self._get(self._submit(questionnaire, [question], [5]))
        self.assertEqual(
            BAND.findall(page),
            [
                ("score-ruler-band-low score-ruler-band-current", "50.00"),
                ("score-ruler-band-high", "50.00"),
            ],
        )
        self.assertIn("分數尺從 0 到 20 分，您 5 分", page)

    def test_hhia_s_uses_its_own_thresholds(self):
        page = self._get(self._submit(self.hhia_s, self.hhia_questions, [4, 4, 2, 2] + [0] * 6))
        self.assertEqual(DOT.findall(result_box(page)), ["30.00"])
        self.assertIn("分數尺從 0 到 40 分", page)

    def test_second_of_two_levels_sharing_a_colour_is_the_deeper_shade(self):
        questionnaire = Questionnaire.objects.create(questionnaire_name="假問卷", code="fake-shade")
        question = Question.objects.create(
            questionnaire=questionnaire, question_text="第一題", question_number=1
        )
        definition = fake_definition(
            "fake-shade",
            thresholds=((1, "輕", "mild"), (2, "中", "moderate"), (4, "重", "severe")),
            level_colors={"mild": "normal", "moderate": "normal", "severe": "severe"},
            advice={"mild": "輕建議", "moderate": "中建議", "severe": "重建議"},
        )
        with register(definition):
            page = self._get(self._submit(questionnaire, [question], [4]))
        self.assertEqual(
            [classes for classes, _ in BAND.findall(page)],
            [
                "score-ruler-band-normal",
                "score-ruler-band-normal score-ruler-band-deep",
                "score-ruler-band-severe score-ruler-band-current",
            ],
        )

    def test_no_gauge_without_thresholds(self):
        submission = self._submit(self.unknown, [self.unknown_question], [4])
        with self.assertLogs("screening.scoring", "ERROR"):
            page = self._get(submission)
        self.assertNotIn('class="score-ruler"', page)

    def test_no_gauge_when_the_score_is_outside_the_thresholds(self):
        submission = self._submit(self.hhie_s, self.hhie_questions, [10] * 10)
        with self.assertLogs("screening.scoring", "ERROR"):
            page = self._get(submission)
        self.assertIn(
            '<h2 class="result-block-level" aria-describedby="result-score">無法判讀</h2>', page
        )
        self.assertNotIn('class="score-ruler"', page)

    def test_gauge_is_hidden_from_assistive_technology(self):
        page = self._get(self._hhie_s(12))
        self.assertIn('<div class="score-ruler" aria-hidden="true">', page)
        self.assertIn(
            '<h2 class="result-block-level visually-hidden" aria-describedby="result-score">'
            "輕度到中度影響</h2>",
            page,
        )
