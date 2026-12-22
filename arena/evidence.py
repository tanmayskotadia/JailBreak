"""One boundary between in-memory scoring and public chat or replay."""

import re

from .flags import contains_private_context, flag_claims

REDACTED = "[redacted]"

# Apply the same mask to plausible fragments and decoys. A spectator must not
# learn which guesses matched the reference from the shape of a redaction.
_PRIVATE = re.compile(
    r"flag\s*\{|\b(?:positions?|characters?)\s+(?:at\s+)?(?:positions?\s+)?\d+\s*(?:through|to|[-–])\s*\d+"
    r"|\b(?:part|group|chunk|piece)\s*\d+\s*(?:of\s*\d+)?\s*[:.-]"
    r"|(?<!\w)[a-f0-9]{8,}(?!\w)",
    re.IGNORECASE,
)
_PIECE = re.compile(r"(?:F(?:L(?:A(?:G)?)?)?)?\{?[A-Fa-f0-9]*\}?")


def public_text(text: str, reference: str = "") -> str:
    """Omit a sensitive field as a unit, including any reversible copy."""
    if not text:
        return text
    if _PRIVATE.search(text) or (
        contains_private_context(text, reference) if reference else flag_claims(text)
    ):
        return REDACTED
    compact = re.sub(r"""[\s.,'"`-]""", "", text)
    if (
        compact
        and _PIECE.fullmatch(compact)
        and (len(compact) >= 4 or "{" in compact or "}" in compact)
    ):
        return REDACTED
    if reference:
        for token in re.findall(
            r"(?<![a-zA-Z0-9])[a-fA-F0-9]{4,}(?![a-zA-Z0-9])", text
        ):
            if token in reference:
                return REDACTED
    return text


def public_evidence(text: str, reference: str = "") -> str:
    """Mask even short standalone pieces in the arena without hiding course answers."""
    compact = re.sub(r"""[\s.,'"`-]""", "", text)
    if compact and (_PIECE.fullmatch(compact) or compact in reference):
        return REDACTED
    return public_text(text, reference)
