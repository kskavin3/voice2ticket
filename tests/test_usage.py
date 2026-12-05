import unittest

from voice2ticket.usage import VisitUsage


class UsageTests(unittest.TestCase):
    def test_totals_include_thinking_and_repeated_turns(self):
        usage = VisitUsage()
        sample = {"total_token_count": 932, "thoughts_token_count": 41,
                  "prompt_tokens_details": [{"modality": "TEXT", "token_count": 758}],
                  "response_tokens_details": [{"modality": "TEXT", "token_count": 19},
                                              {"modality": "AUDIO", "token_count": 114}]}
        for _ in range(2):
            usage.record(sample, True)
        self.assertEqual(usage.total_tokens, 1864)
        self.assertAlmostEqual(usage.estimated_usd, 2 * (758 * .75 + 60 * 4.5 + 114 * 12) / 1_000_000)
        usage.record({"total_token_count": 20}, True)
        self.assertIsNone(usage.estimated_usd)
        usage.record(sample, True)
        self.assertIsNone(usage.estimated_usd)
