"""Spec #861 (ticket #864, ADR 0094): every 「回到…」 and 「回…」 link says data-return-link, which
return-link.js goes by. A new one without it fails here, wherever its words are written."""

import ast
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

BASE_DIR = Path(settings.BASE_DIR)
TEMPLATES = BASE_DIR / "screening" / "templates"
COMMENT = re.compile(r"\{#.*?#\}|\{% comment.*?%\}.*?\{% endcomment %\}|<!--.*?-->", re.S)
TAG = r"\{%.*?%\}|\{\{.*?\}\}"
LINK = re.compile(
    rf"<a\b(?P<attributes>(?:{TAG}|\"(?:{TAG}|[^\"])*\"|[^>\"])*)>(?P<inside>.*?)</a>", re.S
)
# What a link's reader sees: no drawings, tags or template tags.
UNSEEN = re.compile(r"<svg\b.*?</svg>|<[^>]*>|\{%.*?%\}", re.S)
MARK = "data-return-link"

# 回 in a link that does not lead back to a page seen before.
NOT_A_WAY_BACK = ("意見回饋", "回答幾題")
# Outside a link, in a template, a script or a view: 回 as a phrase's first word, however the
# phrase then reaches a link, less the words that only start with 回 (回答, 回診…).
WAY_BACK_WORDS = re.compile(
    r"(?:^|[，、「>\"'`›‹↑\s])回(?![答覆診音饋來復信應報去]|家才)[^\"'`<{\n]*"
)
# Those that are no link, or a way back of another kind:
NO_LINK = (
    "回到這裡，選剛剛存的 PDF",  # a step of importing from an iPhone
    "回到頂端",  # back-to-top.js's button
    "回上一頁",  # the ‹ (site-header.js)
)
# A way back in the words of a view: the template and the words of the link that shows it.
FROM_A_VIEW = {"還沒有報告，回首頁": ("screening/audiogram_new.html", "{{ back.0 }}")}


def templates():
    for path in sorted(TEMPLATES.rglob("*.html")):
        yield str(path.relative_to(TEMPLATES)), COMMENT.sub("", path.read_text())


def links(source):
    """Each link's attributes and the words seen in it."""
    for link in LINK.finditer(source):
        yield link["attributes"], " ".join(UNSEEN.sub("", link["inside"]).split())


def is_way_back(attributes, words):
    for other in NOT_A_WAY_BACK:
        words = words.replace(other, "")
    # The 404 page's 回上一頁 goes back already (back-link.js).
    return "回" in words and "data-back-link" not in attributes


class ReturnLinkMarkTests(SimpleTestCase):
    def test_every_way_back_in_a_template_is_marked_and_nothing_else(self):
        shown = set(FROM_A_VIEW.values())
        ways_back, marked = [], []
        for name, source in templates():
            found = list(links(source))
            self.assertEqual(len(found), len(re.findall(r"<a\b", source)), f"{name}: a link unread")
            for attributes, words in found:
                if is_way_back(attributes, words) or (name, words) in shown:
                    ways_back.append((name, words))
                if MARK in attributes.split():
                    marked.append((name, words))
        self.assertGreater(len(ways_back), 30)
        self.assertEqual(marked, ways_back, f"every 「回到…」「回…」 link needs {MARK}")

    # Words that reach a link by another way: {% include ... with button="回…" %}, a view, a script.
    def test_no_way_back_has_its_words_somewhere_else(self):
        elsewhere = []
        for name, source in templates():
            elsewhere += [(name, words) for words in self.ways_back(LINK.sub("", source))]
        for path in sorted((BASE_DIR / "screening").rglob("*.py")):
            if "tests" in path.parts or "migrations" in path.parts:
                continue
            elsewhere += [
                (path.name, node.value)
                for node in ast.walk(ast.parse(path.read_text()))
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
                if self.ways_back(node.value)
            ]
        for folder in (BASE_DIR / "frontend" / "src", BASE_DIR / "screening/static/screening"):
            for path in sorted([*folder.glob("*.js"), *folder.glob("*.jsx")]):
                if ".test." in path.name:
                    continue
                source = re.sub(r"^\s*//.*$|/\*.*?\*/", "", path.read_text(), flags=re.M | re.S)
                elsewhere += [(path.name, words) for words in self.ways_back(source)]
        self.assertEqual(
            [(name, words) for name, words in elsewhere if words not in FROM_A_VIEW],
            [],
            f"a link in these words needs {MARK}; list what is no link in NO_LINK",
        )
        self.assertEqual({words for _, words in elsewhere}, set(FROM_A_VIEW))

    def ways_back(self, text):
        found = (words[0].strip("，、「>\"'`›‹↑ \n") for words in WAY_BACK_WORDS.finditer(text))
        return [words for words in found if words.strip() not in NO_LINK]

    # The rule itself, on the ways a link has been written.
    def test_a_way_back_is_found_however_it_is_written(self):
        for source in (
            """<a href="{% url 'guide' %}">回到助聽器選配與補助</a>""",
            """<a class="x"\n   href="{% url 'my_hearing' %}?a={{ b|date:"Y/m/d" }}">\n取消，回我的紀錄\n</a>""",
            """<a href="/"><span class="a"><span class="b">回我的紀錄</span></span> <i>›</i></a>""",
            """<a href="/"><span aria-hidden="true">‹</span> 回問答小助手</a>""",
            """<a href="/"{% if a > b %} id="c"{% endif %}>{% if d %}回首頁{% endif %}</a>""",
        ):
            with self.subTest(source=source):
                self.assertEqual([is_way_back(*link) for link in links(source)], [True])
        for source in (
            '<a href="/feedback"><svg><path d="M4 4"/></svg>意見回饋</a>',
            '<a href="/" data-back-link>回上一頁</a>',
            '<a href="/" aria-label="回首頁" data-site-back><svg></svg></a>',
            '<a href="/login">登入</a>',
        ):
            with self.subTest(source=source):
                self.assertEqual([is_way_back(*link) for link in links(source)], [False])
