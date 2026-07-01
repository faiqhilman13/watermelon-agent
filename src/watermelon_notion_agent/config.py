from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, Field


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseModel):
    notion_token: str | None = None
    notion_parent_page_id: str | None = None
    notion_version: str = "2026-03-11"
    notion_api_base: str = "https://api.notion.com/v1"
    memory_db_path: Path = Field(
        default_factory=lambda: PROJECT_ROOT / "data" / "agent_memory.sqlite3"
    )
    reports_dir: Path = Field(default_factory=lambda: PROJECT_ROOT / "reports")
    llm_provider: str = "deepseek"
    llm_model: str | None = None
    deepseek_api_key: str | None = None
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    openrouter_api_key: str | None = None
    synthesis_max_attempts: int = 3
    agent_max_steps: int = 12

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "Settings":
        load_dotenv(env_file or PROJECT_ROOT / ".env")
        return cls(
            notion_token=os.getenv("NOTION_TOKEN"),
            notion_parent_page_id=os.getenv("NOTION_PARENT_PAGE_ID"),
            notion_version=os.getenv("NOTION_VERSION", "2026-03-11"),
            notion_api_base=os.getenv("NOTION_API_BASE", "https://api.notion.com/v1"),
            memory_db_path=Path(
                os.getenv("AGENT_DB_PATH", str(PROJECT_ROOT / "data" / "agent_memory.sqlite3"))
            ),
            reports_dir=Path(os.getenv("REPORTS_DIR", str(PROJECT_ROOT / "reports"))),
            llm_provider=os.getenv("LLM_PROVIDER", "deepseek"),
            llm_model=os.getenv("LLM_MODEL"),
            deepseek_api_key=os.getenv("DEEPSEEK_API_KEY"),
            openai_api_key=os.getenv("OPENAI_API_KEY"),
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY"),
            openrouter_api_key=os.getenv("OPENROUTER_API_KEY"),
            synthesis_max_attempts=int(os.getenv("SYNTHESIS_MAX_ATTEMPTS", "3")),
            agent_max_steps=int(os.getenv("AGENT_MAX_STEPS", "12")),
        )

    def require_notion(self) -> None:
        missing = []
        if not self.notion_token:
            missing.append("NOTION_TOKEN")
        if not self.notion_parent_page_id:
            missing.append("NOTION_PARENT_PAGE_ID")
        if missing:
            joined = ", ".join(missing)
            raise RuntimeError(f"Missing required Notion environment variable(s): {joined}")
