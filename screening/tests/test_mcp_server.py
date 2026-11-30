"""Tests for the public read-only MCP server (ADR 0088)."""

import os
import subprocess
import sys
from textwrap import dedent
from unittest.mock import patch

import httpx2
from django.test import SimpleTestCase
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from screening import subsidy_estimate
from screening.mcp_server import tools
from screening.mcp_server.asgi import create_app
from screening.mcp_server.server import mcp


class MCPHTTPTests(SimpleTestCase):
    @patch.dict(os.environ, {"ALLOWED_HOSTS": "127.0.0.1:*"})
    async def test_client_can_discover_and_call_subsidy_tool(self):
        app = create_app()
        url = "http://127.0.0.1:8765/mcp"
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http,
            streamable_http_client(url, http_client=http) as streams,
            ClientSession(*streams) as client,
        ):
            await client.initialize()
            listing = await client.list_tools()
            tools_by_name = {tool.name: tool for tool in listing.tools}
            fields = {
                "estimate_hearing_aid_subsidy": {
                    "certificate",
                    "progress",
                    "grade",
                    "ears",
                    "household",
                    "mild_at_65",
                    "elder",
                },
                "find_assistive_device_centres": {"county"},
                "find_assessment_hospitals": {"county", "keyword"},
                "interpret_audiogram": {
                    "source",
                    "points",
                    "wearing_hearing_aid",
                    "life_impact_level",
                },
                "search_hearing_faq": {"query", "topic", "code"},
            }
            self.assertEqual(set(tools_by_name), set(fields))
            for name, expected in fields.items():
                with self.subTest(tool=name):
                    schema = tools_by_name[name].input_schema
                    self.assertEqual(set(schema["properties"]), expected)
                    required = {"source", "points"} if name == "interpret_audiogram" else set()
                    self.assertEqual(set(schema.get("required", [])), required)
            subsidy_tool = tools_by_name["estimate_hearing_aid_subsidy"]

            result = await client.call_tool(subsidy_tool.name, {})
            self.assertFalse(result.is_error)
            self.assertEqual(result.structured_content["status"], "needs_more_info")
            self.assertEqual(result.structured_content["next_question"]["field"], "certificate")

    def test_all_tools_run_over_http_without_django_setup(self):
        script = dedent("""
            import asyncio
            import httpx2
            from django.apps import apps
            from django.conf import settings
            from screening.mcp_server.asgi import app

            async def call_all_tools():
                calls = (
                    ("estimate_hearing_aid_subsidy", {}, "next_question"),
                    ("find_assistive_device_centres", {}, "counties"),
                    ("find_assessment_hospitals", {}, "counties"),
                    ("interpret_audiogram", {"source": "self_test", "points": [
                        {"ear": "right", "frequency": 500, "db": 0}
                    ]}, "ears"),
                    ("search_hearing_faq", {}, "faqs"),
                )
                async with (
                    app.router.lifespan_context(app),
                    httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http,
                ):
                    for name, arguments, field in calls:
                        reply = await http.post(
                            "http://127.0.0.1/mcp",
                            headers={
                                "Accept": "application/json, text/event-stream",
                                "Mcp-Protocol-Version": "2025-11-25",
                            },
                            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": name, "arguments": arguments}},
                        )
                        reply.raise_for_status()
                        result = reply.json()["result"]
                        assert not result["isError"] and field in result["structuredContent"], name
                assert not settings.configured and not apps.ready

            asyncio.run(call_all_tools())
        """)
        env = {**os.environ, "ALLOWED_HOSTS": "127.0.0.1"}
        env.pop("DJANGO_SETTINGS_MODULE", None)
        result = subprocess.run(
            [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=15
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class MCPEndpointPolicyTests(SimpleTestCase):
    @patch.dict(
        os.environ,
        {
            "ALLOWED_HOSTS": "tingpal.tw",
            "SITE_URL": "https://tingpal.tw",
            "MCP_ALLOWED_ORIGINS": "https://inspector.example",
        },
    )
    async def test_production_host_browser_origin_and_indexing_policy(self):
        app = create_app()
        url = "https://tingpal.tw/mcp"
        origin = "https://inspector.example"
        message = {"jsonrpc": "2.0", "method": "tools/list", "id": 1}
        headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        }
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http,
        ):
            reply = await http.post(url, json=message, headers=headers)
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(reply.headers["x-robots-tag"], "noindex")

            reply = await http.options(
                url,
                headers={
                    "Host": "other.example",
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                },
            )
            self.assertEqual(reply.status_code, 421)

            reply = await http.post(url, json=message, headers={**headers, "Host": "other.example"})
            self.assertEqual(reply.status_code, 421)

            reply = await http.post(
                url, json=message, headers={**headers, "Origin": "https://other.example"}
            )
            self.assertEqual(reply.status_code, 403)
            self.assertNotIn("access-control-allow-origin", reply.headers)

            reply = await http.post(url, json=message, headers={**headers, "Origin": origin})
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(reply.headers["access-control-allow-origin"], origin)
            self.assertNotIn("access-control-allow-credentials", reply.headers)
            self.assertIn("mcp-session-id", reply.headers["access-control-expose-headers"].lower())

            reply = await http.options(
                url,
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "Mcp-Protocol-Version, Mcp-Session-Id",
                },
            )
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(reply.headers["access-control-allow-origin"], origin)
            self.assertEqual(reply.headers["x-robots-tag"], "noindex")


@patch.dict(os.environ, {"SITE_URL": ""})
class AssistiveDeviceCentreToolTests(SimpleTestCase):
    async def test_tool_returns_centres_for_normalized_county(self):
        for name in ("台北市", "臺北市", "台北"):
            with self.subTest(name=name):
                result = await mcp.call_tool("find_assistive_device_centres", {"county": name})
                self.assertFalse(result.is_error)
                data = result.structured_content
                self.assertEqual(data["county"], "臺北市")
                self.assertEqual(data["centres"][0]["name"], "臺北市西區輔具中心")
                self.assertEqual(data["centres"][0]["phones"][0]["dial"], "tel:+886225237902")
                self.assertEqual(data["checked_on"], "2026/10/23")
                self.assertEqual(data["page_url"], "https://tingpal.tw/guide/form-9#issuer-title")

    def test_missing_county_lists_available_counties(self):
        data = tools.find_assistive_device_centres()
        self.assertIn("臺中市", data["counties"])
        self.assertIn("新竹市", data["counties"])
        self.assertIn("新竹縣", data["counties"])

    def test_ambiguous_county_requires_a_city_or_county(self):
        data = tools.find_assistive_device_centres(county="新竹")
        self.assertEqual(data["status"], "needs_more_info")
        self.assertEqual(data["counties"], ["新竹市", "新竹縣"])
        self.assertEqual(data["centres"], [])

    def test_unknown_county_lists_available_counties(self):
        data = tools.find_assistive_device_centres(county="不存在")
        self.assertEqual(data["status"], "invalid_input")
        self.assertIn("臺北市", data["counties"])

    def test_extension_is_displayed_but_not_part_of_dial_link(self):
        data = tools.find_assistive_device_centres(county="基隆市")
        phone = data["centres"][0]["phones"][0]
        self.assertEqual(phone["display"], "(02)2469-6966 轉 211")
        self.assertEqual(phone["dial"], "tel:+886224696966")


@patch.dict(os.environ, {"SITE_URL": ""})
class AssessmentHospitalToolTests(SimpleTestCase):
    async def test_tool_filters_by_county_and_hospital_name(self):
        result = await mcp.call_tool(
            "find_assessment_hospitals", {"county": "台北", "keyword": "台灣大學"}
        )
        self.assertFalse(result.is_error)
        data = result.structured_content
        self.assertEqual(data["county"], "臺北市")
        self.assertEqual(data["version"], "1150717")
        self.assertEqual(data["count"], 2)
        self.assertIn({"county": "臺北市", "name": "國立臺灣大學醫學院附設醫院"}, data["hospitals"])
        self.assertEqual(data["page_url"], "https://tingpal.tw/guide/assessment#hospitals-title")

    def test_browse_and_search_without_county(self):
        listing = tools.find_assessment_hospitals()
        self.assertIn("臺中市", listing["counties"])
        self.assertEqual(listing["version"], "1150717")
        self.assertEqual(
            tools.find_assessment_hospitals(county="新竹")["counties"], ["新竹市", "新竹縣"]
        )
        county_only = tools.find_assessment_hospitals(county="台北")
        self.assertEqual({row["county"] for row in county_only["hospitals"]}, {"臺北市"})
        data = tools.find_assessment_hospitals(keyword="臺北榮民總醫院")
        self.assertEqual(data["count"], 5)
        self.assertIn({"county": "臺北市", "name": "臺北榮民總醫院"}, data["hospitals"])
        self.assertEqual(tools.find_assessment_hospitals(keyword="沒有這間醫院")["count"], 0)


@patch.dict(os.environ, {"SITE_URL": ""})
class HearingFAQToolTests(SimpleTestCase):
    async def test_tool_matches_existing_faq_and_expands_inline_links(self):
        result = await mcp.call_tool("search_hearing_faq", {"query": "去哪裡做聽力檢查"})
        self.assertFalse(result.is_error)
        data = result.structured_content
        self.assertTrue(data["matched"])
        self.assertEqual(data["code"], "where-to-get-a-hearing-test")
        self.assertIn("可以到醫院或診所掛耳鼻喉科", data["answer"])
        self.assertIn("https://tingpal.tw/audiograms/new", data["answer"])
        self.assertNotIn("<", data["answer"])
        self.assertEqual(data["checked_on"], "2026/11/14")
        self.assertFalse(data["referral"])

    def test_lists_topic_and_looks_up_code(self):
        data = tools.search_hearing_faq(topic="hearing-aids")
        self.assertIn("brands-and-shops", [faq["code"] for faq in data["faqs"]])
        self.assertEqual({faq["topic"] for faq in data["faqs"]}, {"hearing-aids"})
        data = tools.search_hearing_faq(code="my-results")
        self.assertTrue(data["referral"])
        self.assertEqual(data["page_url"], "https://tingpal.tw/qa/my-results")
        self.assertEqual(data["sources"][0]["url"], "https://tingpal.tw/privacy#diagnosis-title")

    def test_no_match_returns_urgent_reminder_and_index(self):
        data = tools.search_hearing_faq(query="今天早餐吃吐司")
        self.assertFalse(data["matched"])
        self.assertNotIn("answer", data)
        self.assertIn("請盡快到耳鼻喉科就醫", data["urgent"]["summary"])
        self.assertIn("my-results", [faq["code"] for faq in data["faqs"]])

    def test_urgent_match_is_not_lost_when_filtering_by_topic(self):
        data = tools.search_hearing_faq(query="突然聽不到", topic="hearing-aids")
        self.assertEqual(data["code"], "sudden-hearing-loss")


@patch.dict(os.environ, {"SITE_URL": ""})
class AudiogramToolTests(SimpleTestCase):
    async def call_audiogram(self, source, points, **arguments):
        result = await mcp.call_tool(
            "interpret_audiogram", {"source": source, "points": points, **arguments}
        )
        self.assertFalse(result.is_error)
        return result.structured_content

    def air_points(self, right, left):
        return [
            {"ear": ear, "frequency": frequency, "db": db}
            for ear, db in (("right", right), ("left", left))
            for frequency in (500, 1000, 2000, 4000)
        ]

    async def test_clinical_interpretation_preserves_zero_and_checks_assessment(self):
        bone = [
            {"ear": "left", "conduction": "bone", "frequency": frequency, "db": 50}
            for frequency in (500, 1000, 2000, 4000)
        ]
        data = await self.call_audiogram("clinical", self.air_points(0, 55) + bone)
        self.assertEqual(data["ears"]["right"]["pta"], 0)
        self.assertEqual(data["ears"]["right"]["degree"], "正常")
        self.assertEqual(data["ears"]["right"]["type"], "正常")
        self.assertEqual(data["ears"]["left"]["pta"], 55)
        self.assertEqual(data["ears"]["left"]["degree"], "中度")
        self.assertEqual(data["ears"]["left"]["type"], "感音神經性")
        self.assertEqual(data["disability_assessment"]["ratio"], 7.5)
        self.assertEqual(data["disability_assessment"]["status"], "not_reached")
        self.assertEqual(data["fitting_advice"], "recommend")
        self.assertEqual(data["speech_banana"]["checked_on"], "2026/11/06")
        self.assertEqual(
            data["speech_banana"]["source"],
            {"title": "財團法人雅文兒童聽語文教基金會〈聽力圖和語言香蕉區〉"},
        )
        self.assertEqual(data["speech_banana"]["right"][1]["status"], "heard")
        self.assertEqual(data["speech_banana"]["left"][1]["status"], "hard")

    async def test_self_test_accepts_one_db_steps_and_skips_assessment(self):
        with patch("screening.audiogram.assessment_estimate") as assess:
            data = await self.call_audiogram("self_test", self.air_points(-19, 55))
        assess.assert_not_called()
        self.assertEqual(data["ears"]["right"]["pta"], -19)
        self.assertFalse(data["disability_assessment"]["available"])
        self.assertIn("自我測試", data["disability_assessment"]["reason"])
        self.assertNotIn("ratio", data["disability_assessment"])

    async def test_mild_fitting_depends_on_life_impact_and_wearing_status(self):
        points = self.air_points(30, 35)
        data = await self.call_audiogram("clinical", points)
        self.assertEqual(data["fitting_advice"], "questionnaire-first")
        data = await self.call_audiogram("clinical", points, life_impact_level="normal")
        self.assertEqual(data["fitting_advice"], "track")
        data = await self.call_audiogram("clinical", points, life_impact_level="mild_to_moderate")
        self.assertEqual(data["fitting_advice"], "recommend")
        data = await self.call_audiogram("clinical", points, wearing_hearing_aid=True)
        self.assertIsNone(data["fitting_advice"])
        self.assertTrue(data["readable_for_aid_wearer"])
        data = await self.call_audiogram("clinical", points[:3], wearing_hearing_aid=True)
        self.assertFalse(data["readable_for_aid_wearer"])

    async def test_no_response_and_insufficient_data(self):
        points = self.air_points(0, 30)
        points[0].update(db=120, no_response=True)
        data = await self.call_audiogram("clinical", points)
        self.assertTrue(data["ears"]["right"]["no_response"])
        self.assertTrue(data["disability_assessment"]["no_response"])
        self.assertEqual(data["disability_assessment"]["status"], "uncertain")
        self.assertIn("實際聽力可能更差", data["summary"])
        data = await self.call_audiogram("clinical", points[:3])
        self.assertIsNone(data["ears"]["right"]["pta"])
        self.assertIsNone(data["ears"]["right"]["degree"])
        self.assertFalse(data["disability_assessment"]["available"])
        self.assertEqual(data["disability_assessment"]["status"], "insufficient")

    async def test_invalid_points_are_rejected(self):
        point = {"ear": "right", "frequency": 500, "db": 10}
        cases = (
            [],
            [point, point],
            [{**point, "db": -15}],
            [{**point, "db": 11}],
            [{**point, "frequency": 125}],
            [{**point, "no_response": True}],
            [{**point, "conduction": "bone", "db": 85}],
        )
        for points in cases:
            with self.subTest(points=points):
                data = await self.call_audiogram("clinical", points)
                self.assertEqual(data["status"], "invalid_input")


@patch.dict(os.environ, {"SITE_URL": ""})
class SubsidyEstimateToolTests(SimpleTestCase):
    def test_empty_inputs_asks_certificate_first(self):
        result = tools.estimate_hearing_aid_subsidy()
        self.assertEqual(result["status"], "needs_more_info")
        self.assertEqual(result["next_question"]["field"], "certificate")
        self.assertEqual(result["next_question"]["label"], "有聽覺機能的身心障礙證明嗎？")
        self.assertEqual(
            [c["value"] for c in result["next_question"]["choices"]],
            ["has", "planning", "none"],
        )
        self.assertEqual(result["page_url"], "https://tingpal.tw/guide/subsidy")

    def test_partial_inputs_returns_next_question(self):
        result = tools.estimate_hearing_aid_subsidy(certificate="has")
        self.assertEqual(result["status"], "needs_more_info")
        self.assertEqual(result["next_question"]["field"], "progress")

    def test_full_inputs_returns_amount_next_step_and_full_links(self):
        result = tools.estimate_hearing_aid_subsidy(
            certificate="has",
            progress="no_form",
            grade="mid",
            ears="both",
            household="general",
        )
        self.assertEqual(result["status"], "result")
        self.assertEqual(result["max_amount"], 10000)
        self.assertEqual(result["amount_words"], "10,000 元")
        self.assertFalse(result["each_aid"])
        self.assertEqual(result["next_step"]["title"], "找聽力師做九號表")
        self.assertEqual(
            result["next_step"]["link"]["url"],
            "https://tingpal.tw/guide/form-9#issuer-title",
        )
        self.assertTrue(
            any("先拿核定公文再買" in r["words"] for r in result["reminders"]),
            result["reminders"],
        )
        self.assertEqual(result["amount_note"], subsidy_estimate.AMOUNT_NOTE)
        self.assertEqual(result["young_note"], subsidy_estimate.YOUNG_NOTE)
        self.assertEqual(result["checked_on"], subsidy_estimate.CHECKED_ON.strftime("%Y/%m/%d"))
        self.assertIn("law.moj.gov.tw", result["sources"][0]["url"])
        self.assertIn("10,000 元", result["summary"])
        self.assertIn("https://tingpal.tw/guide/subsidy", result["summary"])

    def test_advanced_mild_at_65_applies_cap(self):
        result = tools.estimate_hearing_aid_subsidy(
            certificate="has",
            progress="notice",
            grade="advanced",
            ears="both",
            household="general",
            mild_at_65="yes",
        )
        self.assertEqual(result["status"], "result")
        self.assertEqual(result["max_amount"], 10000)
        self.assertTrue(any("二十五號表" in r["words"] for r in result["reminders"]))

    def test_without_certificate_low_income_elder(self):
        result = tools.estimate_hearing_aid_subsidy(certificate="none", elder="yes")
        self.assertEqual(result["status"], "result")
        self.assertEqual(result["max_amount"], 5500)
        self.assertEqual(result["amount_words"], "每只 5,500 元")
        self.assertTrue(result["each_aid"])
        self.assertEqual(result["next_step"]["title"], "先向縣市政府申請")

    def test_without_certificate_non_elder_has_no_amount(self):
        result = tools.estimate_hearing_aid_subsidy(certificate="none", elder="no")
        self.assertEqual(result["status"], "result")
        self.assertIsNone(result["max_amount"])
        self.assertIsNone(result["amount_words"])
        self.assertEqual(result["next_step"]["title"], "直接預約聽力師試戴")

    def test_invalid_choice_returns_invalid_input(self):
        for choice in ("unknown", ""):
            with self.subTest(choice=choice):
                result = tools.estimate_hearing_aid_subsidy(certificate=choice)
                self.assertEqual(result["status"], "invalid_input")
                self.assertEqual(
                    [c["value"] for c in result["errors"]["certificate"]["allowed"]],
                    ["has", "planning", "none"],
                )

    def test_site_url_env_var_overrides_default_and_strips_trailing_slash(self):
        with patch.dict(os.environ, {"SITE_URL": "https://example.tw/"}):
            result = tools.estimate_hearing_aid_subsidy()
        self.assertEqual(result["page_url"], "https://example.tw/guide/subsidy")
