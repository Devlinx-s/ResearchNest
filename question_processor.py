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
import functools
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
    images: List[str] = field(default_factory=list)   # PNG crops of figures/diagrams
    figure_text: str = ''         # words printed inside those figures (tables, labels)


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
    graphics: List[int] = field(default_factory=list)       # figures inside this node
    ctx_graphics: List[int] = field(default_factory=list)   # figures of ancestor stems
    size: int = 0                 # characters collected (runaway guard)


@dataclass
class _Graphic:
    page: int                     # 0-based page index
    rect: 'fitz.Rect'
    raster: bool
    text: List[str] = field(default_factory=list)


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
_TOP = re.compile(r'^(?:Q(?:uestion|n|\.)?\s*)?(\d{1,4})\*?(?:\s*[.):]\s*|\s+|$)(.*)$', re.IGNORECASE)
# a real question sentence has lowercase words (barcodes / reference codes don't)
_SENTENCE = re.compile(r'[A-Za-z]{2,}\W+.*[a-z]{3,}|[a-z]{3,}\W+.*[A-Za-z]{2,}')
_LETTER = re.compile(r'^\(([a-z])\)\s*(.*)$|^([a-z])[).]\s+(.*)$')
_ROMAN_RE = re.compile(r'^\((i{1,3}|iv|vi{0,3}|ix|x)\)\s*(.*)$|^(i{1,3}|iv|vi{0,3}|ix|x)[).]\s+(.*)$')
_SECTION = re.compile(r'^(?:SECTION|PART)\s+([A-Z]|[IVX]+|\d)\b[\s:–-]*(.*)$', re.IGNORECASE)
_MATH = re.compile(r'[=∑∫√π≤≥≠±×÷∞∂∆θλμσφω²³¹⁰⁴-⁹₀-₉′⁺⁻ⁿ^]|\\frac|\\sqrt|\b[a-z]\s*\(\s*[a-z]\s*\)\s*=')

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

# Unicode super/subscripts for formulas such as x², H₂O, ∫₀¹
_SUP = str.maketrans('0123456789+-−=()ni', '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ⁿⁱ')
_SUB = str.maketrans('0123456789+-−=()aeoxijnmt', '₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎ₐₑₒₓᵢⱼₙₘₜ')
_SUP_OK = set('0123456789+-−=()ni')
_SUB_OK = set('0123456789+-−=()aeoxijnmt')

_MAX_NODE_CHARS = 6000           # a "question" longer than this means numbering was missed
_MAX_FIGURES_PER_QUESTION = 4


def _script(text: str, kind: str) -> str:
    t = text.strip()
    if not t:
        return ''
    if kind == 'sup':
        return t.translate(_SUP) if set(t) <= _SUP_OK else f"^({t})" if len(t) > 1 else f"^{t}"
    return t.translate(_SUB) if set(t) <= _SUB_OK else f"_({t})" if len(t) > 1 else f"_{t}"


class PDFQuestionExtractor:
    """Parse an exam paper into leaf questions with their parent context.

    Reads every page once, keeping positions, so it can
      * rebuild lines whose superscripts/subscripts PDF tools split apart,
      * find figures (embedded images, vector drawings, table grids) and
        attach each one to the question it sits in.
    """

    def __init__(self, pdf_path: str, image_dir: Optional[str] = None):
        self.pdf_path = pdf_path
        self.doc = fitz.open(pdf_path)
        self.total_pages = len(self.doc)
        self.progress_callback = None
        self.image_dir = image_dir          # where figure PNGs go (None = don't render)
        self.text_chars = 0
        self.graphics: List[_Graphic] = []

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
        """Only meaningful after extract_questions(): avoids a second read."""
        return self.text_chars > 50 * max(1, min(self.total_pages, 3))

    # ---- page reading -------------------------------------------------- #
    def _repeated_images(self):
        """xrefs of images on 3+ pages: logos, letterheads — not question figures."""
        if self.total_pages < 4:
            return set()
        count: Dict[int, int] = {}
        for page in self.doc:
            for xref in {img[0] for img in page.get_images()}:
                count[xref] = count.get(xref, 0) + 1
        return {x for x, c in count.items() if c >= 3}

    @staticmethod
    def _visual_lines(page):
        """Spans grouped into visual lines (fixes split super/subscripts)."""
        spans = []
        d = page.get_text('dict', flags=fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP)
        for b in d['blocks']:
            if b.get('type') != 0:
                continue
            for l in b['lines']:
                for sp in l['spans']:
                    if sp['text'].strip():
                        spans.append(sp)
        if not spans:
            return []

        # 1) full-size text: one line per baseline
        sizes = sorted(sp['size'] for sp in spans)
        median = sizes[len(sizes) // 2]
        big = [sp for sp in spans if sp['size'] >= 0.9 * median]
        small = [sp for sp in spans if sp['size'] < 0.9 * median]

        def group(sps):
            out = []
            for sp in sorted(sps, key=lambda s: s['origin'][1]):
                y = sp['origin'][1]
                for ln in out[-3:]:
                    if abs(ln['base'] - y) <= 0.3 * max(ln['size'], sp['size']):
                        ln['spans'].append(sp)
                        ln['y0'], ln['y1'] = min(ln['y0'], sp['bbox'][1]), max(ln['y1'], sp['bbox'][3])
                        break
                else:
                    out.append({'base': y, 'size': sp['size'], 'spans': [sp],
                                'y0': sp['bbox'][1], 'y1': sp['bbox'][3]})
            return out

        lines = group(big)
        # 2) small text (super/subscripts, limits) joins the line it overlaps most
        loose = []
        for sp in small:
            y0, y1 = sp['bbox'][1], sp['bbox'][3]
            best, best_ov = None, 0.0
            for ln in lines:
                ov = min(y1, ln['y1']) - max(y0, ln['y0'])
                x_near = any(abs(sp['bbox'][0] - o['bbox'][2]) < 3 * ln['size'] or
                             abs(o['bbox'][0] - sp['bbox'][2]) < 3 * ln['size'] or
                             (o['bbox'][0] <= sp['bbox'][0] <= o['bbox'][2]) for o in ln['spans'])
                if ov > best_ov and x_near:
                    best, best_ov = ln, ov
            if best is not None and best_ov >= 0.3 * (y1 - y0):
                best['spans'].append(sp)
            else:
                loose.append(sp)
        lines += group(loose)                  # footnotes etc. that are small throughout
        lines.sort(key=lambda ln: ln['y0'])

        out = []
        for ln in lines:
            sps = sorted(ln['spans'], key=lambda sp: sp['bbox'][0])
            size, base = ln['size'], ln['base']
            text, prev_x1, scripted = '', None, False
            for sp in sps:
                t = sp['text']
                kind = None
                if sp['size'] < 0.9 * size and len(t.strip()) <= 6:
                    if sp['origin'][1] < base - 0.15 * size:
                        kind = 'sup'
                    elif sp['origin'][1] > base + 0.08 * size:
                        kind = 'sub'
                if kind:
                    text = text.rstrip() + _script(t, kind)
                    scripted = True
                else:
                    gap = sp['bbox'][0] - prev_x1 if prev_x1 is not None else 0
                    if text and gap > 0.2 * size and not text.endswith(' ') and not t.startswith(' '):
                        text += ' '
                    text += t
                prev_x1 = sp['bbox'][2]
            x0 = min(sp['bbox'][0] for sp in sps)
            x1 = max(sp['bbox'][2] for sp in sps)
            out.append({'text': re.sub(r'\s+', ' ', text).strip(), 'scripted': scripted,
                        'rect': fitz.Rect(x0, ln['y0'], x1, ln['y1'])})
        return out

    def _page_graphics(self, page, idx, skip_xrefs, vlines=()):
        """Figure regions on a page: raster images + clusters of vector drawings."""
        W, H = page.rect.width, page.rect.height
        items = []   # [rect, raster, filled, is_horizontal_rule]
        for info in page.get_image_info(xrefs=True):
            r = fitz.Rect(info['bbox']) & page.rect
            if info.get('xref') in skip_xrefs or r.width < 25 or r.height < 25:
                continue
            items.append([r, True, True, False])
        try:
            drawings = page.get_drawings()
        except Exception:
            drawings = []
        if len(drawings) <= 4000:            # pathological pages: skip vector analysis
            for dr in drawings:
                r = fitz.Rect(dr['rect'])
                hrule = r.height < 2 and not dr.get('fill')
                if r.width < 1 and r.height < 1:
                    continue
                # hairlines have zero width/height; PyMuPDF treats such rects as
                # empty and ignores them in unions/intersections — give them body
                r = fitz.Rect(r.x0 - 0.5, r.y0 - 0.5, r.x1 + 0.5, r.y1 + 0.5)
                items.append([r, False, bool(dr.get('fill')), hrule])

        clusters = []   # [rect, n_items, raster, filled, only_horizontal_rules]
        for r, raster, filled, hrule in items:
            grown = fitz.Rect(r.x0 - 10, r.y0 - 10, r.x1 + 10, r.y1 + 10)
            hit = [c for c in clusters if c[0].intersects(grown)]
            merged = [fitz.Rect(r), 1, raster, filled, hrule]
            for c in hit:
                merged[0] |= c[0]
                merged[1] += c[1]
                merged[2] = merged[2] or c[2]
                merged[3] = merged[3] or c[3]
                merged[4] = merged[4] and c[4]
                clusters.remove(c)
            clusters.append(merged)

        # merging can make two clusters touch that didn't before: repeat until stable
        changed = True
        while changed and len(clusters) > 1:
            changed = False
            for i in range(len(clusters)):
                a = clusters[i]
                ga = fitz.Rect(a[0].x0 - 10, a[0].y0 - 10, a[0].x1 + 10, a[0].y1 + 10)
                for j in range(i + 1, len(clusters)):
                    b = clusters[j]
                    if ga.intersects(b[0]):
                        a[0] |= b[0]
                        a[1] += b[1]
                        a[2] = a[2] or b[2]
                        a[3] = a[3] or b[3]
                        a[4] = a[4] and b[4]
                        del clusters[j]
                        changed = True
                        break
                if changed:
                    break

        out = []
        for rect, n, raster, filled, only_rules in clusters:
            area = rect.width * rect.height
            if area > 0.6 * W * H:                          # page frame / boxed layout
                continue
            if only_rules:                                  # header rules / answer lines
                continue
            if not raster and n < 2 and not filled and rect.width >= 40 and rect.height >= 25:
                # a lone rectangle: keep it only as a "word box" — a few short lines,
                # no question numbers or marks inside (empty answer boxes are dropped)
                inside = [l['text'] for l in vlines if rect.contains(l['rect'])]
                if not (0 < len(inside) <= 8 and not any(
                        _MARKS.search(t) or _LETTER.match(t) or (_TOP.match(t) and len(t) > 3)
                        or len(t.split()) > 12 for t in inside)):
                    continue
            elif not raster and (rect.width < 40 or rect.height < 25 or n < 2) and not filled:
                continue                                    # empty answer box / tick box / stray line
            if not raster and area < 2000:
                continue
            out.append(_Graphic(idx, rect, raster))
        return out

    def _read(self):
        """One pass over the document → ordered items:
           ('text', page_no, line, raw, scripted) and ('graphic', page_no, graphic_id)."""
        skip_xrefs = self._repeated_images()
        items = []
        for idx, page in enumerate(self.doc):
            pno = idx + 1
            vlines = self._visual_lines(page)
            graphics = self._page_graphics(page, idx, skip_xrefs, vlines)
            self.text_chars += sum(len(l['text']) for l in vlines)

            page_items = []
            for g in graphics:
                self.graphics.append(g)
                page_items.append((g.rect.y0, 0, ('graphic', pno, len(self.graphics) - 1)))
            for li, l in enumerate(vlines):
                raw = l['text']
                if not raw:
                    continue
                if any(p.search(raw) for p in _STOP):
                    page_items = [it for it in page_items if it[0] < l['rect'].y0]
                    items.extend(it[2] for it in sorted(page_items, key=lambda x: (x[0], x[1])))
                    self._progress(self.total_pages - 1, f"Read {pno}/{self.total_pages} pages (end of questions)")
                    return items
                if li < 3 and raw == str(pno):              # page number at the top
                    continue
                if any(p.search(raw) for p in _BOILERPLATE):
                    continue
                # text inside a figure/table (labels, cells) is part of the picture —
                # unless it is a question number, a marks token or a real sentence
                if any(g.rect.contains(l['rect']) for g in graphics) and \
                        not (_TOP.match(raw) and len(raw) > 3) and not _MARKS.search(raw) and \
                        not _LETTER.match(raw) and len(raw.split()) <= 12:
                    next(g for g in graphics if g.rect.contains(l['rect'])).text.append(raw)
                    continue
                had_dots = bool(_DOTS.search(raw))
                line = re.sub(r'\s+', ' ', _DOTS.sub(' ', raw)).strip()
                if not line or (had_dots and len(line.split()) <= 2 and not _MARKS.search(line)):
                    continue
                if had_dots:
                    # dots inside a sentence are a gap to fill in, not an answer line
                    line = re.sub(r'\s+', ' ', _DOTS.sub(' ______ ', raw)).strip()
                    line = re.sub(r'(?:\s*______)+\s*(\[\s*\d+[^\]]*\]|\(\s*\d+\s*marks?\s*\))?\s*$',
                                  lambda m: (' ' + m.group(1)) if m.group(1) else '', line).strip()
                page_items.append((l['rect'].y0, 1, ('text', pno, line, raw, l['scripted'])))
            items.extend(it[2] for it in sorted(page_items, key=lambda x: (x[0], x[1])))
            self._progress(idx, f"Reading page {pno}/{self.total_pages}…")
        return items

    # ------------------------------------------------------------------ #
    def extract_questions(self) -> List[ExtractedQuestion]:
        items = self._read()
        texts = [it for it in items if it[0] == 'text']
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
            node = _Node(label=label, level=level, page=page, context=ctx_for(level),
                         ctx_graphics=[g for n in stack[:level] for g in n.ctx_graphics + n.graphics][-_MAX_FIGURES_PER_QUESTION:])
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

        def target():
            """Node that free text / figures belong to right now."""
            node = current()
            if node is not None and node.closed and node.level > 0:
                return stack[node.level - 1]     # after a finished part = context for next sibling
            return node

        def consume(text, page):
            """Add text to the current node, splitting on marks tokens."""
            while text:
                m = _MARKS.search(text)
                before = text[:m.start()] if m else text
                before = before.strip()
                if before and not try_part(before, page):
                    node = target()
                    if node is None:
                        return
                    if node.size < _MAX_NODE_CHARS:
                        node.lines.append(before)
                        node.size += len(before)
                if not m:
                    return
                node = current()
                if node is not None and not node.closed:
                    node.marks = int(next(g for g in m.groups() if g))
                    node.closed = True
                text = text[m.end():].strip()

        ti = -1
        for it in items:
            if it[0] == 'graphic':
                node = target()
                if node is not None:
                    node.graphics.append(it[2])
                continue
            ti += 1
            _k, page, line, raw, _scr = it
            sm = _SECTION.match(line)
            if sm and len(line.split()) <= 8:
                state['section'] = line
                state['section_restart'] = True
                continue

            tm = _TOP.match(line)
            if tm and not _DOTS.search(raw):
                num, rest = int(tm.group(1)), tm.group(2).strip()
                last = int(roots[-1].label) if roots else 0
                # if the current question has grown huge we probably missed a number
                window = 15 if roots and roots[-1].size >= _MAX_NODE_CHARS // 2 else 2
                ok_number = (last < num <= last + window) or \
                            (not roots and num <= 3) or \
                            (state['section_restart'] and num == 1)
                ok_text = (not rest and self._next_is_text(texts, ti)) or \
                          rest.startswith('(') or bool(_SENTENCE.search(rest))
                if ok_number and ok_text:
                    state['section_restart'] = False
                    open_node(str(num), 0, page, rest)
                    continue

            if stack:
                consume(line, page)

        self._progress(self.total_pages - 1, "Structuring questions…")
        leaves = []
        for root in roots:
            self._collapse_mcq(root)
            for leaf, number in self._leaves(root, root.label):
                q = self._to_question(leaf, number, sections.get(id(root), ''))
                if q:
                    leaves.append((q, leaf))
        self._render_figures(leaves)
        return [q for q, _ in leaves]

    # ------------------------------------------------------------------ #
    def _render_figures(self, leaves):
        """Crop each figure used by a question to a PNG (once per figure)."""
        used = {g for _q, leaf in leaves
                for g in (leaf.ctx_graphics + leaf.graphics)[:_MAX_FIGURES_PER_QUESTION]}
        if not used:
            return
        paths: Dict[int, str] = {}
        if self.image_dir:
            os.makedirs(self.image_dir, exist_ok=True)
            for n, gid in enumerate(sorted(used), 1):
                g = self.graphics[gid]
                if n % 10 == 1:
                    self._progress(self.total_pages - 1, f"Saving figures {n}/{len(used)}…")
                page = self.doc[g.page]
                pad = 0 if g.raster else 1.5
                clip = fitz.Rect(g.rect.x0 - pad, g.rect.y0 - pad, g.rect.x1 + pad, g.rect.y1 + pad) & page.rect
                try:
                    pix = page.get_pixmap(clip=clip, dpi=150)
                    path = os.path.join(self.image_dir, f"p{g.page + 1}_fig{gid}.png")
                    pix.save(path)
                    paths[gid] = path
                except Exception:
                    continue
        for q, leaf in leaves:
            gids = (leaf.ctx_graphics + leaf.graphics)[:_MAX_FIGURES_PER_QUESTION]
            q.images = [paths[g] for g in gids if g in paths]
            q.figure_text = ' '.join(t for g in gids for t in self.graphics[g].text)[:4000]
            if gids:
                q.has_diagram = True
                if q.question_type == 'Short Answer' and re.search(r'\b(diagram|figure|graph|shown|below|above)\b',
                                                                   q.question_text, re.I):
                    q.question_type = 'Diagram-based'

    @staticmethod
    def _next_is_text(texts, i) -> bool:
        for it in texts[i + 1:i + 3]:
            nxt = it[2]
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
            node.graphics += [g for k in kids for g in k.graphics]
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
        words = len(re.findall(r'[A-Za-z]{2,}', own))
        # short maths questions ("Evaluate ∫₀¹ x² dx.") have few words but are real
        if words < 3 and not (words >= 1 and _MATH.search(own) and leaf.marks):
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
            has_formula=bool(_MATH.search(own)),
            # not "graph": in CS that's usually the data structure, not a picture
            has_diagram=bool(re.search(r'\b(diagram|figure|fig\.|draw|sketch|plot)\b', own, re.I)),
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
@functools.lru_cache(maxsize=50000)
def _stem(word: str) -> str:
    return _STEMMER.stem(word)


def _tokens(text: str) -> List[str]:
    words = re.findall(r'[a-zA-Z][a-zA-Z0-9+#]*', (text or '').lower())
    return [_stem(w) for w in words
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
        q_docs = [self._weighted(q.question_text + (' ' + q.figure_text if q.figure_text else ''))
                  for q in todo]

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

        unit_idx = {u.id: k for k, u in enumerate(self.units)}
        topic_unit_idx = [unit_idx.get(t.unit_id) for t in self.topics]
        assigned = 0
        for i, q in enumerate(todo):
            qt = set(_tokens(q.question_text.rpartition('\n')[2] + ' ' + (q.figure_text or '')))
            u_scores = [su[i, j] + self._phrase_boost(qt, u.name) for j, u in enumerate(self.units)]
            t_scores = ([st[i, j] + self._phrase_boost(qt, t.name) for j, t in enumerate(self.topics)]
                        if nt else [])

            # a strong topic hit also votes for its unit
            for j, k in enumerate(topic_unit_idx):
                if k is not None:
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

    def __init__(self, subject_id, unit_ids=None, topic_ids=None, practice_only=False):
        self.subject_id = subject_id
        self.practice_only = practice_only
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
        if self.practice_only:          # students: never exam-only questions
            q = q.filter(Question.visibility == 'practice')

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
    @staticmethod
    def figure_dir(document_id: int) -> str:
        from app import app
        return os.path.join(app.config['UPLOAD_FOLDER'], 'question_figures', str(document_id))

    def process_document(self, document_id: int, replace_existing: bool = False) -> bool:
        """Extract → save → categorise one uploaded paper, reporting real progress.

        Progress bands: reading pages 5–80 %, figures 80–85 %, saving 85–92 %,
        assigning units 92–99 %, done 100 %. Status writes are throttled so a
        300-page paper doesn't do 300 commits.
        """
        import shutil
        import time
        from app import app, db
        from models import Question, QuestionDocument

        document = db.session.get(QuestionDocument, document_id)
        if not document:
            app.logger.error(f"Document {document_id} not found")
            return False

        extractor = None
        last_write = [0.0, -1]

        def report(status, message, pct, force=False):
            now = time.monotonic()
            if force or pct != last_write[1] and now - last_write[0] >= 0.25:
                last_write[0], last_write[1] = now, pct
                document.update_status(status, message, pct)

        try:
            document.extraction_started_at = datetime.now()
            document.processed_at = None
            report(QuestionDocument.STATUS_PROCESSING, "Opening document…", 2, force=True)
            if not os.path.exists(document.file_path):
                raise FileNotFoundError("The uploaded PDF file is missing on the server.")

            fig_dir = self.figure_dir(document.id)
            if replace_existing and os.path.isdir(fig_dir):
                shutil.rmtree(fig_dir, ignore_errors=True)

            extractor = PDFQuestionExtractor(document.file_path, image_dir=fig_dir)
            document.total_pages = extractor.total_pages
            document.processed_pages = 0
            report(QuestionDocument.STATUS_EXTRACTING,
                   f"Reading page 1/{extractor.total_pages}…", 5, force=True)

            def _cb(page, total, msg=None):
                document.processed_pages = min(page + 1, total)
                fm = re.match(r'Saving figures (\d+)/(\d+)', msg or '')
                if fm:
                    pct = 80 + int(5 * int(fm.group(1)) / max(int(fm.group(2)), 1))
                elif msg and msg.startswith('Structuring'):
                    pct = 80
                else:
                    pct = 5 + int(75 * (page + 1) / max(total, 1))
                report(QuestionDocument.STATUS_EXTRACTING, msg or f"Page {page + 1}/{total}", pct,
                       force=page + 1 >= total and pct >= 80)

            extractor.set_progress_callback(_cb)
            extracted = extractor.extract_questions()
            app.logger.info(f"Document {document_id}: parsed {len(extracted)} questions")

            if not extractor.has_text_layer():
                raise ValueError("This PDF has no selectable text (it looks scanned). "
                                 "Please upload a text-based PDF.")
            if not extracted:
                raise ValueError("No questions were recognised. The paper should number questions "
                                 "like '1', '1.', 'Q1' with parts '(a)', '(i)'.")

            report(QuestionDocument.STATUS_SAVING, f"Saving {len(extracted)} questions…", 85, force=True)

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
                    has_image=eq.has_diagram or bool(eq.images),
                    image_paths=json.dumps(eq.images) if eq.images else None,
                    figure_text=eq.figure_text or None,
                    has_formula=eq.has_formula,
                    has_table=eq.has_table,
                    document_id=document.id,
                    page_number=eq.page_number,
                    question_number=eq.question_number,
                    section=eq.section or None,
                )
                db.session.add(q)
                new_questions.append(q)

            # categorise before committing: a commit would expire every object
            # and make the categoriser reload them one query at a time
            with db.session.no_autoflush:
                document.extraction_status = QuestionDocument.STATUS_SAVING
                cat = QuestionCategoriser(document.subject_id)
                assigned, _ = cat.categorise(new_questions)
            report(QuestionDocument.STATUS_SAVING,
                   f"Assigned units to {assigned} of {len(new_questions)} questions…", 95, force=True)

            estimated = sum(1 for e in extracted if e.marks_estimated)
            figures = sum(1 for e in extracted if e.images)
            msg = [f"Extracted {len(new_questions)} questions"]
            if dupes:
                msg.append(f"{dupes} duplicates skipped")
            if not cat.available:
                msg.append("subject has no units yet — add units, then re-categorise")
            else:
                msg.append(f"{assigned} assigned to a unit")
            if figures:
                msg.append(f"{figures} with figures")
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
                         difficulty_distribution, question_ids=None, practice_only=False):
        """Returns (questions, info)."""
        return QuestionSelector(subject_id, unit_ids, topic_ids, practice_only).select(
            total_marks, difficulty_distribution, question_ids=question_ids)

    # ------------------------------------------------------------------ #
    def generate_question_paper(self, subject_id, unit_ids=None, topic_ids=None,
                                total_marks=100, difficulty_distribution=None,
                                title=None, duration_minutes=None, question_ids=None,
                                practice_only=False):
        """Build the PDF. Returns (filename, file_path, info) or None."""
        from flask import current_app
        from xml.sax.saxutils import escape
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.pdfgen.canvas import Canvas
        from reportlab.platypus import (CondPageBreak, Image, KeepTogether, Paragraph,
                                        SimpleDocTemplate, Spacer, Table, TableStyle)
        from models import Subject, Unit

        difficulty_distribution = difficulty_distribution or {'easy': 0.3, 'medium': 0.5, 'hard': 0.2}
        questions, info = self.select_questions(subject_id, unit_ids, topic_ids, total_marks,
                                                difficulty_distribution, question_ids,
                                                practice_only=practice_only)
        if not questions:
            return None

        subject = Subject.query.get(subject_id)
        paper_marks = sum(q.marks for q in questions)
        filename = f"QuestionPaper_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.pdf"
        out_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], 'question_papers')
        os.makedirs(out_dir, exist_ok=True)
        file_path = os.path.join(out_dir, filename)

        font, bold = _pdf_fonts()
        units = (Unit.query.filter(Unit.id.in_(unit_ids)).order_by(Unit.order_index).all()
                 if unit_ids else [])
        layout = paper_layout(questions, by_unit=len(units) > 1)
        dur_text = duration_text(duration_minutes or 180)
        title = title or 'Question Paper'

        INK, MUTED, RULE = colors.HexColor('#111111'), colors.HexColor('#555555'), colors.HexColor('#999999')
        PAGE_W, PAGE_H = A4
        LM = RM = 50
        WIDTH = PAGE_W - LM - RM                    # 495pt
        C_NUM, C_LBL, C_MRK = 26, 24, 46
        C_TXT = WIDTH - C_NUM - C_LBL - C_MRK
        C_SUB = 30                                  # (iii) label inside a part

        def style(name, **kw):
            base = dict(fontName=font, fontSize=11, leading=15, textColor=INK)
            base.update(kw)
            return ParagraphStyle(name, **base)

        st_brand = style('brand', fontName=bold, fontSize=9, textColor=MUTED, alignment=1, leading=12)
        st_title = style('title', fontName=bold, fontSize=18, leading=23, alignment=1, spaceAfter=2)
        st_sub = style('sub', fontSize=12, leading=16, alignment=1, textColor=MUTED)
        st_cell = style('cell', fontSize=10, leading=13)
        st_cellb = style('cellb', fontName=bold, fontSize=10, leading=13)
        st_instr = style('instr', fontSize=10, leading=14)
        st_sect = style('sect', fontName=bold, fontSize=12, leading=16, spaceBefore=6)
        st_num = style('num', fontName=bold)
        st_txt = style('txt')
        st_mrk = style('mrk', alignment=2, textColor=INK)
        st_total = style('total', fontName=bold, fontSize=10, alignment=2, textColor=MUTED)
        st_end = style('end', fontName=bold, fontSize=10, alignment=1, textColor=MUTED)

        def P(text, st):
            return Paragraph(escape(text).replace('\n', '<br/>'), st)

        logo = os.path.join(current_app.static_folder, 'img', 'researchnest-logo.png')
        code = subject.code if subject else ''

        class NumberedCanvas(Canvas):
            """Two-pass canvas so every page can say "Page x of y"."""
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self._pages = []

            def showPage(self):
                self._pages.append(dict(self.__dict__))
                self._startPage()

            def save(self):
                total = len(self._pages)
                for state in self._pages:
                    self.__dict__.update(state)
                    self._decorate(total)
                    super().showPage()
                super().save()

            def _decorate(self, total):
                n = self._pageNumber
                self.saveState()
                if n > 1:
                    self.setFont(font, 8.5)
                    self.setFillColor(MUTED)
                    self.drawString(LM, PAGE_H - 36, f"{code}  {title}".strip())
                    self.drawRightString(PAGE_W - RM, PAGE_H - 36, f"Page {n} of {total}")
                    self.setStrokeColor(RULE)
                    self.setLineWidth(0.5)
                    self.line(LM, PAGE_H - 42, PAGE_W - RM, PAGE_H - 42)
                self.setFont(font, 8.5)
                self.setFillColor(MUTED)
                self.drawCentredString(PAGE_W / 2, 28, f"Page {n} of {total}")
                if n < total:
                    self.drawRightString(PAGE_W - RM, 28, "Turn over ▸")
                self.restoreState()

        doc = SimpleDocTemplate(file_path, pagesize=A4, topMargin=56, bottomMargin=50,
                                leftMargin=LM, rightMargin=RM, title=title,
                                author=_school_name())

        # ---- cover block ------------------------------------------------------
        story = []
        if os.path.exists(logo):
            try:
                img = Image(logo, width=90, height=30, kind='proportional')
                story.append(img)
            except Exception:
                pass
        story += [P(_school_name().upper(), st_brand), Spacer(1, 8),
                  P(title, st_title)]
        if subject:
            story.append(P(f"{subject.code} – {subject.name}", st_sub))
        story.append(Spacer(1, 12))

        n_q = len(layout['groups'])
        info_tbl = Table([[P('Time allowed', st_cellb), P(dur_text, st_cell),
                           P('Total marks', st_cellb), P(str(paper_marks), st_cell),
                           P('Questions', st_cellb), P(str(n_q), st_cell)]],
                         colWidths=[96, 120, 90, 40, 78, 71])
        info_tbl.setStyle(TableStyle([
            ('LINEABOVE', (0, 0), (-1, 0), 1.2, INK), ('LINEBELOW', (0, 0), (-1, 0), 1.2, INK),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6)]))
        story += [info_tbl, Spacer(1, 10)]

        cand = Table([[P('Candidate name', st_cellb), '', P('Registration no.', st_cellb), '']],
                     colWidths=[110, 175, 115, 95], rowHeights=[26])
        cand.setStyle(TableStyle([
            ('BOX', (0, 0), (-1, -1), 0.6, RULE), ('INNERGRID', (0, 0), (-1, -1), 0.6, RULE),
            ('BACKGROUND', (0, 0), (0, 0), colors.HexColor('#f2f2f2')),
            ('BACKGROUND', (2, 0), (2, 0), colors.HexColor('#f2f2f2')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE')]))
        story += [cand, Spacer(1, 12)]

        instructions = ['Answer <b>all</b> questions.',
                        'Write your answers in the answer booklet provided.',
                        'The number of marks is given in brackets [ ] at the end of each part.',
                        'Draw clear, labelled diagrams where they help your answer.']
        if layout['sections']:
            instructions.insert(1, f"This paper has {len(layout['sections'])} sections.")
        instr = Table([[Paragraph('<b>INSTRUCTIONS</b>', st_instr)]] +
                      [[Paragraph(f"{i}.&nbsp;&nbsp;{t}", st_instr)] for i, t in enumerate(instructions, 1)],
                      colWidths=[WIDTH])
        instr.setStyle(TableStyle([
            ('BOX', (0, 0), (-1, -1), 0.8, INK),
            ('LEFTPADDING', (0, 0), (-1, -1), 10),
            ('TOPPADDING', (0, 0), (-1, 0), 7), ('BOTTOMPADDING', (0, -1), (-1, -1), 8),
            ('TOPPADDING', (0, 1), (-1, -1), 1), ('BOTTOMPADDING', (0, 0), (-1, -2), 1)]))
        story += [instr, Spacer(1, 18)]

        # ---- questions --------------------------------------------------------
        def fig_flow(path):
            return _pdf_figure(path, Image, max_w=C_LBL + C_TXT - 6, max_h=240)

        def q_chunks(g):
            """A question as part-sized tables: the stem travels with part (a), the
            total with the last part, so a long question can break between parts."""
            base = [('VALIGN', (0, 0), (-1, -1), 'TOP'),
                    ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                    ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 5)]
            chunks = []
            cur = {'rows': [], 'cmds': []}

            def add(row, span=None):
                cur['rows'].append(row)
                if span:
                    r = len(cur['rows']) - 1
                    cur['cmds'].append(('SPAN', (span[0], r), (span[1], r)))

            def close():
                if cur['rows']:
                    t = Table(cur['rows'], colWidths=[C_NUM, C_LBL, C_TXT, C_MRK])
                    t.setStyle(TableStyle(base + cur['cmds']))
                    chunks.append(t)
                cur['rows'], cur['cmds'] = [], []

            def figs(fs, in_part):
                for f in fs:
                    fl = fig_flow(f['path'])
                    if fl is not None:
                        if in_part:
                            add(['', '', fl, ''])
                        else:
                            add(['', fl, '', ''], (1, 2))

            def mark(m):
                return P(f"[{m}]", st_mrk) if m else ''

            single = len(g['parts']) == 1
            first = [True]

            def num():
                if first[0]:
                    first[0] = False
                    return P(str(g['number']), st_num)
                return ''

            if g['stem']:
                add([num(), P(g['stem'], st_txt), '', ''], (1, 2))
            figs(g['stem_figs'], False)
            for n, item in enumerate(g['items']):
                if n:
                    close()                                  # page may break before each part
                subs = item['subs']
                if single:
                    p = subs[0]
                    body = f"{p['lead']}\n{p['text']}" if p['lead'] else p['text']
                    add([num(), P(body, st_txt), '', mark(p['marks'])], (1, 2))
                    figs(p['figs'], False)
                elif len(subs) == 1:
                    p = subs[0]
                    body = f"{p['lead']}\n{p['text']}" if p['lead'] else p['text']
                    add([num(), P(f"({item['label']})", st_txt), P(body, st_txt), mark(p['marks'])])
                    figs(p['figs'], True)
                else:
                    add([num(), P(f"({item['label']})", st_txt), P(item['lead'], st_txt), ''])
                    for p in subs:
                        sub_body = f"{p['sub_lead']}\n{p['text']}" if p['sub_lead'] else p['text']
                        sub = Table([[P(f"({p['label']})", st_txt), P(sub_body, st_txt)]],
                                    colWidths=[C_SUB, C_TXT - C_SUB])
                        sub.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'),
                                                 ('LEFTPADDING', (0, 0), (-1, -1), 0),
                                                 ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                                                 ('TOPPADDING', (0, 0), (-1, -1), 0),
                                                 ('BOTTOMPADDING', (0, 0), (-1, -1), 0)]))
                        add(['', '', sub, mark(p['marks'])])
                        figs(p['figs'], True)
            if not single:
                add(['', P(f"[Total: {g['marks']} marks]", st_total), '', ''], (1, 3))
            close()
            return chunks

        frame_h = PAGE_H - doc.topMargin - doc.bottomMargin

        def height(flows):
            return sum(f.wrap(WIDTH, frame_h)[1] for f in flows)

        for sec in layout['sections'] or [None]:
            groups = sec['groups'] if sec else layout['groups']
            if sec:
                head = Table([[P(f"SECTION {sec['letter']}", st_sect),
                               P(f"{sec['name']}  ·  {sec['marks']} mark{'s' if sec['marks'] != 1 else ''}", style('sn', alignment=2,
                                 fontSize=10, textColor=MUTED, leading=16))]],
                             colWidths=[WIDTH * 0.35, WIDTH * 0.65])
                head.setStyle(TableStyle([('LINEBELOW', (0, 0), (-1, 0), 1, INK),
                                          ('LEFTPADDING', (0, 0), (-1, -1), 0),
                                          ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                                          ('VALIGN', (0, 0), (-1, -1), 'BOTTOM')]))
                story.append(CondPageBreak(120))
            for i, g in enumerate(groups):
                chunks = q_chunks(g)
                lead_in = [head, Spacer(1, 10)] if sec and i == 0 else []   # never strand a heading
                if height(lead_in + chunks) <= 0.4 * frame_h:
                    # short question: keep it whole
                    story.append(KeepTogether(lead_in + chunks + [Spacer(1, 14)]))
                else:
                    # long question: may continue on the next page, but only between parts
                    story.append(KeepTogether(lead_in + chunks[:1]))
                    story += [KeepTogether([c]) for c in chunks[1:]]
                    story.append(Spacer(1, 14))

        story += [Spacer(1, 10), P('END OF QUESTION PAPER', st_end)]
        doc.build(story, canvasmaker=NumberedCanvas)
        return filename, file_path, info


_LABELS = 'abcdefghijklmnopqrstuvwxyz'
_ROMAN_LABELS = _ROMAN


def _school_name():
    try:
        from models import AppSetting
        return AppSetting.get('school_name') or 'ResearchNest'
    except Exception:
        return 'ResearchNest'


def duration_text(minutes: int) -> str:
    h, m = divmod(int(minutes or 0), 60)
    out = []
    if h:
        out.append(f"{h} hour{'s' if h != 1 else ''}")
    if m:
        out.append(f"{m} minute{'s' if m != 1 else ''}")
    return ' '.join(out) or '0 minutes'


def paper_layout(questions, by_unit=False):
    """Arrange selected questions like a real paper.

    Parts that came from the same question (same document, same parent stem)
    become one numbered question: the stem printed once, the parts relabelled
    (a), (b)… and figures shared by every part shown under the stem.
    Returns {'groups': [...], 'sections': [...]} (sections only when by_unit).
    """
    groups, index = [], {}
    for q in questions:
        stem, _, own = (q.question_text or '').rpartition('\n')
        stem, own = stem.strip(), own.strip()
        root = re.match(r'\d+', q.question_number or '')
        # parts of the same original question (same paper, same top-level number)
        key = (q.document_id, root.group()) if q.document_id and root and \
            (stem or q.question_number != root.group()) else None
        figs = [{'path': p, 'qid': q.id, 'idx': i} for i, p in enumerate(_image_list(q.image_paths))]
        g = index.get(key) if key else None
        if g is None:
            g = {'stem': '', 'stem_figs': [], 'parts': [], 'marks': 0,
                 'unit': q.unit, 'unit_order': (q.unit.order_index if q.unit else 10 ** 6, q.unit_id or 0)}
            groups.append(g)
            if key:
                index[key] = g
        g['parts'].append({'q': q, 'text': own, 'full_stem': stem, 'lead': '',
                           'marks': q.marks or 0, 'figs': figs})
        g['marks'] += q.marks or 0

    def _order(part):
        # 5(b)(iv) -> (5, 2, 4): keep parts in the paper's original order
        m = re.match(r'(\d+)(?:\(([a-z])\))?(?:\(([ivx]+)\))?', part['q'].question_number or '')
        if not m:
            return (0, 0, 0)
        roman = _ROMAN.index(m.group(3)) + 1 if m.group(3) in _ROMAN else 0
        return (int(m.group(1)), ord(m.group(2)) - 96 if m.group(2) else 0, roman)

    for g in groups:
        g['parts'].sort(key=_order)
        stems = [p['full_stem'] for p in g['parts']]
        shared = os.path.commonprefix(stems) if all(stems) else ''
        if shared and shared not in stems:
            # cut back to a sentence (or at least a word) boundary
            cut = max(shared.rfind('. '), shared.rfind('? '), shared.rfind(': '))
            shared = shared[:cut + 1] if cut > 0 else shared[:shared.rfind(' ')] if ' ' in shared else ''
        g['stem'] = shared.strip()
        for part in g['parts']:
            part['lead'] = part['full_stem'][len(shared):].strip()
        if g['stem']:
            first = [f['path'] for f in g['parts'][0]['figs']]
            common = [p for p in first if all(p in [f['path'] for f in part['figs']] for part in g['parts'])]
            g['stem_figs'] = [f for f in g['parts'][0]['figs'] if f['path'] in common]
            for part in g['parts']:
                part['figs'] = [f for f in part['figs'] if f['path'] not in common]
        # rebuild the nesting: consecutive parts sharing a lead become one
        # lettered part whose lead is printed once, with (i), (ii)… sub-parts
        items = []
        for part in g['parts']:
            part['sub_lead'] = ''
            m = re.match(r'\d+\(([a-z])\)\(', part['q'].question_number or '')
            letter = m.group(1) if m else None          # set only for sub-parts like 5(b)(iv)
            prev = items[-1] if items else None
            if letter and prev and prev['letter'] == letter:
                # same original part: its lead is printed once; extra text stays with the sub-part
                if part['lead'].startswith(prev['lead']):
                    part['sub_lead'] = part['lead'][len(prev['lead']):].strip()
                else:
                    part['sub_lead'] = part['lead']
                prev['subs'].append(part)
            else:
                items.append({'lead': part['lead'], 'subs': [part], 'letter': letter})
        for i, item in enumerate(items):
            item['label'] = _LABELS[i] if i < len(_LABELS) else str(i + 1)
            item['marks'] = sum(p['marks'] for p in item['subs'])
            for j, part in enumerate(item['subs']):
                part['label'] = _ROMAN[j] if j < len(_ROMAN) else str(j + 1)
        g['items'] = items

    sections = []
    if by_unit:
        groups.sort(key=lambda g: g['unit_order'])
        for g in groups:
            uid = g['unit_order'][1]
            if not sections or sections[-1]['unit_id'] != uid:
                sections.append({'unit_id': uid, 'name': g['unit'].name if g['unit'] else 'General',
                                 'groups': [], 'marks': 0,
                                 'letter': chr(ord('A') + len(sections)) if len(sections) < 26 else str(len(sections) + 1)})
            sections[-1]['groups'].append(g)
            sections[-1]['marks'] += g['marks']
    for n, g in enumerate(groups, 1):
        g['number'] = n
    return {'groups': groups, 'sections': sections}


_FONT_CACHE = []


def _pdf_fonts():
    """(regular, bold) font names. DejaVu Sans covers maths symbols, Greek and
    super/subscripts (∫ √ ∑ ≤ π θ x² H₂O); Helvetica would print them as boxes."""
    if _FONT_CACHE:
        return _FONT_CACHE[0]
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.fonts import addMapping
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'fonts')
    try:
        pdfmetrics.registerFont(TTFont('DejaVuSans', os.path.join(here, 'DejaVuSans.ttf')))
        pdfmetrics.registerFont(TTFont('DejaVuSans-Bold', os.path.join(here, 'DejaVuSans-Bold.ttf')))
        addMapping('DejaVuSans', 0, 0, 'DejaVuSans')
        addMapping('DejaVuSans', 1, 0, 'DejaVuSans-Bold')
        addMapping('DejaVuSans', 0, 1, 'DejaVuSans')
        addMapping('DejaVuSans', 1, 1, 'DejaVuSans-Bold')
        result = ('DejaVuSans', 'DejaVuSans-Bold')
    except Exception:
        result = ('Helvetica', 'Helvetica-Bold')
    _FONT_CACHE.append(result)
    return result


def _pdf_figure(path, Image, max_w=380, max_h=230):
    """A figure at its natural printed size (crops are rendered at 150 dpi),
    shrunk to fit but never blown up."""
    if not path or not os.path.exists(path):
        return None
    try:
        pix = fitz.Pixmap(path)
        w, h = pix.width * 72 / 150, pix.height * 72 / 150
        scale = min(1.0, max_w / w, max_h / h)
        img = Image(path, width=w * scale, height=h * scale)
        img.hAlign = 'LEFT'
        return img
    except Exception:
        return None


def _image_list(raw):
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return val if isinstance(val, list) else [str(val)]
    except (TypeError, ValueError):
        return [raw]
