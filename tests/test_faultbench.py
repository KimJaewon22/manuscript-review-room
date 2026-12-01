import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'tools' / 'faultbench'


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + '.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def test_injection_and_pdf_round_trip(tmp_path):
    from pypdf import PdfReader
    inject = module('inject')
    pages = ['The sample size was 25 participants. Intercoder reliability was high. Ethics approval was obtained.\nTable 1: 25 participants\nRQ1: What happened?\nThe intervention may improve outcomes. Smith (2020) found similar results.', 'References\nSmith, A. (2020). A synthetic paper.']
    changed, key = inject.inject(pages, seed=3)
    assert changed == inject.inject(pages, seed=3)[0]
    assert len(key['injections']) == 7
    for item in key['injections']:
        assert item['original'] != item['changed']
    path = tmp_path / 'mutated.pdf'
    inject.write_pdf(changed, path)
    extracted = [p.extract_text() for p in PdfReader(path).pages]
    assert len(extracted) == 2
    assert 'RQ999' in extracted[0]


def test_score_distinguishes_detection_page_and_unmatched():
    score = module('score')
    key = {'injections': [{'type': 'sample_size', 'page': 2}]}
    result = score.score([{'claim': 'sample size missing', 'pages': [1]}, {'claim': 'grammar issue', 'pages': [2]}], key)
    assert result['by_type']['sample_size']['detection_rate'] == 0
    assert result['by_type']['sample_size']['type_only'] == 1
    assert result['by_type']['sample_size']['page_match_rate'] == 0
    assert result['unmatched_observation_count'] == 1


REAL_LIKE = [
    'Abstract\nThis study aims to examine how news framing\naffects vaccine attitudes among adults in Vietnam during COVID-19.\n',
    'Methods\nWe collected 1,240 articles from 2020 to 2021 (COVID-19 period). Two coders independently coded\n'
    'a random subset, and Cohen’s kappa was 0.78 for the main frame. The sample was drawn from\nfour outlets, see e.g. Fig. 2 for details. '
    'Research Ethics Committee approval was obtained.\nTable 2 Share of frames 41.5% 12.0%\n'
    'The vaccine Đồng campaign may be effective, as suggested by prior work [1].\n',
    'Discussion\nThese results may be generalised to other countries and suggest broad effects of framing on uptake in the population.\n'
    'References\n[1] Smith A. Framing. J Comm. 2019.\n[2] Lee B. Media. 2020.\n',
]


def test_real_like_pdf_text_injects_all_types_safely():
    inject = module('inject')
    for seed in range(8):
        pages, key = inject.inject(REAL_LIKE, seed=seed)
        assert key['not_injected'] == [], (seed, key['not_injected'])
        joined = '\n'.join(pages)
        assert 'COVID-19' in joined and 'COVID-20' not in joined
        assert '2020 to 2021' in joined or any(i['original'].startswith('We collected') for i in key['injections'])
        ref = [i for i in key['injections'] if i['type'] == 'missing_reference'][0]
        assert ref['changed'].endswith('[999].')
        assert [i for i in key['injections'] if i['type'] == 'unanswered_rq'][0]['page'] == 1
        assert key['transliterated_pages'] == [2]
        for page in pages:
            page.encode('cp1252')
        assert inject.inject(REAL_LIKE, seed=seed)[0] == pages


def test_sentence_split_protects_decimals_and_abbreviations():
    inject = module('inject')
    line = 'Kappa was 0.78 overall, see Smith et al. for details. A second sentence follows e.g. this one. Done here.'
    parts = [line[a:b] for a, b in inject.split_sentences(line)]
    assert parts == ['Kappa was 0.78 overall, see Smith et al. for details.',
                     'A second sentence follows e.g. this one.', 'Done here.']
    assert inject.unwrap('The sample was collected from many news\noutlets in the region.') == \
        'The sample was collected from many news outlets in the region.'


def test_author_year_reference_removed_or_fabricated():
    inject = module('inject')
    cited = ['Prior work (Kim, 2019) found a clear effect of framing on attitudes in similar samples.\n'
             'References\nKim, J. (2019). Framing. Journal.']
    _, key = inject.inject(cited, ['missing_reference'])
    assert key['injections'][0]['changed'] == '' and 'Kim' in key['injections'][0]['original']
    uncited = ['Framing shapes how audiences judge public health campaigns in many countries and settings today.\n'
               'References\nKim, J. (2019). Framing.']
    pages, key = inject.inject(uncited, ['missing_reference'])
    assert '(Hartmann & Osei, 2018)' in pages[0]


def test_score_reads_app_observations_format():
    score = module('score')
    key = {'injections': [{'type': 'sample_size', 'page': 2}, {'type': 'ethics_approval', 'page': 3},
                          {'type': 'numeric_mismatch', 'page': 1}]}
    obs = [{'severity': 'major', 'claim': 'The sample size is not stated', 'pages': [2], 'evidence_quote': '', 'impact': '', 'action': ''},
           {'severity': 'major', 'claim': 'No ethics approval reported', 'pages': [5], 'evidence_quote': '', 'impact': '', 'action': ''},
           {'severity': 'minor', 'claim': 'Awkward phrasing', 'pages': [1], 'evidence_quote': 'x', 'impact': '', 'action': ''},
           {'severity': 'strength', 'claim': 'Clear writing', 'pages': [1], 'evidence_quote': 'y', 'impact': '', 'action': ''}]
    r = score.score(obs, key)
    assert r['by_type']['sample_size']['page_match_rate'] == 1
    assert r['by_type']['ethics_approval']['type_only'] == 1
    assert r['by_type']['ethics_approval']['detection_rate'] == 0
    assert r['by_type']['numeric_mismatch']['detection_rate'] == 0
    assert r['overall']['injected'] == 3 and r['overall']['detected'] == 1 and r['overall']['page_matched'] == 1
    assert r['unmatched_observation_count'] == 1 and r['unmatched_observation_indices'] == [2]
    assert score.score({'observations': obs}, key) == r


def test_faultbench_score_korean_boundaries_and_proved_anchor():
    score = module('score')
    key = {'injections': [
        {'type': 'sample_size', 'page': 2, 'original': 'The sample included 245 participants.', 'changed': ''},
        {'type': 'conclusion_overclaim', 'page': 4,
         'original': 'may demonstrate an effect', 'changed': 'proved an effect'},
        {'type': 'numeric_mismatch', 'page': 5,
         'original': 'Table 2 reports 18%.', 'changed': 'Table 2 reports 25%.'},
    ]}
    observations = [
        {'claim': 'The sample size is missing; N=245.', 'pages': [2], 'evidence_quote': 'The sample included 245 participants.'},
        {'claim': '\ud45c\ubcf8 \uc218\uac00 \ubcf4\uace0\ub418\uc9c0 \uc54a\uc74c', 'pages': [2], 'evidence_quote': ''},
        {'claim': 'The results proved an effect beyond the study data.', 'pages': [4], 'evidence_quote': 'proved an effect'},
        {'claim': 'The table contains a discrepancy: 18% vs 25%.', 'pages': [5], 'evidence_quote': 'Table 2 reports 25%.'},
        {'claim': 'The table contains a discrepancy: 18% vs 25%.', 'pages': [6], 'evidence_quote': 'Table 2 reports 25%.'},
    ]
    result = score.score(observations, key)
    rows = {(row['type'], row['page']): row for row in result['per_injection']}
    assert rows[('sample_size', 2)]['detected']
    assert rows[('sample_size', 2)]['matched_observation_indices'] == [0]
    assert rows[('conclusion_overclaim', 4)]['detected']
    assert rows[('numeric_mismatch', 5)]['matched_observation_indices'] == [3]
    false_context = score.score([{'claim': '\ubaa9\ud45c \uc218\uc900 \ud45c\ub97c \uac80\ud1a0\ud55c\ub2e4', 'pages': [2]}], key)
    assert not false_context['per_injection'][0]['detected']


def test_faultbench_score_requires_exact_page_for_key_anchor():
    score = module('score')
    key = {'injections': [{'type': 'missing_reference', 'page': 3,
                           'original': 'The claim is supported.',
                           'changed': 'The claim is supported (Hartmann & Osei, 2018).'}]}
    wrong_page = {'claim': 'A cited reference is missing: Hartmann is not listed.', 'pages': [2]}
    result = score.score([wrong_page], key)
    assert result['overall']['type_only'] == 1
    assert result['overall']['detected'] == 0
