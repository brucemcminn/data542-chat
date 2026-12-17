"""Settings and limits. The limits are the ones in SPEC.md."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Price:
    """Dollars per million tokens, which is the same as millionths of a dollar per token."""

    input: float
    output: float
    cache_read: float

    def micros(self, usage) -> int:
        """The cost of one Claude call in millionths of a dollar, rounded up."""
        written = usage.cache_creation_input_tokens or 0
        read = usage.cache_read_input_tokens or 0
        cost = (
            usage.input_tokens * self.input
            + written * self.input * 1.25  # five-minute cache writes
            + read * self.cache_read
            + usage.output_tokens * self.output
        )
        return int(cost) + 1


# Checked December 16, 2026. Haiku 5.5 costs five times as much for prompts over 100,000
# tokens. The size limits below keep every prompt well under that.
PRICES = {
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_read=0.20),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_read=0.10),
    "claude-haiku-5-5": Price(input=0.10, output=0.50, cache_read=0.01),
}


@dataclass(frozen=True)
class Settings:
    enabled: bool = True
    model: str = "claude-opus-5-5"
    effort: str = "medium"
    table: str = "data542-chat"
    # Parameter Store name of the API key. Empty means the SDK finds its own credentials.
    key_parameter: str = ""
    mcp_url: str = "https://rgwz35wshk36t2ljeck6meil2u0kbjor.lambda-url.us-west-2.on.aws/mcp"
    origins: tuple[str, ...] = ("https://data542.com", "https://www.data542.com")
    in_lambda: bool = False

    # Money, in millionths of a dollar.
    daily_micros: int = 5_000_000
    # Seven days of spending that sends a warning email. It doesn't stop the chat.
    week_micros: int = 7_500_000
    # Set aside when a question starts and corrected when it ends. It stays counted if
    # the Lambda dies partway, so a crash can't hide spending.
    reserve_micros: int = 100_000
    # Once a question has cost this much, Claude must answer with what it has.
    question_micros: int = 200_000

    visitor_questions: int = 10
    question_chars: int = 500
    conversation_questions: int = 10
    data_calls: int = 6
    rows: int = 100
    # One wide row can be 1 MB, so rows alone don't limit what a result costs.
    result_chars: int = 20_000
    page_rows: int = 20
    max_tokens: int = 8_000  # room for a drawing
    question_seconds: float = 90
    # No new data calls after this, which leaves time to write the answer.
    data_seconds: float = 60
    keep_days: int = 30

    price: Price = field(init=False)

    def __post_init__(self):
        if self.model not in PRICES:
            raise ValueError(f"No price is listed for {self.model}. Add it to PRICES in config.py.")
        object.__setattr__(self, "price", PRICES[self.model])

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ
        values = {
            "enabled": env.get("CHAT_ENABLED", "true").strip().lower() == "true",
            "in_lambda": "AWS_LAMBDA_FUNCTION_NAME" in env,
        }
        for name, variable in {"model": "CHAT_MODEL", "effort": "CHAT_EFFORT", "table": "CHAT_TABLE",
                               "key_parameter": "CHAT_KEY_PARAMETER", "mcp_url": "CHAT_MCP_URL"}.items():
            if env.get(variable):
                values[name] = env[variable]
        if env.get("CHAT_ORIGINS"):
            values["origins"] = tuple(o.strip() for o in env["CHAT_ORIGINS"].split(","))
        return cls(**values)
