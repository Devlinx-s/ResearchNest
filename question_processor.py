"""
Question bank pipeline.

  PDFQuestionExtractor  – turns an exam-paper PDF into structured questions
                          (top-level numbers, (a)/(b) parts, (i)/(ii) sub-parts,
                          marks in [n] / (n marks), page-spanning questions).
  QuestionCategoriser   – assigns each question to a Unit/Topic of its subject.
  QuestionSelector      – picks questions that add up to the requested marks,
                          respecting the difficulty split and unit spread.
  QuestionExtractor     – façade used by routes.py (process, re-categorise,
                          select, generate PDF).
"""
import json
import os
import random
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import fitz  # PyMuPDF
from nltk.stem import PorterStemmer
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

try:
    import nltk
    _nltk_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'nltk_data')
    if _nltk_dir not in nltk.data.path:
        nltk.data.path.insert(0, _nltk_dir)
    from nltk.corpus import stopwords as _sw
    _STOPWORDS = set(_sw.words('english'))
except Exception:  # corpus missing / offline — fall back to a small list
    _STOPWORDS = set("""a an the and or but if of to in on at by for with from as is are was were be
        been being this that these those it its into than then there their them they you your
        which what when where who whom how why can could should would will may might must do does
        did done have has had not no yes so such each any all both other some more most""".split())

# Exam boiler-plate words that carry no subject meaning
_EXAM_WORDS = set("""question questions answer answers mark marks give state describe explain
    write show complete identify example examples following table using use used one two three
    four five six brief briefly short note notes discuss define list name suitable each part
    marks total figure diagram draw shown below above provided space words box""".split())

_STEMMER = PorterStemmer()


# ===========================================================================
# Data
# ===========================================================================
@dataclass
class ExtractedQuestion:
    question_number: str          # e.g. "2(b)(ii)"
    question_text: str            # self-contained: parent stem + part text
    page_number: int
    section: str = ''
    question_type: str = 'Short Answer'
    marks: int = 0                # 0 = not printed on the paper (estimated later)
    marks_estimated: bool = False
    has_formula: bool = False
    has_diagram: bool = False
    has_table: bool = False


@dataclass
class _Node:
    label: str                    # "2", "b", "ii"
    level: int                    # 0 = question, 1 = part, 2 = sub-part
    page: int
    lines: List[str] = field(default_factory=list)
    children: List['_Node'] = field(default_factory=list)
    marks: Optional[int] = None
    context: str = ''             # ancestor stems, captured when node starts
    closed: bool = False          # a marks token has been seen for this node


# ===========================================================================
# Extraction
# ===========================================================================
_ROMAN = ['i', 'ii', 'iii', 'iv', 'v', 'vi', 'vii', 'viii', 'ix', 'x']

_DOTS = re.compile(r'(?:[.…_]\s?){4,}')
_MARKS = re.compile(
    r'\[\s*(\d{1,2})\s*(?:marks?)?\s*\]'                 # [3]  [3 marks]
    r'|\(\s*(\d{1,2})\s*(?:marks?|m)\s*\)'               # (3 marks)  (3m)
    r'|\b(\d{1,2})\s*marks\s*$',                         # ... 10 marks
    re.IGNORECASE)
_TOP = re.compile(r'^(?:Q(?:uestion|n|\.)?\s*)?(\d{1,2})\*?(?:\s*[.):]\s*|\s+|$)(.*)$', re.IGNORECASE)
# a real question sentence has lowercase words (barcodes / reference codes don't)
_SENTENCE = re.compile(r'[A-Za-z]{2,}\W+.*[a-z]{3,}|[a-z]{3,}\W+.*[A-Za-z]{2,}')
_LETTER = re.compile(r'^\(([a-z])\)\s*(.*)$|^([a-z])[).]\s+(.*)$')
_ROMAN_RE = re.compile(r'^\((i{1,3}|iv|vi{0,3}|ix|x)\)\s*(.*)$|^(i{1,3}|iv|vi{0,3}|ix|x)[).]\s+(.*)$')
_SECTION = re.compile(r'^(?:SECTION|PART)\s+([A-Z]|[IVX]+|\d)\b[\s:–-]*(.*)$', re.IGNORECASE)

_BOILERPLATE = [re.compile(p, re.IGNORECASE) for p in [
    r'^©', r'^turn over$', r'^(please\s+)?do\s+not\s+write', r'^blank\s+page$',
    r'^\*[\s\w]*\*$', r'^(page\s+)?\d+\s+of\s+\d+$', r'^or$', r'^\[?turn over\]?$',
    r'^\(?p\.?t\.?o\.?\)?$', r'^continued', r'^this question continues', r'^[^\w(]$',
]]
# Lines that mean "no more questions from here on"
_STOP = [re.compile(p, re.IGNORECASE) for p in [
    r'^end of (the )?(question paper|questions|examination|paper)',
    r'^copyright information', r'^additional answer space',
    r'^if additional (answer )?space is required',
]]


class PDFQuestionExtractor:
    """Parse an exam paper into leaf questions with their parent context."""

    def __init__(self, pdf_path: str):
        self.pdf_path = pdf_path
        self.doc = fitz.open(pdf_path)
        self.total_pages = len(self.doc)
        self.progress_callback = None

    def set_progress_callback(self, cb):
        self.progress_callback = cb

    def _progress(self, page, msg):
        if self.progress_callback:
            self.progress_callback(page, self.total_pages, msg)

    def close(self):
        try:
            self.doc.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    def has_text_layer(self) -> bool:
        return any(len(p.get_text().strip()) > 50 for p in self.doc)

    def _lines(self):
        """Yield (page_no, cleaned_line, raw_line) for every useful line."""
        for idx, page in enumerate(self.doc):
            pno = idx + 1
            self._progress(idx, f"Reading page {pno}/{self.total_pages}…")
            raw_lines = page.get_text('text').split('\n')
            for li, raw in enumerate(raw_lines):
                raw = raw.strip()
                if not raw:
                    continue
                if any(p.search(raw) for p in _STOP):
                    return
                # page number printed at the top of the page
                if li < 3 and raw == str(pno):
                    continue
                if any(p.search(raw) for p in _BOILERPLATE):
                    continue
                had_dots = bool(_DOTS.search(raw))
                line = re.sub(r'\s+', ' ', _DOTS.sub(' ', raw)).strip()
                if not line:
                    continue
                # answer lines like "IPv4 ........" / "1 ........" → drop label
                if had_dots and len(line.split()) <= 2 and not _MARKS.search(line):
                    continue
                yield pno, line, raw

    # ------------------------------------------------------------------ #
    def extract_questions(self) -> List[ExtractedQuestion]:
        lines = list(self._lines())
        roots: List[_Node] = []
        state = {'section': '', 'section_restart': False}
        stack: List[_Node] = []          # current path: [question, part, subpart]
        sections: Dict[int, str] = {}

        def current():
            return stack[-1] if stack else None

        def ctx_for(level):
            parts = []
            for n in stack[:level]:
                t = ' '.join(n.lines).strip()
                if t:
                    parts.append(t)
            return ' '.join(parts)

        def open_node(label, level, page, text):
            del stack[level:]
            node = _Node(label=label, level=level, page=page, context=ctx_for(level))
            if level == 0:
                roots.append(node)
                sections[id(node)] = state['section']
            else:
                stack[level - 1].children.append(node)
            stack.append(node)
            if text:
                consume(text, page)

        def expected_letter():
            if len(stack) >= 2:
                return chr(ord(stack[1].label) + 1) if stack[1].label.isalpha() else 'a'
            return 'a'

        def expected_roman():
            if len(stack) >= 3 and stack[2].label in _ROMAN:
                i = _ROMAN.index(stack[2].label) + 1
                return _ROMAN[i] if i < len(_ROMAN) else None
            return 'i'

        def try_part(text, page) -> bool:
            if not stack:
                return False
            m = _ROMAN_RE.match(text)
            if m:
                label = m.group(1) or m.group(3)
                rest = m.group(2) if m.group(1) else m.group(4)
                # "(i)" right after "(h)" is a letter, not a roman numeral
                is_letter = (label == 'i' and expected_letter() == 'i') or \
                            (label in ('v', 'x') and expected_letter() == label and expected_roman() != label)
                if not is_letter and label in (expected_roman(), 'i'):
                    if len(stack) < 2:      # sub-part directly under a question
                        open_node('a', 1, page, '')
                        stack[1].label = ''
                    open_node(label, 2, page, rest)
                    return True
            m = _LETTER.match(text)
            if m:
                label = m.group(1) or m.group(3)
                rest = m.group(2) if m.group(1) else m.group(4)
                if label in (expected_letter(), 'a') and (m.group(1) or len(rest.split()) >= 2):
                    open_node(label, 1, page, rest)
                    return True
            return False

        def consume(text, page):
            """Add text to the current node, splitting on marks tokens."""
            while text:
                m = _MARKS.search(text)
                before = text[:m.start()] if m else text
                before = before.strip()
                if before:
                    if not try_part(before, page):
                        node = current()
                        if node is None:
                            return
                        if node.closed and node.level > 0:
                            # text after a finished part = context for next sibling
                            stack[node.level - 1].lines.append(before)
                        else:
                            node.lines.append(before)
                if not m:
                    return
                node = current()
                if node is not None and not node.closed:
                    node.marks = int(next(g for g in m.groups() if g))
                    node.closed = True
                text = text[m.end():].strip()

        for i, (page, line, raw) in enumerate(lines):
            sm = _SECTION.match(line)
            if sm and len(line.split()) <= 8:
                state['section'] = line
                state['section_restart'] = True
                continue

            tm = _TOP.match(line)
            if tm and not _DOTS.search(raw):
                num, rest = int(tm.group(1)), tm.group(2).strip()
                last = int(roots[-1].label) if roots else 0
                ok_number = (num in (last + 1, last + 2)) or \
                            (not roots and num <= 3) or \
                            (state['section_restart'] and num == 1)
                ok_text = (not rest and self._next_is_text(lines, i)) or \
                          rest.startswith('(') or bool(_SENTENCE.search(rest))
                if ok_number and ok_text:
                    state['section_restart'] = False
                    open_node(str(num), 0, page, rest)
                    continue

            if stack:
                consume(line, page)

        self._progress(self.total_pages - 1, "Structuring questions…")
        out: List[ExtractedQuestion] = []
        for root in roots:
            self._collapse_mcq(root)
            for leaf, number in self._leaves(root, root.label):
                q = self._to_question(leaf, number, sections.get(id(root), ''))
                if q:
                    out.append(q)
        return out

    # ------------------------------------------------------------------ #
    @staticmethod
    def _next_is_text(lines, i) -> bool:
        for _p, nxt, _r in lines[i + 1:i + 3]:
            if re.match(r'^\(?[a-z]\)', nxt) or _SENTENCE.search(nxt):
                return True
        return False

    def _collapse_mcq(self, node: _Node):
        """(a)…(d) options with no marks are answer choices, not parts."""
        for c in node.children:
            self._collapse_mcq(c)
        kids = node.children
        if len(kids) >= 3 and all(k.marks is None and not k.children for k in kids) and \
                all(len(' '.join(k.lines).split()) <= 15 for k in kids):
            opts = [f"({k.label}) {' '.join(k.lines)}" for k in kids]
            node.lines.append(' '.join(opts))
            node.children = []
            node.mcq = True

    def _leaves(self, node: _Node, number: str):
        if not node.children:
            yield node, number
            return
        for c in node.children:
            lbl = f"({c.label})" if c.label else ''
            yield from self._leaves(c, number + lbl)

    def _to_question(self, leaf: _Node, number: str, section: str) -> Optional[ExtractedQuestion]:
        own = ' '.join(leaf.lines).strip()
        if len(re.findall(r'[A-Za-z]{2,}', own)) < 3:
            return None
        text = f"{leaf.context}\n{own}".strip() if leaf.context else own
        text = re.sub(r'[ \t]+', ' ', text)
        is_mcq = getattr(leaf, 'mcq', False)
        q = ExtractedQuestion(
            question_number=number[:10],
            question_text=text,
            page_number=leaf.page,
            section=section[:255],
            marks=leaf.marks or 0,
            has_formula=bool(re.search(r'[=∑∫√^]|\\frac|\\sqrt', own)),
            has_diagram=bool(re.search(r'\b(diagram|figure|fig\.|draw|sketch|graph)\b', own, re.I)),
            has_table=bool(re.search(r'\btable\b', own, re.I)),
        )
        q.question_type = 'Multiple Choice' if is_mcq else _question_type(own)
        if not q.marks:
            q.marks = 1 if q.question_type == 'Multiple Choice' else _estimate_marks(own)
            q.marks_estimated = True
        return q

    def __del__(self):
        self.close()


# ---------------------------------------------------------------------------
# Heuristics shared by extraction and manual edits
# ---------------------------------------------------------------------------
_EASY_VERBS = r'\b(define|state|list|name|identify|give|recall|label|tick|circle|what is|write down|convert)\b'
_HARD_VERBS = r'\b(evaluate|justify|design|discuss|analy[sz]e|critically|prove|derive|compare and contrast|assess|develop|construct an algorithm|write an algorithm|implement)\b'


_MCQ_OPTIONS = re.compile(r'(?:^|\s)\(?a[).]\s.+\s\(?b[).]\s.+\s\(?c[).]\s', re.IGNORECASE | re.DOTALL)


def _question_type(text: str) -> str:
    t = text.lower()
    if _MCQ_OPTIONS.search(text):
        return 'Multiple Choice'
    if re.search(r'\b(draw|sketch)\b', t):
        return 'Diagram-based'
    if re.search(r'\bcomplete the (table|description|diagram|code)\b|\bfill in\b', t):
        return 'Fill in the Blanks'
    if re.search(r'\btrue or false\b', t):
        return 'True/False'
    if re.search(r'\b(calculate|compute|solve|evaluate the|find the value|work out|convert|add these)\b', t):
        return 'Problem Solving'
    if re.search(r'\b(prove|derive|show that)\b', t):
        return 'Proof'
    if re.search(r'\b(write|design|construct) (an? )?(\w+ )?(algorithm|program|code|pseudocode|query|function)\b', t):
        return 'Programming'
    if re.search(_HARD_VERBS, t) or len(t.split()) > 60:
        return 'Long Answer'
    return 'Short Answer'


def _estimate_marks(text: str) -> int:
    t = text.lower()
    if re.search(_HARD_VERBS, t):
        return 8
    if re.search(r'\b(describe|explain|differentiate|distinguish|compare|illustrate|outline)\b', t):
        return 4
    if re.search(_EASY_VERBS, t):
        return 2
    return 3


def infer_difficulty(text: str, marks: int) -> str:
    """Blend Bloom-style verbs with the marks the examiner allocated."""
    t = (text or '').lower()
    score = 0 if marks <= 2 else (1 if marks <= 5 else 2)
    if re.search(_HARD_VERBS, t):
        score += 1
    elif re.search(_EASY_VERBS, t) and not re.search(r'\b(explain|describe)\b', t):
        score -= 1
    return ['easy', 'medium', 'hard'][max(0, min(2, score))]


def normalise_text(text: str) -> str:
    return re.sub(r'[^a-z0-9]+', ' ', (text or '').lower()).strip()


# ===========================================================================
# Categorisation
# ===========================================================================
def _tokens(text: str) -> List[str]:
    words = re.findall(r'[a-zA-Z][a-zA-Z0-9+#]*', (text or '').lower())
    return [_STEMMER.stem(w) for w in words
            if len(w) > 1 and w not in _STOPWORDS and w not in _EXAM_WORDS]


class QuestionCategoriser:
    """
    Scores questions against a subject's units and topics.

    A unit's profile = its name + description + every topic name/description
    under it, so units with good topics match well even with no description.
    The TF-IDF model is fitted on the profiles *and* the questions so that
    words common across the whole paper don't dominate.  Literal phrase
    matches of a unit/topic name give an extra boost.
    """
    MIN_SCORE = 0.06

    def __init__(self, subject_id: int):
        from models import Unit, Topic
        self.units = Unit.query.filter_by(subject_id=subject_id).order_by(Unit.order_index).all()
        self.topics = (Topic.query.join(Unit).filter(Unit.subject_id == subject_id).all()
                       if self.units else [])

    @property
    def available(self) -> bool:
        return bool(self.units)

    def _profile(self, name, desc, extra=''):
        return f"{name} {name} {desc or ''} {extra}"

    @staticmethod
    def _phrase_boost(q_tokens: set, name: str) -> float:
        nt = set(_tokens(name))
        if not nt:
            return 0.0
        # only a full-name hit counts; partial hits on generic words ("system")
        # are noise and TF-IDF already scores shared words
        return 0.3 if nt <= q_tokens else 0.0

    @staticmethod
    def _weighted(text: str) -> str:
        """Parent context is on the first line(s); the part's own question on the
        last line. Count the part's own words double so a shared stem doesn't
        send every part to the same unit."""
        context, _, own = (text or '').rpartition('\n')
        return f"{context} {own} {own}" if context else own

    def categorise(self, questions, respect_manual=True) -> Tuple[int, int]:
        """Assign unit/topic in place. Returns (#with unit, #considered)."""
        if not self.available or not questions:
            return 0, 0
        todo = [q for q in questions
                if not (respect_manual and (q.unit_confidence or 0) >= 1.0)]
        if not todo:
            return 0, 0

        unit_docs = []
        for u in self.units:
            extra = ' '.join(f"{t.name} {t.description or ''}" for t in self.topics if t.unit_id == u.id)
            unit_docs.append(self._profile(u.name, u.description, extra))
        topic_docs = [self._profile(t.name, t.description) for t in self.topics]
        q_docs = [self._weighted(q.question_text) for q in todo]

        vec = TfidfVectorizer(tokenizer=_tokens, lowercase=False, token_pattern=None,
                              ngram_range=(1, 2), sublinear_tf=True)
        try:
            mat = vec.fit_transform(unit_docs + topic_docs + q_docs)
        except ValueError:  # empty vocabulary
            return 0, len(todo)
        nu, nt = len(unit_docs), len(topic_docs)
        U, T, Q = mat[:nu], mat[nu:nu + nt], mat[nu + nt:]
        su = cosine_similarity(Q, U)
        st = cosine_similarity(Q, T) if nt else None

        assigned = 0
        for i, q in enumerate(todo):
            qt = set(_tokens(q.question_text.rpartition('\n')[2]))
            u_scores = [su[i, j] + self._phrase_boost(qt, u.name) for j, u in enumerate(self.units)]
            t_scores = ([st[i, j] + self._phrase_boost(qt, t.name) for j, t in enumerate(self.topics)]
                        if nt else [])

            # a strong topic hit also votes for its unit
            for j, t in enumerate(self.topics):
                k = next(k for k, u in enumerate(self.units) if u.id == t.unit_id)
                u_scores[k] = max(u_scores[k], 0.8 * t_scores[j])

            bu = max(range(nu), key=lambda k: u_scores[k])
            q.unit_id, q.topic_id = None, None
            q.unit_confidence, q.topic_confidence = 0.0, 0.0
            if u_scores[bu] < self.MIN_SCORE:
                continue
            q.unit_id = self.units[bu].id
            q.unit_confidence = round(min(u_scores[bu], 0.99), 3)
            assigned += 1

            cands = [(t_scores[j], t) for j, t in enumerate(self.topics) if t.unit_id == q.unit_id]
            if cands:
                score, topic = max(cands, key=lambda x: x[0])
                if score >= self.MIN_SCORE:
                    q.topic_id = topic.id
                    q.topic_confidence = round(min(score, 0.99), 3)
        return assigned, len(todo)


# ===========================================================================
# Selection
# ===========================================================================
class QuestionSelector:
    """Choose questions totalling exactly `total_marks` where possible."""

    def __init__(self, subject_id, unit_ids=None, topic_ids=None):
        self.subject_id = subject_id
        self.unit_ids = [int(u) for u in (unit_ids or []) if u]
        self.topic_ids = [int(t) for t in (topic_ids or []) if t]

    # ------------------------------------------------------------------ #
    def pool(self):
        from app import db
        from models import Question, QuestionDocument, Unit, Topic

        q = (Question.query
             .outerjoin(Unit, Question.unit_id == Unit.id)
             .outerjoin(QuestionDocument, Question.document_id == QuestionDocument.id)
             .filter(db.or_(Unit.subject_id == self.subject_id,
                            QuestionDocument.subject_id == self.subject_id))
             .filter(db.or_(QuestionDocument.id.is_(None),
                            QuestionDocument.status.is_(None),
                            QuestionDocument.status != 'rejected'))
             .filter(Question.marks > 0))

        if self.unit_ids:
            topics = Topic.query.filter(Topic.id.in_(self.topic_ids)).all() if self.topic_ids else []
            conds = []
            for uid in self.unit_ids:
                tids = [t.id for t in topics if t.unit_id == uid]
                conds.append(Question.topic_id.in_(tids) if tids else Question.unit_id == uid)
            q = q.filter(db.or_(*conds))
        elif self.topic_ids:
            q = q.filter(Question.topic_id.in_(self.topic_ids))

        seen, unique = set(), []
        for item in q.order_by(Question.id).all():
            key = normalise_text(item.question_text)
            if key not in seen:
                seen.add(key)
                unique.append(item)
        return unique

    # ------------------------------------------------------------------ #
    @staticmethod
    def _exact_subset(items, target):
        """Smallest-count subset of items whose marks sum to target (or None)."""
        best = {0: []}
        for it in items:
            for s, chosen in list(best.items()):
                ns = s + it.marks
                if ns <= target and (ns not in best or len(best[ns]) > len(chosen) + 1):
                    best[ns] = chosen + [it]
        return best.get(target)

    def _round_robin(self, items, budget, selected_ids):
        """Pick items fitting `budget`, alternating between units for spread."""
        groups: Dict[Optional[int], list] = {}
        for it in items:
            groups.setdefault(it.unit_id, []).append(it)
        for g in groups.values():
            random.shuffle(g)
        order = list(groups.keys())
        random.shuffle(order)
        picked, spent = [], 0
        progress = True
        while progress and spent < budget:
            progress = False
            for k in order:
                g = groups[k]
                while g:
                    it = g.pop()
                    if it.id in selected_ids:
                        continue
                    if spent + it.marks <= budget:
                        picked.append(it)
                        selected_ids.add(it.id)
                        spent += it.marks
                        progress = True
                        break
        return picked, spent

    def select(self, total_marks, difficulty_distribution, question_ids=None):
        from models import Question

        info = {'warnings': [], 'requested_marks': total_marks}
        pool = self.pool()
        info['pool_size'] = len(pool)
        info['available_marks'] = sum(q.marks for q in pool)

        if question_ids:   # re-use the exact set the user previewed
            ids = [int(i) for i in question_ids]
            allowed = {q.id: q for q in pool}
            selected = [allowed[i] for i in ids if i in allowed]
            if len(selected) != len(ids):
                info['warnings'].append('Some previewed questions are no longer available.')
        elif not pool:
            return [], info
        else:
            selected = self._select_new(pool, total_marks, difficulty_distribution, info)

        unit_order = {}
        for q in selected:
            if q.unit is not None:
                unit_order[q.id] = (q.unit.order_index or 0, q.unit.id)
        selected.sort(key=lambda q: (unit_order.get(q.id, (999, 0)), q.document_id or 0, q.id))

        got = sum(q.marks for q in selected)
        info['selected_marks'] = got
        info['question_ids'] = [q.id for q in selected]
        info['by_difficulty'] = {d: sum(q.marks for q in selected if (q.difficulty_level or 'medium') == d)
                                 for d in ('easy', 'medium', 'hard')}
        if got < total_marks:
            info['warnings'].append(
                f"Only {got} of {total_marks} marks could be filled from {len(pool)} matching "
                f"questions ({info['available_marks']} marks available). Upload more papers, "
                f"widen the unit selection, or lower the total marks.")
        return selected, info

    def _select_new(self, pool, total, dist, info):
        by_diff = {'easy': [], 'medium': [], 'hard': []}
        for q in pool:
            by_diff.get((q.difficulty_level or 'medium').lower(), by_diff['medium']).append(q)

        # mark targets per difficulty, rounding so they sum to total
        targets = {d: int(round(total * dist.get(d, 0))) for d in by_diff}
        diff = total - sum(targets.values())
        targets[max(targets, key=lambda d: dist.get(d, 0))] += diff

        selected, ids = [], set()
        for d, target in targets.items():
            if target <= 0:
                continue
            picked, spent = self._round_robin(by_diff[d], target, ids)
            selected += picked
            if spent < target:
                avail = sum(q.marks for q in by_diff[d])
                if avail < target:
                    info['warnings'].append(
                        f"Not enough {d} questions ({avail} marks available for a {target}-mark target); "
                        f"filled from other difficulty levels.")

        remaining = total - sum(q.marks for q in selected)
        if remaining > 0:
            rest = [q for q in pool if q.id not in ids]
            exact = self._exact_subset(sorted(rest, key=lambda q: random.random()), remaining)
            if exact is not None:
                selected += exact
            else:
                picked, _ = self._round_robin(rest, remaining, ids)
                selected += picked
                remaining = total - sum(q.marks for q in selected)
                # last resort: swap one chosen question for a bigger unused one
                if remaining > 0:
                    unused = [q for q in pool if q.id not in ids]
                    for s in list(selected):
                        swap = next((u for u in unused if u.marks - s.marks == remaining), None)
                        if swap:
                            selected[selected.index(s)] = swap
                            break
        return selected


# ===========================================================================
# Façade used by routes.py
# ===========================================================================
class QuestionExtractor:

    def __init__(self):
        self.progress_callback = None

    def set_progress_callback(self, callback):
        self.progress_callback = callback

    # ------------------------------------------------------------------ #
    def process_document(self, document_id: int, replace_existing: bool = False) -> bool:
        from app import app, db
        from models import Question, QuestionDocument

        document = db.session.get(QuestionDocument, document_id)
        if not document:
            app.logger.error(f"Document {document_id} not found")
            return False

        extractor = None
        try:
            document.update_status(QuestionDocument.STATUS_PROCESSING, "Opening document…", 5)
            if not os.path.exists(document.file_path):
                raise FileNotFoundError("The uploaded PDF file is missing on the server.")

            extractor = PDFQuestionExtractor(document.file_path)
            document.total_pages = extractor.total_pages
            document.processed_pages = 0
            db.session.commit()

            if not extractor.has_text_layer():
                raise ValueError("This PDF has no selectable text (it looks scanned). "
                                 "Please upload a text-based PDF.")

            def _cb(page, total, msg=None):
                document.processed_pages = min(page + 1, total)
                document.update_status(QuestionDocument.STATUS_EXTRACTING,
                                       msg or f"Page {page + 1}/{total}",
                                       10 + int(70 * (page + 1) / max(total, 1)))

            extractor.set_progress_callback(_cb)
            extracted = extractor.extract_questions()
            app.logger.info(f"Document {document_id}: parsed {len(extracted)} questions")

            if not extracted:
                raise ValueError("No questions were recognised. The paper should number questions "
                                 "like '1', '1.', 'Q1' with parts '(a)', '(i)'.")

            document.update_status(QuestionDocument.STATUS_SAVING,
                                   f"Saving {len(extracted)} questions…", 85)

            if replace_existing:
                Question.query.filter_by(document_id=document.id).delete()
                db.session.flush()

            existing = {normalise_text(t) for (t,) in
                        db.session.query(Question.question_text)
                        .join(QuestionDocument, Question.document_id == QuestionDocument.id)
                        .filter(QuestionDocument.subject_id == document.subject_id).all()}

            new_questions, dupes = [], 0
            for eq in extracted:
                key = normalise_text(eq.question_text)
                if key in existing:
                    dupes += 1
                    continue
                existing.add(key)
                q = Question(
                    question_text=eq.question_text,
                    question_type=eq.question_type,
                    difficulty_level=infer_difficulty(eq.question_text, eq.marks),
                    marks=eq.marks,
                    has_image=eq.has_diagram,
                    has_formula=eq.has_formula,
                    has_table=eq.has_table,
                    document_id=document.id,
                    page_number=eq.page_number,
                    question_number=eq.question_number,
                    section=eq.section or None,
                )
                db.session.add(q)
                new_questions.append(q)
            db.session.flush()

            document.update_status(QuestionDocument.STATUS_SAVING,
                                   "Assigning questions to units and topics…", 92)
            cat = QuestionCategoriser(document.subject_id)
            assigned, _ = cat.categorise(new_questions)

            estimated = sum(1 for e in extracted if e.marks_estimated)
            msg = [f"Extracted {len(new_questions)} questions"]
            if dupes:
                msg.append(f"{dupes} duplicates skipped")
            if not cat.available:
                msg.append("subject has no units yet — add units, then re-categorise")
            else:
                msg.append(f"{assigned} assigned to a unit")
            if estimated:
                msg.append(f"marks estimated for {estimated}")

            document.total_questions = Question.query.filter_by(document_id=document.id).count()
            document.processed_pages = document.total_pages
            document.update_status(QuestionDocument.STATUS_COMPLETED, '; '.join(msg)[:255], 100)
            return True

        except Exception as e:
            app.logger.error(f"process_document({document_id}) failed: {e}", exc_info=True)
            db.session.rollback()
            try:
                document = db.session.get(QuestionDocument, document_id)
                document.update_status(QuestionDocument.STATUS_FAILED, str(e)[:255], 100)
            except Exception:
                db.session.rollback()
            return False
        finally:
            if extractor:
                extractor.close()

    # ------------------------------------------------------------------ #
    def move_document(self, document, new_subject_id):
        """File a document (and its questions) under another subject.

        Unit/topic choices belong to the old subject, so all of them — manual
        ones included — are cleared and the questions are re-matched against
        the new subject's units. The PDF is moved to the new subject's folder.
        Returns (assigned, total) or (0, total) if the subject has no units.
        Caller commits.
        """
        import shutil
        from flask import current_app
        from models import Subject
        from werkzeug.utils import secure_filename

        subject = Subject.query.get(new_subject_id)
        if subject is None:
            raise ValueError('Subject not found')
        document.subject_id = subject.id

        if document.file_path and os.path.exists(document.file_path):
            year = os.path.basename(os.path.dirname(document.file_path))
            dest_dir = os.path.join(os.path.abspath(current_app.config['UPLOAD_FOLDER']),
                                    'questions', secure_filename(subject.code), year)
            dest = os.path.join(dest_dir, os.path.basename(document.file_path))
            if os.path.abspath(dest) != os.path.abspath(document.file_path):
                os.makedirs(dest_dir, exist_ok=True)
                shutil.move(document.file_path, dest)
                document.file_path = dest

        questions = list(document.questions)
        for q in questions:
            q.unit_id = q.topic_id = None
            q.unit_confidence = q.topic_confidence = 0.0
        result = self.recategorise(subject.id, questions, respect_manual=False)
        assigned = result[0] if result else 0
        note = (f"{assigned} assigned to a unit" if result is not None
                else "subject has no units yet — add units, then re-categorise")
        document.extraction_message = f"Moved to {subject.code}; {len(questions)} questions; {note}"[:255]
        return assigned, len(questions)

    # ------------------------------------------------------------------ #
    def recategorise(self, subject_id, questions, respect_manual=True):
        cat = QuestionCategoriser(subject_id)
        if not cat.available:
            return None
        return cat.categorise(questions, respect_manual=respect_manual)

    # ------------------------------------------------------------------ #
    def select_questions(self, subject_id, unit_ids, topic_ids, total_marks,
                         difficulty_distribution, question_ids=None):
        """Returns (questions, info)."""
        return QuestionSelector(subject_id, unit_ids, topic_ids).select(
            total_marks, difficulty_distribution, question_ids=question_ids)

    # ------------------------------------------------------------------ #
    def generate_question_paper(self, subject_id, unit_ids=None, topic_ids=None,
                                total_marks=100, difficulty_distribution=None,
                                title=None, duration_minutes=None, question_ids=None):
        """Build the PDF. Returns (filename, file_path, info) or None."""
        from flask import current_app
        from xml.sax.saxutils import escape
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.platypus import (Image, KeepTogether, Paragraph, SimpleDocTemplate,
                                        Spacer, Table, TableStyle)
        from models import Subject, Unit

        difficulty_distribution = difficulty_distribution or {'easy': 0.3, 'medium': 0.5, 'hard': 0.2}
        questions, info = self.select_questions(subject_id, unit_ids, topic_ids, total_marks,
                                                difficulty_distribution, question_ids)
        if not questions:
            return None

        subject = Subject.query.get(subject_id)
        paper_marks = sum(q.marks for q in questions)
        filename = f"QuestionPaper_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.pdf"
        out_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], 'question_papers')
        os.makedirs(out_dir, exist_ok=True)
        file_path = os.path.join(out_dir, filename)

        styles = getSampleStyleSheet()
        title_style = ParagraphStyle('QTitle', parent=styles['Heading1'], fontSize=17,
                                     alignment=1, spaceAfter=4)
        sub_style = ParagraphStyle('QSub', parent=styles['Heading3'], alignment=1,
                                   textColor=colors.HexColor('#555555'), spaceAfter=10)
        unit_style = ParagraphStyle('QUnit', parent=styles['Heading3'], spaceBefore=10,
                                    textColor=colors.HexColor('#2c3e50'))
        q_style = ParagraphStyle('QBody', parent=styles['Normal'], fontSize=11, leading=15)
        m_style = ParagraphStyle('QMarks', parent=q_style, alignment=2,
                                 textColor=colors.HexColor('#555555'))

        logo = os.path.join(current_app.static_folder, 'img', 'researchnest-logo.png')

        def _header_footer(canvas, doc):
            canvas.saveState()
            canvas.setFont('Helvetica-Bold', 9)
            canvas.setFillColor(colors.HexColor('#3498db'))
            canvas.drawString(50, A4[1] - 40, subject.name if subject else "ResearchNest")
            canvas.drawRightString(A4[0] - 50, A4[1] - 40, f"Page {canvas.getPageNumber()}")
            canvas.setStrokeColor(colors.HexColor('#3498db'))
            canvas.line(50, A4[1] - 48, A4[0] - 50, A4[1] - 48)
            if os.path.exists(logo):
                try:
                    canvas.drawImage(logo, A4[0] / 2 - 28, 22, width=56, height=20,
                                     preserveAspectRatio=True, mask='auto')
                except Exception:
                    pass
            canvas.setFont('Helvetica', 8)
            canvas.setFillColor(colors.grey)
            canvas.drawString(50, 30, "ResearchNest Question Bank")
            canvas.drawRightString(A4[0] - 50, 30, datetime.now().strftime('%Y-%m-%d'))
            canvas.restoreState()

        doc = SimpleDocTemplate(file_path, pagesize=A4, topMargin=70, bottomMargin=60,
                                leftMargin=50, rightMargin=50, title=title or 'Question Paper')
        story = [Paragraph(escape(title or 'Question Paper'), title_style)]
        if subject:
            story.append(Paragraph(escape(f"{subject.code} – {subject.name}"), sub_style))

        dur = duration_minutes or 180
        meta = [['Total Marks', str(paper_marks), 'Time Allowed',
                 f"{dur // 60} h {dur % 60:02d} min" if dur % 60 else f"{dur // 60} hours"]]
        if unit_ids:
            names = ', '.join(u.name for u in Unit.query.filter(Unit.id.in_(unit_ids))
                              .order_by(Unit.order_index).all())
            meta.append(['Units', Paragraph(escape(names), q_style), '', ''])
        tbl = Table(meta, colWidths=[85, 180, 85, 145])
        tbl.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
            ('FONTNAME', (2, 0), (2, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 10),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#dee2e6')),
            ('SPAN', (1, 1), (3, 1)) if unit_ids else ('FONTSIZE', (0, 0), (0, 0), 10),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ]))
        story += [tbl, Spacer(1, 12),
                  Paragraph("<b>Instructions:</b> Answer <b>all</b> questions. "
                            "The marks for each question are shown in brackets.", styles['Italic']),
                  Spacer(1, 14)]

        current_unit = object()
        for idx, q in enumerate(questions, 1):
            if unit_ids and len(unit_ids) > 1 and q.unit_id != current_unit:
                current_unit = q.unit_id
                story.append(Paragraph(escape(q.unit.name if q.unit else 'General'), unit_style))
            body = escape(q.question_text).replace('\n', '<br/>')
            row = Table([[Paragraph(f"<b>Q{idx}.</b> {body}", q_style),
                          Paragraph(f"[{q.marks}]", m_style)]], colWidths=[445, 50])
            row.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'),
                                     ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
            block = [row]
            for img_path in _image_list(q.image_paths):
                if os.path.exists(img_path):
                    try:
                        block.append(Image(img_path, width=240, height=160, kind='proportional'))
                    except Exception:
                        pass
            block.append(Spacer(1, 12))
            story.append(KeepTogether(block))

        doc.build(story, onFirstPage=_header_footer, onLaterPages=_header_footer)
        return filename, file_path, info


def _image_list(raw):
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return val if isinstance(val, list) else [str(val)]
    except (TypeError, ValueError):
        return [raw]
