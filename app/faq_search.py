import math
import re
from typing import Any, Dict, List, Set

from app.data_store import DataStore

STOPWORDS: Set[str] = {
    "a", "about", "after", "all", "an", "and", "any", "are", "as", "at",
    "be", "been", "being", "but", "by", "can", "could", "did", "do", "does",
    "doing", "each", "for", "from", "get", "gets", "got", "had", "has", "have",
    "he", "her", "his", "how", "i", "if", "in", "into", "is", "it", "its",
    "many", "may", "me", "more", "most", "much", "must", "my", "next", "no",
    "not", "of", "off", "on", "one", "or", "our", "out", "per", "she",
    "should", "so", "some", "still", "such", "than", "that", "the", "their",
    "them", "then", "there", "these", "they", "this", "those", "through",
    "to", "too", "up", "us", "very", "was", "we", "were", "what", "when",
    "where", "which", "who", "why", "will", "with", "without", "would", "you",
    "your",
}

SYNONYMS: Dict[str, str] = {
    "programme": "program",
    "programmes": "program",
    "programs": "program",
    "sessions": "session",
    "mentors": "mentor",
    "coaches": "coach",
    "parents": "parent",
    "students": "student",
    "kids": "sibling",
    "child": "sibling",
    "children": "sibling",
    "workshops": "workshop",
    "payments": "payment",
    "pay": "payment",
    "paid": "payment",
    "paying": "payment",
    "instalments": "instalment",
    "installment": "instalment",
    "installments": "instalment",
    "refunds": "refund",
    "rescheduling": "reschedule",
    "rescheduled": "reschedule",
    "reschedules": "reschedule",
    "postpone": "reschedule",
    "move": "reschedule",
    "moving": "reschedule",
    "apps": "app",
    "applications": "application",
    "universities": "university",
    "college": "university",
    "colleges": "university",
    "escalations": "escalation",
    "escalate": "escalation",
    "hours": "hour",
    "minutes": "minute",
    "weeks": "week",
    "days": "day",
    "months": "month",
    "discounts": "discount",
    "siblings": "sibling",
    "reports": "report",
    "certificates": "certificate",
    "holiday": "break",
    "holidays": "break",
    "vacation": "break",
    "breaks": "break",
    "pausing": "pause",
    "paused": "pause",
    "freeze": "pause",
    "missing": "miss",
    "missed": "miss",
    "misses": "miss",
    "absent": "miss",
    "private": "privacy",
    "protected": "protect",
    "protection": "protect",
    "data": "data",
    "contacting": "contact",
    "reach": "contact",
    "message": "contact",
    "messaging": "contact",
    "sla": "sla",
    "turnaround": "sla",
    "changing": "change",
    "switch": "change",
    "tracked": "track",
    "tracking": "track",
    "renew": "renewal",
}

GENERIC_DOMAIN_TOKENS: Set[str] = {
    "alcovia", "program", "student", "session", "coach", "mentor",
}


def _normalize_token(tok: str) -> str:
    if tok in SYNONYMS:
        return SYNONYMS[tok]
    if len(tok) > 4 and tok.endswith("ies"):
        tok = tok[:-3] + "y"
    elif len(tok) > 4 and tok.endswith("s") and not tok.endswith("ss"):
        tok = tok[:-1]
    return SYNONYMS.get(tok, tok)


def tokenize(text: str) -> List[str]:
    raw_tokens = re.findall(r"[a-z0-9]+", text.lower())
    out: List[str] = []
    for raw in raw_tokens:
        if raw in STOPWORDS:
            continue
        norm = _normalize_token(raw)
        if norm in STOPWORDS or len(norm) <= 1:
            continue
        out.append(norm)
    return out


def search_faqs_for_role(store: DataStore, query: str, role: str) -> List[Dict[str, Any]]:
    """Return FAQ entries relevant to query, respecting role audience and refusing low-confidence guesses."""
    visible_faqs = [
        faq
        for faq in store.faqs
        if role == "coach" or faq.get("audience") == "all"
    ]
    if not visible_faqs:
        return []

    q_norm_str = " ".join(re.findall(r"[a-z0-9]+", query.lower()))
    q_tokens = tokenize(query)
    if not q_tokens:
        return []

    q_token_set = set(q_tokens)
    specific_q_tokens = q_token_set - GENERIC_DOMAIN_TOKENS

    # Compute IDF across visible FAQs.
    doc_freq: Dict[str, int] = {}
    faq_tokens_list: List[Dict[str, Set[str]]] = []
    n_docs = len(visible_faqs)
    for faq in visible_faqs:
        qt = set(tokenize(faq["question"]))
        at = set(tokenize(faq["answer"]))
        ct = set(tokenize(faq.get("category", "")))
        all_t = qt | at | ct
        for t in all_t:
            doc_freq[t] = doc_freq.get(t, 0) + 1
        faq_tokens_list.append({"q": qt, "a": at, "c": ct, "all": all_t})

    def idf(token: str) -> float:
        df = doc_freq.get(token, 0)
        base = math.log((n_docs + 1.0) / (df + 1.0)) + 1.0
        if token in GENERIC_DOMAIN_TOKENS:
            return base * 0.35
        return base

    scored: List[tuple] = []
    for faq, toks in zip(visible_faqs, faq_tokens_list):
        matched_q = q_token_set & toks["q"]
        matched_a = q_token_set & toks["a"]
        matched_all = q_token_set & toks["all"]

        if not matched_all:
            continue

        # Must match at least one non-generic token OR >=2 question tokens (for e.g. "mentor session").
        matched_specific = matched_all - GENERIC_DOMAIN_TOKENS
        if not matched_specific and len(matched_q) < 2:
            continue

        # Require a question token match or a strong specific match in the answer (at least 2 specific
        # answer tokens, or 1 specific answer token when the query itself only has 1 specific token).
        if not matched_q:
            if len(matched_specific) < 2 and len(specific_q_tokens) > 1:
                continue
            if len(matched_a - GENERIC_DOMAIN_TOKENS) == 0:
                continue

        # Guard against partial-modifier mismatch on multi-word queries when key words are missing
        # (e.g. "retention discount" should not fall back to "sibling discount").
        query_idf_sum = sum(idf(t) for t in q_token_set)
        matched_idf_sum = sum(idf(t) for t in matched_all)
        coverage = matched_idf_sum / query_idf_sum if query_idf_sum > 0 else 0.0

        if len(q_token_set) >= 2 and coverage < 0.55:
            continue

        # Weighted score: question matches weigh more than answer matches; phrase match gets a boost.
        score = (
            sum(idf(t) * 2.5 for t in matched_q)
            + sum(idf(t) * 1.1 for t in (matched_a - matched_q))
            + sum(idf(t) * 0.5 for t in (toks["c"] & q_token_set - matched_q - matched_a))
        )
        score *= (0.5 + 0.5 * coverage)

        faq_q_norm = " ".join(re.findall(r"[a-z0-9]+", faq["question"].lower()))
        if q_norm_str == faq_q_norm:
            score += 20.0
        elif q_norm_str in faq_q_norm or faq_q_norm in q_norm_str:
            score += 5.0

        if score < 2.2:
            continue

        scored.append((score, faq["updated_at"], faq))

    if not scored:
        return []

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    top_score = scored[0][0]
    filtered = [item for item in scored if item[0] >= top_score * 0.45]

    return [
        {
            "faq_id": item[2]["faq_id"],
            "question": item[2]["question"],
            "answer": item[2]["answer"],
            "updated_at": item[2]["updated_at"],
        }
        for item in filtered[:5]
    ]
