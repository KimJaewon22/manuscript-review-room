"""Locks in the first-screen redesign and the result-screen verdict card.

These are static checks on the shipped HTML/CSS/JS (the page has no build
step), so a later edit cannot silently bring back the problems that made the
old screen hard to use for a non-programmer.
"""
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "media_review" / "web"
HTML = (WEB / "index.html").read_text(encoding="utf-8")
CSS = (WEB / "app.css").read_text(encoding="utf-8")
JS = (WEB / "app.js").read_text(encoding="utf-8")

# Every id the script reads at start-up must still exist, or the page breaks.
NEEDED_IDS = [
    "login-claude", "login-codex", "login-claude-state", "login-codex-state",
    "python-check", "cli-check", "setup", "pdf", "drop", "drop-main", "drop-sub",
    "backends", "backend-note", "usage-note", "cross-full-row", "cross-full",
    "tier", "target-journal", "fields", "pdf-parser-odl", "graph-row", "orchestrator-graph", "chief", "consent",
    "consent-co", "consent-who", "consent-box", "form-error", "start",
    "history-open", "appbar-home", "plan", "plan-summary",
    "verdict-card", "verdict-title", "verdict-counts", "verdict-go",
]


def test_every_id_the_script_needs_exists_exactly_once():
    ids = re.findall(r'\bid="([^"]+)"', HTML)
    for name in NEEDED_IDS:
        assert ids.count(name) == 1, name
    assert len(ids) == len(set(ids)), "duplicate ids"
    # the script must not look up ids that no longer exist
    referenced = set(re.findall(r'\$\("([a-z0-9-]+)"\)', JS))
    missing = sorted(i for i in referenced if i not in ids and not i.startswith("m-"))
    assert not missing, missing


def test_upload_and_start_button_are_in_the_main_card_not_a_sidebar():
    assert 'class="rail"' not in HTML and ".rail" not in CSS
    form = HTML[HTML.index('<form id="setup"'):HTML.index("</form>")]
    for needed in ('id="drop"', 'id="start"', 'id="consent"', 'id="login-claude"'):
        assert needed in form, needed
    # the big upload area comes before everything else in the card
    assert form.index('id="drop"') < form.index('id="login-claude"') < form.index('id="start"')


def test_settings_are_collapsed_behind_a_one_line_summary():
    assert re.search(r'<details class="plan" id="plan">(?!.*open)', HTML)
    assert "planSummary(" in JS and 'MODE_TIME' in JS


def test_intro_text_does_not_contradict_itself_or_the_defaults():
    intro = HTML[HTML.index('id="view-intro"'):HTML.index('id="view-progress"')]
    assert "3~5분" not in HTML                      # old, wrong estimate
    assert "5~8분" in intro
    assert "총괄 편집장이 검토 계획을 정합니다" not in HTML + JS  # chief is off by default
    assert "총괄 편집장 추가" in HTML                # still available as an option


def test_connected_accounts_show_a_check_not_a_greyed_button():
    assert "✓ 연결됨" in JS and "button.hidden = ready" in JS
    assert "연결하기" in HTML
    assert "Claude로 로그인" not in HTML and "ChatGPT로 로그인" not in HTML  # old greyed buttons


def test_consent_states_the_key_fact_in_the_checkbox_itself():
    consent = HTML[HTML.index('id="consent"'):HTML.index('id="form-error"')]
    assert "서버로 전송" in consent and 'id="consent-who"' in consent
    assert "처리 방식 자세히 보기" in consent       # long text stays available, folded


def test_result_has_a_verdict_card_fed_by_real_data():
    assert 'class="verdict"' in HTML
    assert "renderVerdict(r, state.markdown)" in JS
    for label, css in (("소폭 수정", "v-ok"), ("대폭 수정", "v-imp"), ("재검토 권고", "v-crit")):
        assert '"%s": "%s"' % (label, css) in JS
        assert css in CSS
    # the card's button jumps to the findings list filtered to major findings
    assert 'selectTab("tab-obs", true)' in JS


def test_empty_chief_tab_is_hidden_and_keyboard_nav_skips_it():
    assert '$("tab-chief").hidden = !chief.length' in JS
    assert "TABS.filter(function (t) { return !$(t).hidden; })" in JS
    assert "!$(saved).hidden" in JS


def test_download_is_named_after_the_manuscript():
    assert "_검토결과.md" in JS
    assert 'a.download = "review.md"' not in JS


def test_touch_targets_and_motion_preferences_are_handled():
    assert "@media (pointer: coarse)" in CSS and "min-height: 44px" in CSS
    assert "prefers-reduced-motion" in CSS
    reduced = CSS[CSS.index("@media (prefers-reduced-motion"):]
    assert ".view.intro .hero" in reduced and "animation: none" in reduced
    assert ".hint:empty { display: none; }" in CSS


def test_screen_counts_severity_by_the_same_rule_as_the_report():
    """The report sentence counts a 'major' whose confidence dropped below medium as minor
    (and the verdict ignores it). The list, filter and verdict card must do the same, or the
    same finding reads 'major' in one place and 'minor' in another."""
    agent = (WEB.parent / "agents" / "editor_agent.py").read_text(encoding="utf-8")
    assert 'o.severity == "major" and o.confidence in {"high", "medium"}' in agent
    assert 'o.severity == "major" and o.confidence not in {"high", "medium"}' in agent
    assert 'o.severity === "major" && o.confidence !== "high" && o.confidence !== "medium"' in JS
    assert "normalizeSeverity(state.result)" in JS
    assert "경미로 분류" in JS                       # the reader is told why it was lowered


def test_users_are_advised_to_turn_off_retention_and_training_in_their_accounts():
    doc = (WEB.parents[1] / "docs" / "START_HERE_ko.md").read_text(encoding="utf-8")
    security = (WEB.parents[1] / "SECURITY.md").read_text(encoding="utf-8")
    consent = HTML[HTML.index('id="consent"'):HTML.index('id="form-error"')]
    # visible next to the consent checkbox, not only inside the folded text
    assert consent.index("consent-tip") < consent.index("consent-more")
    assert "보관·모델 학습 활용을 꺼 두세요" in consent
    for text in (consent, doc):
        assert "Improve the model for everyone" in text and "Help improve Claude" in text
    assert "앞으로의 대화에만" in doc and "앞으로의 대화에만" in consent
    assert "꺼 두도록 권고" in security
