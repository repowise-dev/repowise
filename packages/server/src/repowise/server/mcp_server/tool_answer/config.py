"""Tuning constants and prompt templates for get_answer.

All of get_answer's knobs live here so the retrieval / synthesis / confidence
modules read like policy applied to data. None are repo-specific: they are
properties of BM25-style retrieval with a coverage re-ranker.
"""

from __future__ import annotations

import logging
import os

from repowise.server.mcp_server._query_terms import STOPWORDS

_log = logging.getLogger("repowise.mcp.answer")

# Top hits enriched with WikiSymbol context. Enriching every hit bloats the
# cached prompt prefix on multi-turn sessions; the agent usually cites top-1.
_ENRICH_TOP_N_HITS = 2
# Symbols per enriched file: more for the top hit, where the answer usually lives.
_MAX_SYMBOLS_TOP_HIT = 10
_MAX_SYMBOLS_PER_HIT = 4

# Symbols whose name matches a question identifier are promoted, get a longer
# docstring and a source excerpt, so the LLM sees the body and not just a stub.
_MATCHED_SYMBOL_DOC_CHARS = 400
_MATCHED_SYMBOL_SOURCE_LINES = 40

# Which symbols survive the per-file cap: scored against the question's content
# terms (name > signature > docstring) so a large file's relevant symbol is
# reachable. Changes which symbols fill the budget, not how many. With no signal
# every score is 0 and the sort falls back to `start_line`.
_RELEVANCE_NAME_WEIGHT = 3
_RELEVANCE_SIG_WEIGHT = 2
_RELEVANCE_DOC_WEIGHT = 1
# Score the docstring's opening prose only, so a long one can't out-score a
# precise name on word count alone.
_RELEVANCE_DOC_CHARS = 400
# The top few relevance-scored symbols get a body excerpt even without an
# identifier match, so prose questions see code. Bounded: this adds prompt text.
_RELEVANT_EXCERPT_MAX_SYMBOLS = 2
# A listed constant spanning up to this many lines is shown whole: its stored
# signature is the first line only, which for a table or tuple holds no value.
_WHOLE_CONSTANT_MAX_LINES = 20

# Question-named symbol bodies inlined in `symbol_bodies`, which saves the
# get_symbol follow-up. Bounded so the body block can't dominate the cached prefix.
_INLINE_BODY_MAX_SYMBOLS = 2
# Line cap for an inlined body. Larger than the synthesis excerpt because a
# docstring-heavy definition would otherwise truncate before its logic; bodies
# past the cap carry a continuation token.
_INLINE_BODY_MAX_LINES = 120

# `candidates[].defines`: the definitions each ranked file contains, so a named
# file is not a Grep the agent has to run. Names and line numbers only; the goal
# is substance per served path, not more chars. The budget is spent in rank
# order so the best file is always described, and the per-candidate cap stops a
# large module from consuming it before the second candidate.
_DEFINES_PER_CANDIDATE = 6
_DEFINES_CHAR_BUDGET = 1500
# Matches _CANDIDATE_LIMIT: querying beyond what `candidates` can emit is wasted.
_DEFINES_MAX_FILES = 20

# The top few matched symbols are read at the inline-body depth so synthesis
# reasons over the same body the response serves, instead of hedging on a
# 40-line cut. Bounded so a class-name flood can't balloon the prompt.
_SYNTH_FULL_SOURCE_LINES = _INLINE_BODY_MAX_LINES
_SYNTH_FULL_BODY_MAX_SYMBOLS = 2

# Kinds that wrap other definitions. Longer than _MATCHED_SYMBOL_SOURCE_LINES,
# one is a file's worth of code, not a body: it gets none.
_CONTAINER_KINDS = frozenset({"module", "namespace", "package"})

# Implementation bodies behind the pages synthesis reads (tool_answer.grounding):
# the symbol a flow page or spotlight is about, and the definition of a
# declaration a header hit shows, the question-named definition of a file hit
# the hydrator did not enrich. Prompt-only, read at _SYNTH_FULL_SOURCE_LINES;
# the char budget holds the prompt's growth near 2k tokens.
_GROUNDING_MAX_BODIES = 3
_GROUNDING_CHAR_BUDGET = 8000
# Room for the other definitions of the shown files that share words with the
# question, about 2.5k tokens. On 78 questions of seven repositories the
# deciding function was shown in 43 without it, 64 at 5,000 characters, 70 at
# 10,000 and 71 at 20,000.
_RELATED_CHAR_BUDGET = 10_000
# Bounds the live-file checks when a file is full of one-line definitions.
_RELATED_MAX_BODIES = 25

# Answer-by-union: when a question names a symbol with N>=2 undisambiguated defs,
# inline the union of their bodies rather than a pointer list that triggers a
# drill-down. Bodies render greedily under this budget; the rest are listed
# file:line. The first def always renders even if it alone exceeds the budget.
_HOMONYM_UNION_CHAR_BUDGET = 12000
_HOMONYM_UNION_BODY_MAX_LINES = 120
# Ceiling on defs a *prose* question may union. A few defs are parallel
# implementations of one concept; many are a generic method on unrelated classes
# (`to_dict`), and unioning them buries the question, so prose falls through to
# synthesis. A bare-name lookup still unions at any count. The gap between the two
# cases is wide, so this is not tuned to an exact count.
_HOMONYM_UNION_PROSE_DEF_CEILING = 6

# Exact-identifier trust. On a prose question, a definition named by the
# question but outside these top retrieved files must earn its anchor: its
# location shares a word with the question, or the identifier is specific.
_ANCHOR_TOPICAL_FILES = 5
# An identifier written in more production files than this names a role many
# files share (a field, a parameter, a local), not one definition. Both the
# trust rule above and the literal leg below read it.
_SPECIFIC_TOKEN_MAX_FILES = 3
# Identifier-shaped words naming no indexed symbol (a string literal, a key, an
# environment variable) are scanned for in live source, and the definitions
# holding them anchored, up to the inline-body cap. Scans per question:
_LITERAL_SCAN_MAX_TOKENS = 3
# Lines served for such a word in files the index holds no symbol for.
_UNINDEXED_LINES_MAX = 3
# Definition kinds an exact question name may anchor.
_ANCHOR_KINDS = ("function", "method", "class", "interface")

# Data-shape grounding: "what fields does each entry in <blob> contain" is
# answered by mining the field set from source, precision-ordered:
#   * a documented {...} shape near the identifier (confidence high);
#   * consistent VAR.get("f") / VAR["f"] accesses on the bound value (medium).
# Every field is a token lifted verbatim from source, so no shape is invented;
# nothing is returned unless a shape is genuinely grounded.
# The file cap is generous because the documenting file need not sort first;
# non-test files are scanned first, so the cap mostly trims trailing tests.
_DATA_SHAPE_MAX_FILES = 30  # cap the identifier grep fan-out
_DATA_SHAPE_DOC_WINDOW = 6  # lines below an identifier mention to scan for a {...}
_DATA_SHAPE_ACCESS_WINDOW = 40  # lines below a binding to mine VAR key accesses
_DATA_SHAPE_MIN_FIELDS = 2  # never answer from a single-field shape (too weak to trust)
_DATA_SHAPE_MIN_IDENT_LEN = 6  # identifier must be specific, not a bare generic name
_DATA_SHAPE_GREP_TIMEOUT_S = 6.0

# The sentences a synthesis-less ``note`` is built from.
_NO_SYNTHESIS_NOTE = "Synthesis is unavailable; local retrieval and source evidence remain usable."
_RATIONALE_NOTE = (
    " code_rationale carries rationale comments mined from the candidate "
    "source — they may already answer the question."
)
_BODY_NOTE_TAIL = "answer from that rather than re-reading the file."
_CUT_BODY_NOTE_TAIL = "answer from that, and Read a body's continuation where it was cut."
_BODY_NOTE = (
    " symbol_bodies carries the live body of the symbol(s) you named, so " + _BODY_NOTE_TAIL
)

# Classes first: "what does X do" / "which class inherits Y" resolve at class level.
_KIND_PRIORITY = {"class": 0, "interface": 0, "function": 1, "method": 2}
# The first sentence is usually enough; trailing prose is cache-write cost.
_MAX_SYMBOL_DOC_CHARS = 120

# Dominance, lower tier: how far the top hit must outscore the runner-up, as a
# multiple, when neither score is strong enough for the absolute gap below.
# Dominance feeds the confidence grade, retrieval rating and ambiguity caveat;
# it no longer decides whether to synthesise.
_DOMINANCE_RATIO = 1.2
_COVERAGE_THRESHOLD = 0.66

# Dominance, upper tier: between two excellent scores a close ratio is expected
# (6.0 vs 5.4 is a clear win), so above the floor dominance is an absolute gap.
# ``is_dominant`` is the sole reader of all three knobs.
_DOMINANCE_ABS_SCORE_FLOOR = 3.0
_DOMINANCE_ABS_GAP = 0.5

# Agreement-aware dominance. RRF compresses scores, so a page both retrievers
# rank #1 barely outscores one they rank #2 and the ratio calls the most
# confident retrieval "non-dominant". When the retrievers independently put the
# same page at (or near) the top and the runner-up is weaker, that consensus
# counts as dominance. Agreement only lifts; the demotion gates still apply.
# Max 0-indexed rank of the top hit in EACH retriever (1 == "#1 or #2 in both").
_AGREEMENT_TOP_RANK_MAX = 1
# The same ceiling for the FTS+symbol pair a keyless index uses (it has no
# vector leg). Stricter on purpose: FTS and the symbol leg read overlapping text,
# so their agreement is nearer one lexical match counted twice than two
# independent retrievers, and the symbol leg is already priced at a third weight.
_SYMBOL_AGREEMENT_TOP_RANK_MAX = 0
# The runner-up must trail by at least this many ranks in at least one source.
_AGREEMENT_RANK_GAP = 1
# Agreement fires near a 1.0 ratio, so on its own it starts "high" only above
# this top score. Correct agreement highs on the answer gate scored 4.2 and
# above; a wrong one, whose excerpt stopped before the branch it described,
# scored 3.27.
_AGREEMENT_HIGH_SCORE_FLOOR = 4.0

# A keyless answer whose lead file sits below this many files of the unreranked
# hybrid retrieval grades "low". On 225 keyless questions over 11 repos, leads
# in the top 4 were right 38-60% of the time per rank, leads below it 17%, under
# the 27% the "low" tier already scored.
_LEAD_HYBRID_TOP_K = 4

# Phrases that mean the LLM declined to answer despite dominant retrieval.
# Before the answer names any code, a match downgrades confidence to "low" and
# drops the retrieval payload, since a consumer told to read the source gains
# nothing from it in the cache. After a grounded claim it is a caveat
# (_GAP_MARKERS below).
_HEDGE_MARKERS = (
    "do not contain",
    "does not contain",
    "is not contained",
    "are not contained",
    "do not include",
    "does not include",
    "not included in the",
    "can't enumerate",
    "cannot enumerate",
    "can't determine",
    "i can't",
    "i cannot",
    "not shown in",
    "not shown here",
    "material shown",
    "not visible in",
    "unable to determine",
    "not contain sufficient",
    "not contain enough",
    "is not covered",
    "not covered in the",
    "not covered by the",
    "you should inspect",
    "you should consult",
    "consult the source",
    "inspect the source",
    "cannot be determined",
    "cannot determine",
    "is not clear",
    "insufficient information",
    "not enough information",
    "without more context",
    "without additional context",
    "didn't surface",
    "did not surface",
    "was not surfaced",
    "was not found in",
)

# Phrases that admit part of what was asked is outside the evidence. Like a
# hedge, one before the answer names any code is a non-answer ("low"); after a
# grounded claim it is a caveat, held at "medium": "high" tells the agent not to
# re-read, which the answer itself disputes. The bare "is not included/shown"
# form is matched in confidence.py, where a following "in the checksum" marks
# it as a statement about the code instead; so is "truncated in the excerpts".
_GAP_MARKERS = (
    "not in the retrieved",
    "not in the excerpts",
    "not in the evidence",
    "outside the retrieved",
    "outside the excerpts",
    "not present in the provided",
    "not present in the retrieved",
    "not defined in the provided",
    "not defined in the retrieved",
    "not directly included",
    "not fully included",
    "not fully visible",
    "not fully shown",
    "cannot be definitively",
)

# Page content chars attached per top hit, for synthesis and the pointer payload.
# Enough for a page's opening section plus a code reference; much less stops
# mid-context and agents fall back to native exploration.
_GATED_EXCERPT_CHARS = 1500

# Chars of that excerpt held for the page's agent digest, which opens with the
# questions the page answers (median about 400 chars). Joined after a body that
# is almost always longer than the whole excerpt, it was cut off every time.
_DIGEST_SLOT_CHARS = 500

# How many hits the low-confidence payload hands back to the agent.
_GATED_RETURN_HITS = 3

# Top hits that get page content attached. All 5 retrieved hits reach synthesis,
# and a hit with no prose can only be answered from symbol names. This is the
# feature's cost knob; hits below the cut fall back to one-line summaries.
_PAGE_EXCERPT_HITS = 5

# Path-prefix domain heuristics: down-weight cross-domain hits so a backend
# question doesn't anchor on a same-vocabulary UI file (and vice versa). The
# penalty is multiplicative, to break ties rather than censor strong matches.
_UI_PATH_PREFIXES = (
    "packages/ui/",
    "packages/web/",
    "frontend/",
    "website/",
)
_BACKEND_PATH_PREFIXES = (
    "packages/server/",
    "packages/core/",
    "packages/cli/",
    "backend/",
    "modal_app/",
)
# Question tokens that flag a domain. Kept small; an ambiguous question (both
# lists hit, or neither) gets no penalty rather than a misclassification.
_UI_QUESTION_TOKENS = frozenset(
    {
        "ui",
        "frontend",
        "component",
        "react",
        "tsx",
        "jsx",
        "render",
        "css",
        "tailwind",
        "view",
        "dashboard",
        "button",
        "modal",
        "page",
        "browser",
        "client-side",
    }
)
_BACKEND_QUESTION_TOKENS = frozenset(
    {
        "backend",
        "server",
        "api",
        "endpoint",
        "route",
        "indexer",
        "ingest",
        "ingestion",
        "pipeline",
        "database",
        "db",
        "schema",
        "migration",
        "orchestrat",
        "mcp",
        "fastapi",
        "sqlalchemy",
        "subprocess",
        "worker",
        "cli",
        "command",
        "sql",
    }
)
# Strong enough to overtake a same-domain near-tie, weak enough that a dominant
# cross-domain hit survives.
_DOMAIN_PENALTY = 0.5

# Floor on the top-hit score for "high": below it a dominant answer rests on
# weak retrieval, so it grades "medium". Useful wiki hits routinely score >1.5.
_HIGH_CONFIDENCE_SCORE_FLOOR = 1.5

# Share of the question's words, weighted by rarity across the retrieved hits,
# the answering hit must mention before confidence may rest on it. Dominance
# only compares hits with each other, so an off-topic page beating a worse one
# still dominates. Chosen on one repo's questions, where it kept every top hit
# that answered and dropped most off-topic and wrong-file ones, then checked on
# repos in other languages.
_ANSWER_COVERAGE_FLOOR = 0.5

# Schema version stamped on every cached payload. Bump whenever the synthesised
# response shape or the meaning of a field (including `confidence` and `note`)
# changes: a cached row at a lower version is a miss and re-synthesises, since
# serving an old-shape row silently hides the change behind a cache hit.
# Degraded (no-provider / synthesis-failed) payloads are never cached, so changes
# confined to them need no bump; a needless bump costs every keyed install a
# round of provider spend.
# 18: rows carry ``candidate_files``, the ranked paths-only list.
# 19: rows carry ``_candidate_file_facts``; low answers serve slim best_guesses rows.
# 20: caller questions carry ``graph_callers`` and synthesise with them.
# 21: impact questions carry ``graph_neighbors``, the users of the lead file.
# 22: ``confidence`` also asks whether the top hit covers the question's words.
# 23: bodies include the function holding a literal the question writes, and an
#     exact name off the topic no longer anchors its definition; a question-named
#     body grounds the answer only when it carries what else was asked;
#     constructors fold into their class and a file the question rules out is
#     dropped.
# 24: an admission after a grounded claim is a caveat (medium), not a hedge; a
#     verified constant line the answer states earns high; a question name no
#     code defines or writes grades low.
# 25: a question name defined in several files holds a high answer at medium
#     unless the answer tells them apart; a name written as an owner
#     (``Client.get``) anchors its definition; candidate_files skips files only
#     the graph walk added.
# 26: a value set inside a function body anchors that function; each later
#     clause of a compound question adds its best file to the served hits.
# 27: hedge phrases match through markdown markup; agreement alone starts high
#     only above its own score floor; a scoped question's name nothing under
#     the scope writes grades low.
# 28: a stated value line earns high under the score floor and at any rank;
#     held-at-medium notes for the identifier gate and a weak dominant top.
# 29: a reply stopped at the token cap is retried once with a larger cap; an
#     answer whose text was cut off is held at medium.
# 30: an answer saying the code it describes was cut from its excerpts
#     ("not fully visible", "truncated in the retrieved") admits a gap.
# 31: a clause saying only that the excerpts carry no line numbers admits no
#     gap; a stated value line keeps high past an admitted gap, and past the
#     identifier gate when a top hit serves it.
# 32: the synthesis prompt asks for a gap only when it limits the answer to
#     the question, and for no remarks on missing line numbers.
# 33: each served body shows its line range, so answers cite lines; a prose
#     line citation is not an asserted value.
# 34: a scoped answer names no file outside its scope: hits, flow paths and
#     union definitions are filtered after every retrieval stage.
# 35: the generic "start from / verify against the top file" hints are no
#     longer stored; the projection writes one verify line naming path:line.
# 36: the synthesis prompt asks for 80-200 words instead of 150-400.
# 37: a closing caveat grades low only when the gap it admits is the question
#     (weighty unserved words, or an admission naming one), not one stray word.
# 38: retrieval fuses a name-document leg (each production file's path and
#     defined names), so cached citations and candidates rank differently.
# 39 (0.66): the prompt carries the functions of the found files that fit the
#     question and whole short constants, files added from the graph rank below
#     found ones, and confidence rules changed.
_ANSWER_SCHEMA_VERSION = 39

# Above this a whole-file Read costs more than the answer, so the low-confidence
# hint names a ranged Read or a skeleton instead.
_LARGE_FILE_BYTES = 40_000

# How many paths ``candidate_files`` serves: the knee of measured coverage
# gained per extra file, past which each path mostly costs precision. A high
# answer already names its files, so it keeps fewer.
_CANDIDATE_FILES_HIGH = 3
_CANDIDATE_FILES_MAX = 5
# The raw list is longer than either cap, so paths the citations already name
# can be removed without leaving the served list short.
_CANDIDATE_FILES_POOL = 10
# A path scoring under this share of the top hit is not served in
# candidate_files. Swept on 53 labelled candidates from 13 questions over four
# repositories: the lowest file worth opening scored 0.38 of the top, and three
# unrelated files scored under 0.2. Set below that lowest real file, not at it,
# since a dropped file costs the agent a search and a served one costs a path.
_CANDIDATE_FILES_SCORE_FLOOR = 0.3

# Backstop TTL for cache rows. Commit stamping is the primary freshness gate;
# this covers rows without a stamp (older rows, repos without git metadata).
_ANSWER_CACHE_TTL_DAYS = 14

# Intersection-retrieval connectives (case-insensitive whole-word). A question
# containing one is split on it, both sides are searched, and pages in BOTH
# result sets are boosted: the intersection is likelier the answer than either
# side's top. Grammar, not domain: it applies to any English code question.
_RELATIONAL_CONNECTIVES = (
    " between ",
    " from ",
    " across ",
    " through ",
    " with ",
    " and ",
    " versus ",
    " vs ",
)

# Term-coverage re-ranker: BM25 * (FLOOR + (1-FLOOR)*coverage), where coverage is
# the share of distinct query terms present in the hit. Single-concept questions
# are unaffected; on multi-constraint ones coverage is a tie-breaker, not a filter.
_COVERAGE_FLOOR = 0.5
# Shared with the prose-keyed symbol leg so the two lists cannot drift apart.
_STOPWORDS = STOPWORDS
# Line cap on a real signature recovered from disk; get_symbol has the rest.
_MAX_RICH_SIG_LINES = 4

# Synthesis sampling. Answers target 80-200 words, so for a non-reasoning model
# the token cap is headroom. A thinking model spends hidden reasoning from the
# same cap before the first answer token, so the cap leaves room for both.
# Providers bill the tokens produced, not the cap. Low temperature: the answer
# must track the excerpts, not embellish.
_SYNTHESIS_MAX_TOKENS_ENV = "REPOWISE_SYNTHESIS_MAX_TOKENS"
_SYNTHESIS_MAX_TOKENS_DEFAULT = 4096


def _synthesis_max_tokens(default: int = _SYNTHESIS_MAX_TOKENS_DEFAULT) -> int:
    """The synthesis token budget, from env or the hosted-model default.

    An unparseable or non-positive value warns and keeps the default instead
    of silently capping synthesis at 0.
    """
    raw = os.environ.get(_SYNTHESIS_MAX_TOKENS_ENV, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value <= 0:
        _log.warning("Ignoring unusable %s=%r", _SYNTHESIS_MAX_TOKENS_ENV, raw)
        return default
    return value


_SYNTHESIS_MAX_TOKENS = _synthesis_max_tokens()
_SYNTHESIS_TEMPERATURE = 0.2
# A reply stopped at the token cap is asked for once more with this many times
# the cap. Kept small so the retry stays inside common model output limits.
_SYNTHESIS_RETRY_TOKEN_FACTOR = 2

_SYSTEM_PROMPT = (
    "You are a code-aware retrieval assistant. You are given a developer "
    "question plus excerpts from a project wiki — file summaries, symbol "
    "signatures with docstrings, and (for symbols whose name matches the "
    "question) the actual source body, and under 'implementation' the code "
    "a page or declaration describes. Answer thoroughly and concretely, "
    "citing source files by relative path inline like (path/to/file.py) "
    "and line numbers when you have them. Prefer a structured answer "
    "(headings / bullets / short code block citing the symbol) over a "
    "paragraph when the question asks about mechanism or architecture. "
    "Aim for 80–200 words — enough to cover the asked aspects without "
    "padding. If a [question-match] symbol's source body or an "
    "implementation body is provided, you have enough material to answer "
    "— ground in that body. Only "
    "hedge about having enough material (say 'inspect the source' / "
    "'the excerpts do not contain…') when there is genuinely no relevant "
    "signature, docstring, or source body in the excerpts. Never assert "
    "exhaustiveness: state what the retrieved excerpts show, not that "
    "they are the complete set of sites. Unattributed exclusivity "
    "language ('entirely', 'the sole', 'the only place', 'depends only on') "
    "is not justified from a top-k slice — omit it unless the retrieved "
    "material itself (an assertion, a type constraint, or an explicit "
    "comment) says so. Never invent file paths. Do not remark on what the "
    "excerpts leave out unless it limits the answer to this question: say "
    "nothing about missing line numbers or other excerpt metadata, and do "
    "not list bodies, call sites or details the question did not ask about. "
    "When a gap does limit the answer, name what is missing once."
)

_USER_TEMPLATE = """\
Question: {question}

Project wiki excerpts (top {n} retrieval hits):

{context}

Answer thoroughly (80–200 words). Cite file paths inline and line
numbers when the excerpt provides them; when it does not, say nothing
about line numbers. Mention a gap in the excerpts only when it limits
the answer to this question. Prefer a structured layout
(headings, bullets, short code block from the source body) on
mechanism / architecture questions. Only hedge about having enough
material if no signature, docstring, or source body in the excerpts is
relevant. Do not assert that what you were shown is the complete set
of sites; qualify causal claims when a symbol's body was truncated.
"""


# --- Feature flags -----------------------------------------------------------
# Every REPOWISE_ANSWER_* switch, read at call time so a test or eval arm can
# flip one between calls. Each is independently reversible so an A/B can switch
# one without the others.

# Default ON: synthesis runs for every retrieval and grading demotes confidence
# instead of abstaining. Falsey restores abstain-on-ambiguous.
_ALWAYS_SYNTHESIZE_ENV = "REPOWISE_ANSWER_ALWAYS_SYNTHESIZE"
# Retriever-agreement confidence lift (the FTS + vector pair).
_AGREEMENT_CONFIDENCE_ENV = "REPOWISE_ANSWER_AGREEMENT_CONFIDENCE"
# The keyless FTS + symbol pair. Its own flag so it can be reversed without
# switching off the FTS + vector half.
_SYMBOL_AGREEMENT_ENV = "REPOWISE_ANSWER_SYMBOL_AGREEMENT"
# Keep the exact_symbol union fast path from hijacking a "how does X work"
# question, whose answer often lives outside the named symbol's body.
_UNION_MECHANISM_DEFER_ENV = "REPOWISE_ANSWER_UNION_MECHANISM_DEFER"
# Require the answer's central mechanism symbol to be grounded in served source
# before a mechanism/how answer may be stamped high.
_CLAIM_SUPPORT_GATE_ENV = "REPOWISE_ANSWER_CLAIM_SUPPORT_GATE"
# Let the served body of the question-named symbol earn "high" on a
# non-dominant retrieval.
_EARN_HIGH_GROUNDING_ENV = "REPOWISE_ANSWER_EARN_HIGH_GROUNDING"
# Off by default: earning high from prose consistent with the material shown.
# This lift only fires over a weak retrieval (a strong dominant one is already
# high), and frame-term grounding shows the answer invented nothing, not that
# the material was the right material. The served-body lift above can show
# that (exact-name resolution, not ranking), which is why the two are split.
_EARN_HIGH_ON_WEAK_RETRIEVAL_ENV = "REPOWISE_ANSWER_EARN_HIGH_ON_WEAK_RETRIEVAL"

# Skip the answer cache (read and write). The cache keys on (repo, question), not
# flag state, so an A/B flipping the flags above would read the first arm's rows.
_DISABLE_CACHE_ENV = "REPOWISE_ANSWER_DISABLE_CACHE"

# Opt-in: strip re-read evidence from high-confidence answers, whose contract is
# "cite this, do not re-read". Only safe once high answers are reliable enough;
# otherwise the agent calls get_symbol and adds a round-trip.
_LEAN_HIGH_ENV = "REPOWISE_ANSWER_LEAN_HIGH"

# Re-read evidence stripped from a lean high answer. NOT stripped: answer,
# citations, confidence, retrieval_quality, fallback_targets, note, _meta.
_LEAN_HIGH_DROP_KEYS = ("symbol_bodies", "quotes", "flow_path", "best_guesses", "code_rationale")


def _flag_on(env_name: str) -> bool:
    """A REPOWISE_* feature flag: on by default, off for {0,false,no,off}."""
    return os.environ.get(env_name, "").strip().lower() not in {"0", "false", "no", "off"}


def _opt_in(env_name: str) -> bool:
    """A REPOWISE_* feature flag: off by default, on for {1,true,yes,on}."""
    return os.environ.get(env_name, "").strip().lower() in {"1", "true", "yes", "on"}


def _always_synthesize() -> bool:
    """Whether to always synthesize (default) or keep the legacy abstain gate."""
    return _flag_on(_ALWAYS_SYNTHESIZE_ENV)


def _agreement_confidence_enabled() -> bool:
    """Whether retriever-agreement lifts confidence (default) or pure ratio rules."""
    return _flag_on(_AGREEMENT_CONFIDENCE_ENV)


def _symbol_agreement_enabled() -> bool:
    """Whether a keyless index may read agreement from FTS + the symbol leg.

    Independently reversible from :func:`_agreement_confidence_enabled`.
    """
    return _flag_on(_SYMBOL_AGREEMENT_ENV)


def _cache_disabled() -> bool:
    return _opt_in(_DISABLE_CACHE_ENV)


def _lean_high() -> bool:
    return _opt_in(_LEAN_HIGH_ENV)
