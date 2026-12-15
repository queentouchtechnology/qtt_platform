"""
Short invitation codes people can read out and type, from an alphabet without look-alikes (no 0/O, 1/I/L): 8
characters shown as K7M2-QX9P, or 6 (K7M2QX) where the site's product asks for it so every code people type is six
long (QuizMaster Plus, 15 Dec 2026: sign-in codes and class codes are six). Both lengths are accepted. Pure — tested
in tests/test_invitation_code.py.

31^6 ≈ 890 million, 31^8 ≈ 850 billion codes; a code works once, expires in days, and accept_invitation and the
join preview are rate-limited, so guessing one isn't practical.
The older 48-character tokens keep working (looks_like_code tells them apart).
"""

import secrets

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
LENGTH = 8
LENGTHS = (6, 8)


def new_code(length: int = LENGTH) -> str:
	"""Stored form: 6 or 8 characters, no dash."""
	if length not in LENGTHS:
		length = LENGTH
	return "".join(secrets.choice(ALPHABET) for _ in range(length))


def normalize(text: str | None) -> str:
	"""What someone typed or pasted → stored form: case, spaces and dashes don't matter."""
	return "".join(ch for ch in (text or "").upper() if ch.isalnum())


def looks_like_code(text: str | None) -> bool:
	n = normalize(text)
	return len(n) in LENGTHS and all(ch in ALPHABET for ch in n)


def display(code: str | None) -> str:
	"""K7M2QX9P → K7M2-QX9P; a six-character code as it is, like the other six-character codes (anything else
	unchanged)."""
	n = normalize(code)
	if len(n) == 8:
		return f"{n[:4]}-{n[4:]}"
	return n if len(n) == 6 else (code or "")
