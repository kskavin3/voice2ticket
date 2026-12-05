import unittest

from voice2ticket.approval import is_clear_approval


class ApprovalRecognitionTests(unittest.TestCase):
    def test_clear_multilingual_approval(self) -> None:
        utterances = [
            "yes",
            "Yes, I approve.",
            "Yes, I approve the report.",
            "I approve.",
            "I approve the request.",
            "Let's save it.",
            "Let’s save it.",
            "Okay, save it!",
            "aama",
            "sari save pannu",
            "ஆமாம்",
            "சரி",
            "haudu",
            "haudu maadi",
            "ಹೌದು",
            "ಸರಿ ಮಾಡಿ",
            "ஆம், சேமிக்கவும்!",
            "हाँ, सेव कर दो।",
            "haan save karo",
            "అవును, సేవ్ చేయండి.",
            "avunu save cheyandi",
            "അതെ, സേവ് ചെയ്യൂ!",
            "athe save cheyyu",
        ]
        for utterance in utterances:
            with self.subTest(utterance=utterance):
                self.assertTrue(is_clear_approval(utterance))

    def test_ambiguous_or_negative_utterance_is_rejected(self) -> None:
        utterances = [
            "",
            "not yet",
            "Yes, I approve if they pay.",
            "Yes, I approve?",
            "Let’s save it?",
            "Let’s save it, but change the parts first.",
            "Don't save it.",
            "I approve the request, but why can't you save it?",
            "okay, but wait",
            "illa",
            "sari illa",
            "beda",
            "ಹೌದು ಆದರೆ ಬೇಡ",
            "correct the hours",
            "हाँ लेकिन रुको",
            "हाँ?",
            "अभी नहीं",
            "అవును కానీ ఆగండి",
            "వద్దు",
            "അതെ പക്ഷേ വേണ്ട",
            "വേണ്ട",
        ]
        for utterance in utterances:
            with self.subTest(utterance=utterance):
                self.assertFalse(is_clear_approval(utterance))


if __name__ == "__main__":
    unittest.main()

