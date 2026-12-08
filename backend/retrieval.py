"""Build clause-sized search units and select relevant contract passages."""

import re


HEADING = re.compile(r"^\s*(?:第[一二三四五六七八九十百千万零〇\d]+条|\d+(?:\.\d+)*[.、]|(?:付款|交付|验收|保密|违约责任|争议解决|合同期限|合同标的)\s*[:：])")
WORDS = re.compile(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]+")


def clause_sections(passages: list[dict]) -> list[list[dict]]:
    sections: list[list[dict]] = []
    for passage in passages:
        if (not sections or HEADING.match(passage["text"])
                or len(sections[-1]) >= 4
                or sum(len(p["text"]) for p in sections[-1]) >= 1400):
            sections.append([])
        sections[-1].append(passage)
    return sections


def clause_query(section: list[dict]) -> str:
    return "\n".join(p["text"] for p in section)[:1600]


def _terms(text: str) -> set[str]:
    terms = set()
    for word in WORDS.findall(text.lower()):
        if re.fullmatch(r"[\u4e00-\u9fff]+", word):
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
            if len(word) == 1:
                terms.add(word)
        else:
            terms.add(word)
    return terms


def lexical_overlap(query: str, text: str) -> int:
    return len(_terms(query) & _terms(text))


def relevant_passages(passages: list[dict], question: str, max_sections: int = 8,
                      max_chars: int = 12000) -> list[dict]:
    """Search the complete contract, retaining original passage IDs for citations."""
    sections = clause_sections(passages)
    query_terms = _terms(question)
    scored = []
    for ordinal, section in enumerate(sections):
        overlap = query_terms & _terms("\n".join(p["text"] for p in section))
        scored.append((len(overlap), ordinal, section))
    scored.sort(key=lambda row: (-row[0], row[1]))
    chosen = []
    size = 0
    for _, _, section in scored[:max_sections]:
        section_size = sum(len(p["text"]) for p in section)
        if chosen and size + section_size > max_chars:
            continue
        chosen.append(section)
        size += section_size
    # Present excerpts in contract order, even though selection uses relevance.
    order = {p["id"]: i for i, p in enumerate(passages)}
    return sorted((p for section in chosen for p in section), key=lambda p: order[p["id"]])
