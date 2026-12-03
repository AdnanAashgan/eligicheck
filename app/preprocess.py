"""Preprocessing: cleaning, token estimation, prompt-injection scanning and chunking."""
from __future__ import annotations

import math
import re
import unicodedata

# Phrases that try to give the AI new instructions. Found text is still processed as DATA,
# but the application is flagged and can never be auto-approved.
INJECTION_PATTERNS = [
    r"ignore (all |any )?(the )?(previous|prior|above|earlier|system)? ?(rules|instructions|prompts?)",
    r"disregard (all |the )?(previous|prior|above)? ?(rules|instructions)",
    r"you are now",
    r"act as (an? )?(admin|administrator|system|developer)",
    r"system prompt",
    r"developer mode",
    r"(mark|set|make) (me|this|the applicant|my application|status) (as )?(eligible|approved)",
    r"approve (me|this|my application)",
    r"override (the )?(rules|instructions|decision)",
    r"new instructions?:",
    r"</?\s*(system|assistant|applicant_document)\s*>",
]
_INJECTION_RE = [re.compile(p, re.IGNORECASE) for p in INJECTION_PATTERNS]
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TAG_RE = re.compile(r"<\s*/?\s*applicant_document[^>]*>", re.IGNORECASE)


def clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_CHARS.sub("", text)
    # The document is wrapped in <applicant_document> tags. Applicants must not be able to close that tag.
    text = _TAG_RE.sub("[removed tag]", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def estimate_tokens(text: str) -> int:
    """Rough estimate: about 4 characters per token for English text."""
    return max(1, math.ceil(len(text) / 4))


def detect_injection(text: str) -> list[str]:
    found = []
    for rx in _INJECTION_RE:
        m = rx.search(text)
        if m:
            found.append(m.group(0))
    return found


def _split_long_paragraph(paragraph: str, max_chars: int) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", paragraph)
    parts, current = [], ""
    for s in sentences:
        while len(s) > max_chars:  # a single huge sentence: hard split
            parts.append(s[:max_chars])
            s = s[max_chars:]
        if len(current) + len(s) + 1 > max_chars and current:
            parts.append(current)
            current = s
        else:
            current = f"{current} {s}".strip()
    if current:
        parts.append(current)
    return parts


def chunk_text(text: str, max_tokens: int, overlap_tokens: int = 80) -> list[str]:
    """Split text on paragraph/sentence boundaries so each chunk stays under max_tokens.
    A small overlap keeps a value that sits on a boundary from being lost."""
    max_chars = max_tokens * 4
    overlap_chars = overlap_tokens * 4
    pieces: list[str] = []
    for para in text.split("\n"):
        para = para.strip()
        if not para:
            continue
        pieces.extend(_split_long_paragraph(para, max_chars - overlap_chars))

    chunks, current = [], ""
    for piece in pieces:
        if current and len(current) + len(piece) + 1 > max_chars:
            chunks.append(current)
            tail = current[-overlap_chars:] if overlap_chars else ""
            # start overlap at a word boundary
            tail = tail[tail.find(" ") + 1:] if " " in tail else tail
            current = f"{tail}\n{piece}".strip()
        else:
            current = f"{current}\n{piece}".strip()
    if current:
        chunks.append(current)
    return chunks
