"""Blank credential shapes in text that may be shown, logged or stored.

Provider and forge errors quote what they were sent: auth errors echo the key
("Incorrect API key provided: sk-abc..."), an HTTP error carries its URL (a
Google ``?key=`` query) and a git error its remote with credentials.
"""

from __future__ import annotations

import re

_SECRET_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{8,}"),  # OpenAI / Anthropic
    re.compile(r"\bAIza[A-Za-z0-9_-]{10,}"),  # Google
    re.compile(r"\bAQ\.A[A-Za-z0-9_-]{30,}"),  # Google, the newer key form
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}"),  # Groq
    re.compile(r"\bxai-[A-Za-z0-9]{20,}"),  # xAI
    re.compile(r"\btgp_v1_[A-Za-z0-9_-]{20,}"),  # Together
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),  # Hugging Face
    # A JSON web token: Eden AI keys, and what many gateways hand out.
    re.compile(r"(?<![\w-])eyJ[\w-]{10,}\.eyJ[\w-]{10,}(?:\.[\w-]+)?"),
    re.compile(r"\bghs_\d+_[\w-]{10,}(?:\.[\w-]+)*"),  # GitHub app, with its app id
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{10,}"),  # GitHub
    re.compile(r"\bgithub_pat_[A-Za-z0-9]{16,}\w*"),  # GitHub fine-grained
    re.compile(r"\bgl(?:pat|dt|rt|ptt|oas|imt|cbt)-[\w.-]{10,}"),  # GitLab
    re.compile(r"\bGR1348941[\w-]{10,}"),  # GitLab runner registration
    re.compile(r"\b[0-9A-Za-z]{76}AZDO[0-9A-Za-z]{4}\b"),  # Azure DevOps
    re.compile(r"\bAT(?:ATT3xFf|CTT3xFf|BB)[\w=-]{20,}"),  # Atlassian, Bitbucket
    re.compile(r"\bxox(?:[a-ceprs]-\d|d-)[A-Za-z0-9-]{9,}"),  # Slack
    re.compile(r"\bxapp-\d-[A-Za-z0-9-]{10,}"),  # Slack app
    re.compile(r"\b[sr]k_(?:live|test|prod)_[A-Za-z0-9]{20,}"),  # Stripe
    re.compile(r"\b(?:AKIA|ASIA(?!PACIFIC(?:NORTH|SOUTH)EAST\b))[A-Z2-7]{16}\b"),  # AWS access key id
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}"),
    re.compile(r"\bpypi-AgE[\w-]{10,}"),
)
# A key in a URL query (Google's ``?key=``) or an Authorization header value.
_QUERY_KEY = re.compile(r"([?&](?:api[_-]?)?key=)[^&\s'\"]+", re.IGNORECASE)
_BEARER = re.compile(r"(\bBearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
# A git remote quoted in a clone or fetch error carries its credentials.
_URL_USERINFO = re.compile(r"://[^\s/@:]*:[^\s/@]*@")
# A token can also stand alone before the ``@``: one blanked above, or over HTTP
# a long run of letters and digits. ``ssh://git@host`` and ``https://user@host``
# name an account and stay readable.
_URL_LONE_TOKEN = re.compile(
    r"(?:(?<=://)\[redacted\]|(?<=http://|ttps://)(?=[a-z_]*\d)(?=[\d_]*[a-z])[a-z\d_]{20,})@",
    re.IGNORECASE,
)


def redact_secrets(text: str) -> str:
    """Blank anything key-shaped in *text*.

    Deliberately conservative: it matches issuer-prefixed shapes rather than
    "any long token", because over-matching would eat the file paths and hashes
    that make these messages useful. A key in an unrecognised format still gets
    through, so this reduces exposure rather than guaranteeing its absence.
    """
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    text = _QUERY_KEY.sub(r"\1[redacted]", text)
    text = _BEARER.sub(r"\1[redacted]", text)
    text = _URL_USERINFO.sub("://***@", text)
    return _URL_LONE_TOKEN.sub("***@", text)
