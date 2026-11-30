"""Register Tingpal's public MCP tools."""

from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field, StrictBool

from screening.mcp_server import tools

mcp = MCPServer("Tingpal")


@mcp.tool(structured_output=True)
def estimate_hearing_aid_subsidy(
    *,
    certificate: str | None = None,
    progress: str | None = None,
    grade: str | None = None,
    ears: str | None = None,
    household: str | None = None,
    mild_at_65: str | None = None,
    elder: str | None = None,
) -> dict[str, Any]:
    """Estimate Taiwan hearing-aid subsidies. Omit unknown answers to get the next question."""
    return tools.estimate_hearing_aid_subsidy(
        certificate=certificate,
        progress=progress,
        grade=grade,
        ears=ears,
        household=household,
        mild_at_65=mild_at_65,
        elder=elder,
    )


@mcp.tool(structured_output=True)
def find_assistive_device_centres(*, county: str | None = None) -> dict[str, Any]:
    """Find Taiwan assistive device centres and phone numbers. Omit county to list choices."""
    return tools.find_assistive_device_centres(county=county)


@mcp.tool(structured_output=True)
def find_assessment_hospitals(
    *, county: str | None = None, keyword: str | None = None
) -> dict[str, Any]:
    """Find Taiwan hearing disability assessment hospitals by county or hospital name."""
    return tools.find_assessment_hospitals(county=county, keyword=keyword)


@mcp.tool(structured_output=True)
def search_hearing_faq(
    *,
    query: Annotated[str, Field(max_length=200)] | None = None,
    topic: str | None = None,
    code: str | None = None,
) -> dict[str, Any]:
    """Search Tingpal's published FAQ by question, topic or exact FAQ code."""
    return tools.search_hearing_faq(query=query, topic=topic, code=code)


@mcp.tool(structured_output=True)
def interpret_audiogram(
    *,
    source: Literal["clinical", "self_test"],
    points: Annotated[list[tools.AudiogramPoint], Field(max_length=24)],
    wearing_hearing_aid: StrictBool = False,
    life_impact_level: Literal["normal", "mild_to_moderate", "severe"] | None = None,
) -> dict[str, Any]:
    """Interpret audiogram points. Only clinical exams support disability assessment estimates."""
    return tools.interpret_audiogram(
        source=source,
        points=points,
        wearing_hearing_aid=wearing_hearing_aid,
        life_impact_level=life_impact_level,
    )
