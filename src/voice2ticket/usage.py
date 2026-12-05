"""Session usage from Gemini's per-response metadata."""

from dataclasses import dataclass, field


@dataclass
class VisitUsage:
    responses: list[dict] = field(default_factory=list)
    total_tokens: int = 0
    estimated_usd: float | None = None

    def record(self, data: dict, priced: bool) -> None:
        previous = self.estimated_usd
        self.responses.append(data)
        self.total_tokens += data.get("total_token_count", 0)
        self.estimated_usd = None
        if not priced or (len(self.responses) > 1 and previous is None):
            return
        # Standard non-global Gemini 3.8 Live USD per million tokens.
        rates = {"prompt": {"TEXT": .75, "AUDIO": 3}, "response": {"TEXT": 4.5, "AUDIO": 12}}
        thoughts = data.get("thoughts_token_count", 0)
        cost = thoughts * rates["response"]["TEXT"]
        accounted = thoughts
        for direction, prices in rates.items():
            for entry in data.get(f"{direction}_tokens_details", []):
                if entry.get("modality") not in prices:
                    return
                count = entry["token_count"]
                accounted += count
                cost += count * prices[entry["modality"]]
        if accounted == data.get("total_token_count"):
            self.estimated_usd = (previous or 0) + cost / 1_000_000

    def totals(self) -> dict:
        return {"total_token_count": self.total_tokens, "estimated_usd": self.estimated_usd}
