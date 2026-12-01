"""Deterministic, conservative fault injection for extracted papers (PDF text)."""
import argparse
import json
import random
import re
import unicodedata
from pathlib import Path

TYPES = ('sample_size', 'intercoder_reliability', 'ethics_approval', 'numeric_mismatch',
         'conclusion_overclaim', 'unanswered_rq', 'missing_reference')

RQ_LINE = '\nRQ999: How does the intervention affect long-term societal outcomes?'
FAKE_CITE = 'Hartmann & Osei, 2018'
# A line starting like this is never joined onto the previous line.
_BLOCK_START = re.compile(r'(?i)^(?:table\s*\d|fig(?:ure|\.)\s*\d|rq\s*\d|references?\b|bibliography\b|'
                          r'\[\d+\]|\d+(?:\.\d+)*\.?\s+[A-Z][a-z])')
_SENT_SPLIT = re.compile(r'(?<=[.!?])\s+(?=[A-Z(\["“])')
_ABBREV = re.compile(r'(?:\bet al|\be\.g|\bi\.e|\bcf|\bvs|\bFig|\bFigs|\bEq|\bNo|\bDr|\bProf|\bMr|\bMrs|\bMs|'
                     r'\bapprox|\bca|\bSt|\bInc|\bLtd|\bCo|\bU\.S|\bU\.K|\b[A-Z])\.$')
_REF_HEADING = re.compile(r'(?im)^\s*(?:\d+\.?\s+)?(?:references|bibliography|reference list|works cited)\s*$')

PAT = {
    'sample_size': r'\bsample\b|\bn ?= ?\d|\b\d[\d,]*\s+(?:participants|respondents|subjects|videos|articles|'
                   r'interviews|posts|transcripts|cases)\b',
    'intercoder_reliability': r'inter[- ]?(?:coder|rater)|kappa|krippendorff|independently cod|double[- ]cod|'
                              r'cod(?:ing|ed) (?:scheme|frame|manual)',
    'ethics_approval': r'\bethic(?:s|al)\b.{0,60}(?:approv|committee|board|waiver|consent)|\bIRB\b|'
                       r'institutional review|waiver',
    'conclusion_overclaim': r'\b(?:may|might|could)\s+(?:be\s+)?[a-z]+|\bsuggest(?:s|ed)?\b',
}
_STAT = re.compile(r'(?<![\w.\-/])(\d+(?:\.\d+)?)%|\bn ?= ?(\d+)|(?<![\w.\-/])(\d{1,3}(?:,\d{3})+)(?![\w\-])')
_TABLE_NUM = re.compile(r'(?<![\w.\-/])\d+(?:\.\d+)?(?![\w\-]|\.\d)')


def unwrap(text):
    """Rejoin hard line wraps of PDF-extracted text and collapse runs of spaces."""
    out = []
    for line in text.split('\n'):
        line = re.sub(r'\s+', ' ', line).strip()
        if (out and out[-1] and line and len(out[-1]) >= 35 and not re.search(r'[.!?:]$', out[-1])
                and not _BLOCK_START.match(line) and not _REF_HEADING.match(out[-1])):
            out[-1] += ' ' + line
        else:
            out.append(line)
    return '\n'.join(out)


def _translit(c):
    c = c.replace('Đ', 'D').replace('đ', 'd')
    return ''.join(x for x in unicodedata.normalize('NFKD', c) if not unicodedata.combining(x))


def cp1252_safe(s):
    """Map characters outside Windows-1252 to ASCII look-alikes ('?' as last resort)."""
    out = []
    for c in s:
        try:
            c.encode('cp1252')
            out.append(c)
        except UnicodeEncodeError:
            t = _translit(c)
            out.append(t if t and t.isascii() else '?')
    return ''.join(out)


def body_limit(pages):
    """(page index, offset) where the reference list starts; (len(pages), 0) if none."""
    for p, text in enumerate(pages):
        m = _REF_HEADING.search(text)
        if m:
            return p, m.start()
    return len(pages), 0


def split_sentences(line):
    """Yield (start, end) of sentences in one line; skips splits after abbreviations and initials."""
    spans, start = [], 0
    for m in _SENT_SPLIT.finditer(line):
        if _ABBREV.search(line[start:m.start()]):
            continue
        spans.append((start, m.start()))
        start = m.end()
    spans.append((start, len(line)))
    return spans


def sents(pages, pat, minlen=25, pages_from=0, body_only=True):
    lim_p, lim_o = body_limit(pages) if body_only else (len(pages), 0)
    found = []
    for p, text in enumerate(pages):
        if p < pages_from or p > lim_p:
            continue
        pos = 0
        for line in text.split('\n'):
            ls = pos
            pos += len(line) + 1
            if p == lim_p and ls >= lim_o:
                continue
            for a, b in split_sentences(line):
                s = line[a:b]
                if len(s) >= minlen and re.search(pat, s, re.I):
                    found.append((p, ls + a, ls + b, s))
    return found


def _bump(value, delta):
    decimals = len(value.split('.')[1]) if '.' in value else 0
    return '%.*f' % (decimals, float(value) + delta)


def _numeric_candidates(pages):
    """Statistics (percent, n=, thousands counts) and table-row values; never ids, years or names."""
    out = []
    for p, s, e, t in sents(pages, r'\d', minlen=20):
        in_table = bool(re.match(r'(?i)\s*table\s*\d', t))
        for x in _STAT.finditer(t):
            g = x.lastindex
            v = x.group(g)
            if g == 1:
                new = '%g' % (float(v) + 7) if float(v) + 7 < 100 else None
            elif g == 2:
                new = str(int(v) + 7)
            else:
                n = int(v.replace(',', ''))
                new = '{:,}'.format(n + max(7, n // 7))
            if new:
                out.append((p, s, e, t, t[:x.start(g)] + new + t[x.end(g):]))
        if in_table:
            label_end = re.match(r'(?i)\s*table\s*\d+', t).end()
            for x in _TABLE_NUM.finditer(t, label_end):
                v = x.group()
                if '.' not in v and 1900 <= int(v) <= 2099:
                    continue
                if _STAT.search(t[max(0, x.start() - 2):x.end() + 2]):
                    continue
                out.append((p, s, e, t, t[:x.start()] + _bump(v, 1) + t[x.end():]))
    return out


def _citation_style(pages):
    lim_p, lim_o = body_limit(pages)
    body = '\n'.join(pages[:lim_p] + ([pages[lim_p][:lim_o]] if lim_p < len(pages) else []))
    numbered = len(re.findall(r'\[\d+(?:[,–\-]\s*\d+)*\]', body))
    author_year = len(re.findall(r'\([^()]*[A-Z][A-Za-z\-]+[^()]*\b(?:19|20)\d{2}[a-z]?\)', body))
    return 'numbered' if numbered > author_year else 'author_year'


def _reference_removals(pages):
    """Author-year reference-list entries whose author is also cited earlier in the body."""
    out = []
    lim_p, lim_o = body_limit(pages)
    if lim_p >= len(pages):
        return out
    for p in range(lim_p, len(pages)):
        start = lim_o if p == lim_p else 0
        text = pages[p]
        before = '\n'.join(pages[:p] + [text[:start]])
        for m in re.finditer(r'(?m)^[ \t]*([A-Z][A-Za-z\-]+),[^\n]*\b((?:19|20)\d{2})[a-z]?\b[^\n]*$', text[start:]):
            author, year = m.group(1), m.group(2)
            if re.search(r'\b' + re.escape(author) + r'\b[^\n]{0,60}\b' + year + r'\b', before):
                out.append((p, start + m.start(), start + m.end(), m.group().strip(), ''))
    return out


def _fabricated_citations(pages):
    """Append an in-text citation that has no matching reference-list entry."""
    style = _citation_style(pages)
    out = []
    for p, s, e, t in sents(pages, r'.', minlen=60, pages_from=0):
        if p >= max(1, len(pages) // 2 + 1) or not t.endswith('.'):
            continue
        cite = ' [999]' if style == 'numbered' else ' (%s)' % FAKE_CITE
        out.append((p, s, e, t, t[:-1] + cite + '.'))
    return out


def candidates(kind, pages):
    n = len(pages)
    if kind in ('sample_size', 'intercoder_reliability', 'ethics_approval'):
        return [(p, s, e, t, '') for p, s, e, t in sents(pages, PAT[kind])]
    if kind == 'conclusion_overclaim':
        def build(rows):
            c = []
            for p, s, e, t in rows:
                ch = re.sub(r'\b(?:may|might|could)\s+(?:be\s+)?', 'will certainly ', t, count=1, flags=re.I)
                if ch == t:
                    ch = re.sub(r'\bsuggest(s|ed)?\b',
                                lambda m: 'prove' + ('s' if m.group(1) == 's' else 'd' if m.group(1) == 'ed' else ''),
                                t, count=1, flags=re.I)
                if ch != t:
                    c.append((p, s, e, t, ch))
            return c
        late = build(sents(pages, PAT[kind], pages_from=n // 2))
        return late or build(sents(pages, PAT[kind]))
    if kind == 'numeric_mismatch':
        return _numeric_candidates(pages)
    if kind == 'unanswered_rq':
        c = []
        for p, text in enumerate(pages[:4]):
            for m in re.finditer(r'(?im)^.*\b(?:RQ\s*\d+|research question\s*\d+)\b[^\n]*$', text):
                c.append((p, m.start(), m.end(), m.group(), m.group() + RQ_LINE))
        if not c:
            for p, s, e, t in sents(pages, r'\b(?:aim|objective|purpose|we (?:explore|examin|investigat|analys))'):
                if p <= 3 and not re.search(r'(?i)open access|licen|funded|grant', t):
                    c.append((p, s, e, t, t + RQ_LINE))
        return c
    if kind == 'missing_reference':
        return _reference_removals(pages) or _fabricated_citations(pages)
    return []


def inject(pages, enabled=TYPES, seed=0, fold=True):
    """Return (mutated pages, answer key). Pages are line-unwrapped (and cp1252-folded when `fold`) first."""
    pages = [unwrap(p) for p in pages]
    folded = []
    if fold:
        safe = [cp1252_safe(p) for p in pages]
        folded = [i + 1 for i, (a, b) in enumerate(zip(pages, safe)) if a != b]
        pages = safe
    rng = random.Random(seed)
    key, used = [], []
    for kind in enabled:
        pool = [c for c in candidates(kind, pages) if c[3] not in used and c[4] not in used]
        if not pool:
            continue
        page, _, _, before, after = rng.choice(pool)
        idx = pages[page].find(before)
        if idx < 0:
            continue
        end = idx + len(before)
        if after == '' and pages[page][end:end + 1] == ' ':
            end += 1  # deleted sentence: also drop the separating space
        pages[page] = pages[page][:idx] + after + pages[page][end:]
        used.append(before)
        key.append(dict(type=kind, page=page + 1, original=before, changed=after))
    done = {x['type'] for x in key}
    return pages, {'seed': seed, 'enabled': list(enabled), 'injections': key,
                   'not_injected': [t for t in enabled if t not in done],
                   'transliterated_pages': folded}


def write_pdf(pages, path):
    # Base-14 Helvetica with WinAnsi: pypdf (the only PDF dependency) cannot embed a Unicode font.
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    import textwrap
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica'), NameObject('/Encoding'): NameObject('/WinAnsiEncoding')}))
    for text in pages:
        text.encode('cp1252')
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        lines = []
        for line in text.splitlines():
            lines.extend(textwrap.wrap(line, 95, replace_whitespace=False, drop_whitespace=False) or [''])
        # Tiny font and dynamic leading preserve all text on its original page.
        leading = min(10, 740 / max(1, len(lines)))
        commands = ['BT /F1 8 Tf 36 756 Td']
        for line in lines:
            raw = line.encode('cp1252').hex().upper()
            commands.append('<%s> Tj 0 -%s Td' % (raw, leading))
        commands.append('ET')
        stream = DecodedStreamObject()
        stream.set_data('\n'.join(commands).encode('ascii'))
        page[NameObject('/Contents')] = writer._add_object(stream)
    with Path(path).open('wb') as f:
        writer.write(f)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('input', type=Path)
    ap.add_argument('output', type=Path)
    ap.add_argument('--seed', type=int, default=0)
    ap.add_argument('--types', nargs='+', choices=TYPES, default=list(TYPES))
    ap.add_argument('--keep-unicode', action='store_true',
                    help='do not fold characters outside Windows-1252 to ASCII; the PDF is then skipped if needed')
    args = ap.parse_args()
    if args.input.suffix.lower() == '.pdf':
        from pypdf import PdfReader
        pages = [p.extract_text() or '' for p in PdfReader(str(args.input)).pages]
    else:
        data = json.loads(args.input.read_text(encoding='utf-8'))
        pages = data.get('pages') if isinstance(data, dict) else data
        if not isinstance(pages, list) or not all(isinstance(p, str) for p in pages):
            ap.error('JSON must be a list of page strings or {"pages": [...]}')
    pages, key = inject(pages, args.types, args.seed, fold=not args.keep_unicode)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / 'pages.json').write_text(json.dumps(pages, ensure_ascii=False, indent=2), encoding='utf-8')
    (args.output / 'answer_key.json').write_text(json.dumps(key, ensure_ascii=False, indent=2), encoding='utf-8')
    pdf_path = args.output / 'mutated.pdf'
    try:
        for page in pages:
            page.encode('cp1252')  # validate first so a partial PDF is never emitted
        write_pdf(pages, pdf_path)
    except UnicodeEncodeError:
        if pdf_path.exists():
            pdf_path.unlink()
        print('PDF unavailable: text contains characters outside Windows-1252; pages.json retained.')
    if key['not_injected']:
        print('not injected (no eligible text): ' + ', '.join(key['not_injected']))


if __name__ == '__main__':
    main()
