import json
import threading
from urllib.request import Request, urlopen
from media_review.api_server import ReviewAPIServer
from media_review.config import ReviewConfig


def test_history_endpoint(tmp_path):
    for ident, date, status in [('a'*16, '2025-01-01T00:00:00+00:00', 'completed'), ('b'*16, '2026-01-01T00:00:00+00:00', 'interrupted')]:
        run = tmp_path / ident / 'fast-ollama'
        run.mkdir(parents=True)
        (run / 'manifest.json').write_text(json.dumps({'source_name': ident + '.pdf'}), encoding='utf-8')
        (run / 'run_state.json').write_text(json.dumps({'status': status}), encoding='utf-8')
        (run / 'result.json').write_text(json.dumps({'meta': {'finished_at': date}, 'observations': [{}, {}]}), encoding='utf-8')
        (run / 'final_review.md').write_text('report', encoding='utf-8')
    titled = tmp_path / ('c' * 16) / 'fast-codex'
    titled.mkdir(parents=True)
    (titled / 'manifest.json').write_text(json.dumps({'source_name': 'original.pdf'}), encoding='utf-8')
    (titled / 'pre.json').write_text(json.dumps({'title': '\ub17c\ubb38\uc5d0\uc11c \ucd94\ucd9c\ud55c \uc81c\ubaa9'}), encoding='utf-8')
    (titled / 'run_state.json').write_text(json.dumps({'status': 'reader'}), encoding='utf-8')
    legacy = tmp_path / ('d' * 16) / 'fast-claude'
    legacy.mkdir(parents=True)
    (legacy / 'manifest.json').write_text(json.dumps({'source_name': 'upload.pdf'}), encoding='utf-8')
    (legacy / 'run_state.json').write_text(json.dumps({'status': 'interrupted'}), encoding='utf-8')
    server = ReviewAPIServer(0, ReviewConfig(output_root=tmp_path))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        req = Request('http://127.0.0.1:%d/api/history' % server.server_port, headers={'Authorization': 'Bearer ' + server.token})
        with urlopen(req) as response:
            rows = json.load(response)
        ordered = [row['id'][:1] for row in rows]
        assert ordered.index('b') < ordered.index('a')
        assert set(ordered) == {'a', 'b', 'c', 'd'}
        by_id = {row['id'][:1]: row for row in rows}
        assert by_id['b']['status'] == 'interrupted'
        assert by_id['a']['status'] == 'done' and by_id['a']['findings'] == 2
        assert by_id['a']['title'] == 'a'*16 + '.pdf' and by_id['a']['available']
        assert by_id['c']['title'] == '\ub17c\ubb38\uc5d0\uc11c \ucd94\ucd9c\ud55c \uc81c\ubaa9'
        assert by_id['c']['source_name'] == 'original.pdf'
        assert by_id['c']['status'] == 'interrupted' and not by_id['c']['available']
        assert by_id['d']['title'] == '\uc81c\ubaa9 \ubbf8\ud655\uc778'
        assert by_id['d']['status'] == 'interrupted' and not by_id['d']['available']
    finally:
        server.shutdown(); server.server_close(); thread.join()


def test_history_page_connected():
    from media_review.api_server import WEB_ROOT, _STATIC
    html = (WEB_ROOT / 'index.html').read_text(encoding='utf-8')
    script = (WEB_ROOT / 'history.js').read_text(encoding='utf-8')
    assert 'view-history' in html and 'history-search' in html
    assert '/history.js' in _STATIC and '/api/history' in script
    assert 'row.title' in script and 'open(row)' in script
