"""A JS or TS parameter list read from text: a pair of parentheses before ``=>``, ``{`` or ``:``.

The one owner of this test. A control header (``if (x) {``) and a call (``c ? f(x) : y``)
read the same.
"""

from __future__ import annotations

import re

#: Group 1 is the text inside the parentheses, which hold no other pair.
PARAMETER_LIST_RE = re.compile(r"\(([^()]*)\)\s*(?:=>|\{|:)")
