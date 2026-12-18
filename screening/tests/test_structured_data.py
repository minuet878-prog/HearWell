"""JSON-LD structured data on every 公開頁面 (WebSite, BreadcrumbList, FAQPage, WebPage)."""

import json
import re

from django.test import TestCase
from django.urls import reverse

from screening import public_pages
from screening.qa_assistant import content

JSON_LD = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)


def structured_data_of(response):
    """The parsed JSON-LD document in a response, or None when absent."""
    matches = JSON_LD.findall(response.content.decode())
    if not matches:
        return None
    assert len(matches) == 1
    return json.loads(matches[0])


def graph_by_type(data):
    """{@type: node} for the @graph entries of a JSON-LD document."""
    return {node["@type"]: node for node in data["@graph"]}


class StructuredDataTests(TestCase):
    def test_the_home_page_names_the_site_and_organization(self):
        data = structured_data_of(self.client.get(reverse("index")))
        self.assertIsNotNone(data)
        self.assertEqual(data["@context"], "https://schema.org")
        nodes = graph_by_type(data)
        self.assertIn("WebSite", nodes)
        self.assertIn("Organization", nodes)
        self.assertIn("WebPage", nodes)
        self.assertNotIn("BreadcrumbList", nodes)
        self.assertEqual(nodes["WebSite"]["name"], "聽伴")
        self.assertEqual(nodes["WebSite"]["alternateName"], "tingpal")
        self.assertEqual(nodes["WebSite"]["url"], "https://testserver/")
        self.assertEqual(nodes["Organization"]["name"], "聽伴")

    def test_every_public_page_outputs_valid_json_ld_and_breadcrumbs(self):
        for path in public_pages.public_urls():
            with self.subTest(path=path):
                data = structured_data_of(self.client.get(path))
                self.assertIsNotNone(data)
                self.assertEqual(data["@context"], "https://schema.org")
                nodes = graph_by_type(data)
                self.assertIn("WebPage", nodes)
                self.assertEqual(nodes["WebPage"]["url"], f"https://testserver{path}")
                if path == "/":
                    continue
                self.assertIn("BreadcrumbList", nodes)
                items = nodes["BreadcrumbList"]["itemListElement"]
                self.assertGreaterEqual(len(items), 2)
                self.assertEqual(
                    [item["position"] for item in items], list(range(1, len(items) + 1))
                )
                self.assertEqual(items[0]["name"], "聽伴")
                self.assertEqual(items[0]["item"], "https://testserver/")
                self.assertEqual(items[-1]["item"], f"https://testserver{path}")

    def test_each_qa_answer_page_carries_faq_page_and_review_date(self):
        # Every indexed one: an answer kept out of search is not a 公開頁面 (spec #846).
        for faq in (faq for faq in content.FAQS if faq.indexed):
            with self.subTest(code=faq.code):
                data = structured_data_of(self.client.get(reverse("qa_answer", args=[faq.code])))
                nodes = graph_by_type(data)
                self.assertEqual(nodes["WebPage"]["dateModified"], faq.checked_on.isoformat())
                self.assertEqual(nodes["WebPage"]["reviewedBy"]["jobTitle"], "台灣執業聽力師")
                self.assertIn("FAQPage", nodes)
                (question,) = nodes["FAQPage"]["mainEntity"]
                self.assertEqual(question["@type"], "Question")
                self.assertEqual(question["name"], faq.question)
                answer_text = question["acceptedAnswer"]["text"]
                self.assertTrue(answer_text)
                self.assertNotIn("<", answer_text)
                self.assertNotIn(">", answer_text)

    def test_privacy_page_is_not_marked_clinically_reviewed(self):
        privacy = graph_by_type(structured_data_of(self.client.get(reverse("privacy"))))
        self.assertNotIn("reviewedBy", privacy["WebPage"])
        guide = graph_by_type(structured_data_of(self.client.get(reverse("guide"))))
        self.assertEqual(guide["WebPage"]["reviewedBy"]["jobTitle"], "台灣執業聽力師")

    def test_query_parameters_never_leak_into_structured_data_urls(self):
        data = structured_data_of(self.client.get("/guide/subsidy?from=search"))
        nodes = graph_by_type(data)
        self.assertEqual(nodes["WebPage"]["url"], "https://testserver/guide/subsidy")
        self.assertEqual(
            nodes["BreadcrumbList"]["itemListElement"][-1]["item"],
            "https://testserver/guide/subsidy",
        )

    def test_non_public_pages_output_no_structured_data(self):
        for name in ("login", "feedback", "questionnaire_list", "add_to_home"):
            with self.subTest(page=name):
                self.assertIsNone(structured_data_of(self.client.get(reverse(name))))

    def test_script_closing_characters_are_escaped_in_json_ld(self):
        page = public_pages.PublicPage(
            path="/test",
            title="A </script> & B",
            description="desc <tag>",
        )
        encoded = public_pages.structured_data_json(page, "https://testserver")
        self.assertNotIn("</script>", encoded)
        self.assertNotIn("<", encoded)
        self.assertNotIn(">", encoded)
        self.assertNotIn("&", encoded)
        parsed = json.loads(encoded)
        self.assertEqual(graph_by_type(parsed)["WebPage"]["name"], "A </script> & B")
