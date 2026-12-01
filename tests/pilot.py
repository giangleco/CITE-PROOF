"""Cấu hình tối thiểu để `Settings(env="pilot")` khởi động được (validator pilot, Q-03)."""

from typing import Any

PILOT_REQUIRED: dict[str, Any] = {
    "llm_provider_name": "FPT AI Factory",
    "llm_provider_policy_url": "https://fptcloud.com/privacy-policy",
    "domain": "citeproof.example.org",
    "postgres_password": "s3cret-db-password",
}
