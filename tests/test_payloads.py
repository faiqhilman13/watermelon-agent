from __future__ import annotations

from watermelon_notion_agent import payloads


def test_create_database_payload_uses_initial_data_source() -> None:
    body = payloads.create_database_payload("parent-page", "Engineering Tasks")

    assert body["parent"] == {"type": "page_id", "page_id": "parent-page"}
    assert "initial_data_source" in body
    assert body["initial_data_source"]["properties"]["Name"] == {"title": {}}
    assert body["initial_data_source"]["properties"]["Owner"] == {"people": {}}


def test_create_task_payload_parents_page_to_data_source() -> None:
    body = payloads.create_task_payload(
        "data-source",
        {
            "name": "Fix login timeout",
            "priority": "High",
            "area": "Auth",
            "summary": "Timeout affects mobile users.",
        },
    )

    assert body["parent"] == {"type": "data_source_id", "data_source_id": "data-source"}
    assert body["properties"]["Name"]["title"][0]["text"]["content"] == "Fix login timeout"
    assert body["properties"]["Priority"]["select"]["name"] == "High"
    assert body["properties"]["Area"]["select"]["name"] == "Auth"
    assert body["children"][0]["type"] == "heading_2"
