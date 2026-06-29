from __future__ import annotations

from datetime import date
from typing import Any


TASK_STATUSES = ["Open", "In Progress", "Backlog Review", "Done"]
TASK_PRIORITIES = ["High", "Medium", "Low"]
TASK_AREAS = ["Auth", "Mobile", "Backend", "Frontend", "Data", "Ops", "General"]


def rich_text(content: str) -> list[dict[str, Any]]:
    return [{"type": "text", "text": {"content": content[:2000]}}]


def heading_2(content: str) -> dict[str, Any]:
    return {"object": "block", "type": "heading_2", "heading_2": {"rich_text": rich_text(content)}}


def paragraph(content: str) -> dict[str, Any]:
    return {"object": "block", "type": "paragraph", "paragraph": {"rich_text": rich_text(content)}}


def bulleted_item(content: str) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "bulleted_list_item",
        "bulleted_list_item": {"rich_text": rich_text(content)},
    }


def title_property(content: str) -> dict[str, Any]:
    return {"title": rich_text(content)}


def rich_text_property(content: str) -> dict[str, Any]:
    return {"rich_text": rich_text(content)}


def select_property(name: str | None) -> dict[str, Any]:
    return {"select": {"name": name}} if name else {"select": None}


def date_property(value: date | str | None) -> dict[str, Any]:
    if value is None:
        return {"date": None}
    return {"date": {"start": value.isoformat() if isinstance(value, date) else value}}


def people_property(user_ids: list[str] | None = None) -> dict[str, Any]:
    return {"people": [{"object": "user", "id": user_id} for user_id in user_ids or []]}


def engineering_task_schema() -> dict[str, Any]:
    return {
        "Name": {"title": {}},
        "Status": {
            "select": {
                "options": [
                    {"name": "Open", "color": "blue"},
                    {"name": "In Progress", "color": "yellow"},
                    {"name": "Backlog Review", "color": "orange"},
                    {"name": "Done", "color": "green"},
                ]
            }
        },
        "Priority": {
            "select": {
                "options": [
                    {"name": "High", "color": "red"},
                    {"name": "Medium", "color": "yellow"},
                    {"name": "Low", "color": "gray"},
                ]
            }
        },
        "Owner": {"people": {}},
        "Due": {"date": {}},
        "Area": {
            "select": {
                "options": [
                    {"name": "Auth", "color": "purple"},
                    {"name": "Mobile", "color": "blue"},
                    {"name": "Backend", "color": "green"},
                    {"name": "Frontend", "color": "pink"},
                    {"name": "Data", "color": "brown"},
                    {"name": "Ops", "color": "orange"},
                    {"name": "General", "color": "gray"},
                ]
            }
        },
        "Summary": {"rich_text": {}},
        "Agent Notes": {"rich_text": {}},
    }


def create_database_payload(parent_page_id: str, title: str) -> dict[str, Any]:
    return {
        "parent": {"type": "page_id", "page_id": parent_page_id},
        "title": rich_text(title),
        "is_inline": True,
        "initial_data_source": {"properties": engineering_task_schema()},
    }


def create_page_under_page_payload(
    parent_page_id: str, title: str, children: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "parent": {"type": "page_id", "page_id": parent_page_id},
        "properties": {"title": title_property(title)},
    }
    if children:
        body["children"] = children
    return body


def create_task_payload(data_source_id: str, task: dict[str, Any]) -> dict[str, Any]:
    status = task.get("status") or "Open"
    priority = task.get("priority") or "Medium"
    area = task.get("area") or "General"
    summary = task.get("summary") or task.get("name") or "Created by agent"
    properties: dict[str, Any] = {
        "Name": title_property(task["name"]),
        "Status": select_property(status),
        "Priority": select_property(priority),
        "Owner": people_property(task.get("owner_ids")),
        "Area": select_property(area),
        "Summary": rich_text_property(summary),
        "Agent Notes": rich_text_property(
            task.get("agent_notes") or "Created by Watermelon Notion Agent."
        ),
    }
    if task.get("due"):
        properties["Due"] = date_property(task["due"])
    return {
        "parent": {"type": "data_source_id", "data_source_id": data_source_id},
        "properties": properties,
        "children": [
            heading_2("Context"),
            paragraph(summary),
            heading_2("Agent decision"),
            paragraph(task.get("agent_notes") or "Created from a natural-language instruction."),
        ],
    }


def unowned_open_filter() -> dict[str, Any]:
    return {
        "and": [
            {"property": "Owner", "people": {"is_empty": True}},
            {"property": "Status", "select": {"does_not_equal": "Done"}},
        ]
    }


def low_priority_active_filter() -> dict[str, Any]:
    return {
        "and": [
            {"property": "Priority", "select": {"equals": "Low"}},
            {"property": "Status", "select": {"does_not_equal": "Done"}},
        ]
    }


def update_task_payload(properties: dict[str, Any]) -> dict[str, Any]:
    return {"properties": properties}


def triage_report_blocks(
    grouped: dict[str, dict[str, list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = [
        paragraph("Generated by Watermelon Notion Agent from live Notion task data."),
    ]
    if not grouped:
        blocks.append(paragraph("No matching unowned open tasks found."))
        return blocks
    for priority, areas in grouped.items():
        blocks.append(heading_2(f"{priority} priority"))
        for area, tasks in areas.items():
            blocks.append(paragraph(f"{area}: {len(tasks)} task(s)"))
            for task in tasks:
                title = task.get("title") or task.get("id")
                url = task.get("url")
                suffix = f" - {url}" if url else ""
                blocks.append(bulleted_item(f"{title}{suffix}"))
    return blocks
