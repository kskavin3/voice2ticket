"""Conservative multilingual recognition of spoken write approval."""

from __future__ import annotations

import re
import unicodedata


_NEGATIVE_MARKERS = {
    "no",
    "nope",
    "not",
    "wait",
    "illa",
    "vendam",
    "வேண்டாம்",
    "இல்லை",
    "beda",
    "ಬೇಡ",
    "ಇಲ್ಲ",
}

_APPROVAL_PHRASES = {
    # English
    "yes",
    "yes do it",
    "yes create it",
    "create it",
    "yes create the work order",
    "yes save it",
    "save it",
    "please save it",
    "let s save it",  # Punctuation normalization splits the contraction “let’s”.
    "let us save it",
    "i approve",
    "i approve the request",
    "i approve the report",
    "okay",
    "okay do it",
    "okay save it",
    "correct",
    "looks correct",
    # Common romanized Tamil / Kannada mixed with English
    "aama",
    "aama save pannu",
    "sari",
    "sari save pannu",
    "podu",
    "haudu",
    "haudu maadi",
    "sari maadi",
    "save maadi",
    # Native-script Tamil
    "ஆமாம்",
    "சரி",
    "சரி சேமி",
    # Native-script Kannada
    "ಹೌದು",
    "ಸರಿ",
    "ಹೌದು ಮಾಡಿ",
    "ಸರಿ ಮಾಡಿ",
    "ಹೌದು ಉಳಿಸಿ",
    "ஆம்",
    "ஆம் சேமிக்கவும்",
    # Hindi, Telugu and Malayalam, including common code-switched approvals.
    "हाँ", "हां", "जी हाँ", "जी हां", "हाँ सेव करो", "हाँ सेव कर दो",
    "हाँ सहेजें", "हाँ save करो", "haan", "haan save karo", "ji haan",
    "అవును", "అవును సేవ్ చేయండి", "సరే సేవ్ చేయండి", "అవును save చేయండి",
    "avunu", "avunu save cheyandi", "sare save cheyandi",
    "അതെ", "അതെ സേവ് ചെയ്യൂ", "അതെ സേവ് ചെയ്യുക", "അതെ save ചെയ്യൂ",
    "athe", "athe save cheyyu", "athe save cheyyuka",
}


def normalize_utterance(text: str) -> str:
    """Keep Indic vowels, viramas and other combining marks intact."""

    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = "".join(
        " " if unicodedata.category(char).startswith("P") else char
        for char in normalized
    )
    return " ".join(normalized.split())


def is_clear_approval(text: str) -> bool:
    """Return true only for a small allow-list of unambiguous approvals."""

    if "?" in unicodedata.normalize("NFKC", text):
        return False
    normalized = normalize_utterance(text)
    if not normalized:
        return False

    words = set(normalized.split())
    if words & _NEGATIVE_MARKERS:
        return False

    if normalized in _APPROVAL_PHRASES:
        return True
    if re.fullmatch(r"(?:(?:yes|ok|okay) )?i approve(?: (?:it|this|the request|the report|this report))?", normalized):
        return True
    return re.fullmatch(
        r"(?:(?:yes|okay|ok|go ahead and) )?(?:please )?"
        r"(?:save|submit) (?:it|this|the report|this report|the visit report)"
        r"(?: (?:to jira|now))?(?: please)?",
        normalized,
    ) is not None

