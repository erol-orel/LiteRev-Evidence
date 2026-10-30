"""Prompt-cache tokens in the LLM usage table

Claude, which the owner can switch the chat roles to from the admin panel since 29 October
2026, bills the part of a prompt it read from its prompt cache at a tenth of the input price
(a twentieth for Claude Opus 5.5) and the part it wrote there at 1.25 times. `prompt_tokens`
stays the whole prompt, as OpenAI counts it; the two new columns are the parts of it read from
and written to the cache, so that a day's spend is priced at the rates the provider bills
(llm_usage.cost_usd). 0 for every row before them and for every OpenAI call.

The boot DDL adds the same columns (llm_usage.DDL): either path leaves the same table.

Revision ID: d4b8e2f6a1c3
Revises: c9e4a1b7d2f8
"""
from typing import Sequence, Union

from alembic import op

revision: str = "d4b8e2f6a1c3"
down_revision: Union[str, Sequence[str], None] = "c9e4a1b7d2f8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE IF EXISTS llm_usage ADD COLUMN IF NOT EXISTS cache_read_tokens INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE IF EXISTS llm_usage ADD COLUMN IF NOT EXISTS cache_write_tokens INTEGER NOT NULL DEFAULT 0")


def downgrade() -> None:
    op.execute("ALTER TABLE IF EXISTS llm_usage DROP COLUMN IF EXISTS cache_write_tokens")
    op.execute("ALTER TABLE IF EXISTS llm_usage DROP COLUMN IF EXISTS cache_read_tokens")
