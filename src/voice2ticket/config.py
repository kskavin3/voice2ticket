"""Environment-backed application settings."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class JiraSettings:
    base_url: str
    email: str
    api_token: str
    project_key: str = "FIELD"

    @classmethod
    def from_environment(cls) -> "JiraSettings":
        values = {
            "base_url": os.getenv("JIRA_BASE_URL", ""),
            "email": os.getenv("JIRA_EMAIL", ""),
            "api_token": os.getenv("JIRA_API_TOKEN", ""),
            "project_key": os.getenv("JIRA_PROJECT_KEY", "FIELD"),
        }
        missing = [
            env_name
            for field_name, env_name in (
                ("base_url", "JIRA_BASE_URL"),
                ("email", "JIRA_EMAIL"),
                ("api_token", "JIRA_API_TOKEN"),
            )
            if not values[field_name]
        ]
        if missing:
            raise RuntimeError(f"Missing required settings: {', '.join(missing)}")
        return cls(**values)

