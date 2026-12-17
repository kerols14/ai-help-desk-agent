"""
Knowledge base search.

Each article in knowledge-base/ is a Markdown file with a small header (title, category,
keywords). Articles are split into sections ("## Paper jam", "## Printer shows as offline"...)
so the agent can hand the user the exact steps that fit, not the whole article.

Search uses BM25, the ranking formula behind many search engines. It needs no AI model
and no internet connection, which is why the agent can run without an API key.
"""
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "so", "to", "of", "in", "on", "at", "by", "for", "from",
    "with", "without", "into", "onto", "my", "me", "i", "im", "i'm", "we", "our", "you", "your", "it", "its",
    "it's", "is", "are", "was", "were", "be", "been", "being", "am", "do", "does", "did", "doing", "have",
    "has", "had", "having", "this", "that", "these", "those", "there", "here", "can", "could", "would",
    "should", "will", "just", "very", "really", "please", "thanks", "thank", "hi", "hello", "hey", "help",
    "need", "want", "get", "got", "some", "any", "all", "again", "also", "still", "not", "no", "yes", "ok",
    "okay", "when", "what", "why", "how", "who", "which", "while", "after", "before", "about", "as", "up",
    "out", "over", "under", "keep", "keeps", "kept", "since", "every", "each", "one", "two", "now",
    "today", "tomorrow", "morning", "anymore", "says", "said", "say", "saying", "shows", "showing",
}

# Different words people use for the same thing. Both sides are reduced to one word.
SYNONYMS = {
    "wifi": "wifi", "wi-fi": "wifi", "wireless": "wifi",
    "pc": "computer", "laptop": "computer", "desktop": "computer", "workstation": "computer",
    "login": "signin", "logon": "signin", "log": "signin", "sign": "signin", "signin": "signin",
    "2fa": "mfa", "two-factor": "mfa", "authenticator": "mfa", "multi-factor": "mfa",
    "e-mail": "email", "mail": "email", "outlook": "email",
    "pw": "password", "passcode": "password",
    "screen": "monitor", "display": "monitor",
    "getting": "receiving", "arriving": "receiving", "arrived": "receiving", "coming": "receiving",
    "jammed": "jam", "frozen": "freeze", "freezing": "freeze",
    "crashing": "crash", "crashes": "crash", "crashed": "crash",
}


def stem(word):
    """A tiny stemmer: 'printers' -> 'printer', 'dropping' -> 'dropp'. Good enough for matching."""
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def tokenize(text):
    words = re.findall(r"[a-z0-9][a-z0-9'\-]*", text.lower())
    out = []
    for w in words:
        w = w.strip("'-")
        if not w or w in STOPWORDS:
            continue
        w = SYNONYMS.get(w, w)
        out.append(stem(w))
    return out


@dataclass
class Section:
    article: "Article"
    heading: str
    body: str                      # Markdown of just this section
    tokens: list = field(default_factory=list)


@dataclass
class Article:
    slug: str
    title: str
    category: str
    keywords: list
    body: str                      # full Markdown, without the header block
    sections: list = field(default_factory=list)


@dataclass
class SearchResult:
    article: Article
    section: Section
    score: float
    matched_terms: list

    def to_dict(self):
        return {
            "slug": self.article.slug,
            "title": self.article.title,
            "category": self.article.category,
            "section": self.section.heading,
            "steps": self.section.body,
            "score": round(self.score, 2),
            "matched_terms": self.matched_terms,
        }


def parse_article(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    meta = {}
    m = re.match(r"^---\n(.*?)\n---\n", text, flags=re.S)
    if m:
        for line in m.group(1).splitlines():
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()
        text = text[m.end():]
    slug = os.path.splitext(os.path.basename(path))[0]
    article = Article(
        slug=slug,
        title=meta.get("title", slug),
        category=meta.get("category", ""),
        keywords=[k.strip().lower() for k in meta.get("keywords", "").split(",") if k.strip()],
        body=text.strip(),
    )
    # Split on "## " headings. The intro (before the first heading) is not a section of its own.
    parts = re.split(r"^## (.+)$", text, flags=re.M)
    for i in range(1, len(parts), 2):
        article.sections.append(Section(article, parts[i].strip(), parts[i + 1].strip()))
    if not article.sections:
        article.sections.append(Section(article, article.title, text.strip()))
    return article


class KnowledgeBase:
    # BM25 settings (the usual defaults).
    K1 = 1.4
    B = 0.75

    def __init__(self, folder):
        self.articles = [parse_article(os.path.join(folder, name))
                         for name in sorted(os.listdir(folder)) if name.endswith(".md")]
        self.by_slug = {a.slug: a for a in self.articles}
        self.sections = [s for a in self.articles for s in a.sections]
        for s in self.sections:
            # The article title and keywords are repeated into every section, so a section
            # called "Low toner warning" still knows it is about printers.
            a = s.article
            s.tokens = (tokenize(s.heading) * 2 + tokenize(a.title) * 2
                        + tokenize(" ".join(a.keywords)) + tokenize(s.body))
        self.avg_len = sum(len(s.tokens) for s in self.sections) / max(len(self.sections), 1)
        df = Counter()
        for s in self.sections:
            df.update(set(s.tokens))
        n = len(self.sections)
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def _bm25(self, query_tokens, section):
        counts = Counter(section.tokens)
        length_norm = 1 - self.B + self.B * len(section.tokens) / self.avg_len
        score, matched = 0.0, []
        for t in set(query_tokens):
            tf = counts.get(t, 0)
            if tf:
                score += self.idf[t] * tf * (self.K1 + 1) / (tf + self.K1 * length_norm)
                matched.append(t)
        return score, matched

    def search(self, query, limit=3, category=None):
        """Best sections for a question, at most one per article. `category` gives a small boost."""
        q = tokenize(query)
        if not q:
            return []
        q_lower = query.lower()
        best = {}
        for s in self.sections:
            score, matched = self._bm25(q, s)
            if not score:
                continue
            # Whole keyword phrases ("paper jam", "network path not found") are strong signals.
            score += sum(1.5 for k in s.article.keywords if " " in k and k in q_lower)
            if category and s.article.category == category:
                score *= 1.25
            slug = s.article.slug
            if slug not in best or score > best[slug].score:
                best[slug] = SearchResult(s.article, s, score, sorted(matched))
        return sorted(best.values(), key=lambda r: r.score, reverse=True)[:limit]

    # Below this score a match is too weak to suggest as a fix.
    GOOD_MATCH = 4.0
