/* 원고 검토실 — 순수 JS, 외부 의존성 없음 */
(function () {
  "use strict";

  var TOKEN = (document.querySelector('meta[name="session-token"]') || {}).content || "";
  var MAX_BYTES = 100 * 1024 * 1024;
  var STAGES = [
    ["starting", "원고 확인"], ["chief_plan", "총괄 편집장 검토 계획"], ["specialists", "전문 검토"],
    ["editor", "최종 보고서"], ["chief_letter", "총괄 편집장 총평"], ["completed", "완료"]
  ];
  var STAGE_LABEL = { queued: "대기", failed: "실패" };
  STAGES.forEach(function (s) { STAGE_LABEL[s[0]] = s[1]; });
  var PRIORITIES = { critical: "치명적", important: "중요", optional: "선택" };
  var REVISION_TYPES = { rewrite: "다시 쓰기", supplementary_analysis: "보완 분석" };
  var SEVERITIES = { strength: "강점", major: "중대", minor: "경미", verify: "확인 필요" };
  var AGENTS = {
    argument: "원고 분석가", claim: "원고 분석가", theory: "이론·신규성 심사위원",
    novelty: "이론·신규성 심사위원", methods: "방법론·통계 심사위원", evidence: "방법론·통계 심사위원",
    industry: "미디어 분야 심사위원", editor: "편집 감수자", adversarial_audit: "편집 감수자",
    revision_suggestion: "편집 감수자", revision_check: "편집 감수자", chief: "총괄 편집장"
  };
  var BACKENDS = {
    cross: ["두 AI 함께 (권장)", "Claude와 ChatGPT가 단계를 나눠 검토합니다. 처리: Anthropic, OpenAI"],
    claude: ["Claude로 검토", "내 Claude 구독을 씁니다. 처리: Anthropic"],
    codex: ["ChatGPT로 검토", "내 ChatGPT 구독을 씁니다. 처리: OpenAI"],
    ollama: ["이 컴퓨터에서만 (실험적)", "외부로 보내지 않습니다. 품질은 낮습니다."]
  };
  var EXTERNAL = { cross: 1, claude: 1, codex: 1 };

  var $ = function (id) { return document.getElementById(id); };
  var state = {
    status: { ollama: true, claude: false, codex: false, cross: false },
    backend: "ollama", file: null, runId: null, name: "", timer: null,
    result: null, markdown: "", busy: false, fieldNames: {}, checking: true,
    setupPending: {}, setupConfirmed: false, setupPoll: null, statusRequest: false,
    backendManual: false
  };

  /* ---------- helpers ---------- */
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function show(id) {
    ["view-intro", "view-progress", "view-result", "view-history"].forEach(function (v) { $(v).hidden = v !== id; });
    document.body.setAttribute("data-view", id.replace("view-", ""));
    $("main").scrollTop = 0;
    window.scrollTo(0, 0);
  }
  function toast(message, bad) {
    var t = $("toast");
    t.textContent = message;
    t.className = "toast" + (bad ? " bad" : "");
    t.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(function () { t.hidden = true; }, 4200);
  }
  function humanError(status) {
    return {
      400: "입력 형식을 확인하세요.",
      401: "로컬 인증이 만료됐습니다. 앱을 다시 실행하세요.",
      404: "결과를 찾을 수 없습니다.",
      409: "검토가 진행 중입니다. 완료 후 다시 시도하세요.",
      413: "PDF가 너무 큽니다. 100MB 이하 파일을 선택하세요."
    }[status] || "요청을 처리하지 못했습니다.";
  }
  function api(method, path, body, headers) {
    var h = { Authorization: "Bearer " + TOKEN };
    if (headers) Object.keys(headers).forEach(function (k) { h[k] = headers[k]; });
    return fetch(path, { method: method, headers: h, body: body, cache: "no-store" }).then(function (r) {
      if (!r.ok) {
        // 서버가 보낸 한국어 안내(message)가 있으면 그것을, 없으면 상태 코드별 기본 문구를 쓴다.
        return r.json().catch(function () { return {}; }).then(function (body) {
          var err = new Error((body && body.message) || humanError(r.status));
          err.status = r.status;
          throw err;
        });
      }
      if (r.status === 204) return null;
      var type = r.headers.get("Content-Type") || "";
      return type.indexOf("application/json") === 0 ? r.json() : r.text();
    }, function () {
      var err = new Error("로컬 검토 서버에 연결할 수 없습니다. 앱을 다시 실행하세요.");
      err.status = 0;
      throw err;
    });
  }
  function duration(sec) {
    sec = Math.max(0, Math.round(sec || 0));
    return sec < 60 ? sec + "초" : Math.floor(sec / 60) + "분 " + (sec % 60) + "초";
  }
  // [p.3], [pp.8-9] 같은 쪽 근거를 텍스트 노드와 표시용 span으로 나눠 넣는다(innerHTML 없음).
  var CITE = /\[(pp?\.\s?[0-9][0-9,\s\-–p.]*)\]/g;
  function citeInto(node, text) {
    text = text || "";
    var last = 0, m;
    CITE.lastIndex = 0;
    while ((m = CITE.exec(text))) {
      if (m.index > last) node.appendChild(document.createTextNode(text.slice(last, m.index)));
      node.appendChild(el("span", "cite", m[0]));
      last = m.index + m[0].length;
    }
    if (last < text.length) node.appendChild(document.createTextNode(text.slice(last)));
    return node;
  }
  function save(key, value) { try { sessionStorage.setItem(key, value); } catch (e) { /* 저장 불가 환경 */ } }
  function load(key) { try { return sessionStorage.getItem(key); } catch (e) { return null; } }
  function drop(key) { try { sessionStorage.removeItem(key); } catch (e) { /* noop */ } }

  /* ---------- markdown (escape first, then format) ---------- */
  function esc(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function inline(s) {
    s = esc(s);
    s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^*\w])\*([^*\s][^*]*)\*(?!\w)/g, "$1<em>$2</em>");
    s = s.replace(/\[([^\]]+)\]\((?:[^)]*)\)/g, "$1");
    s = s.replace(/\[(pp?\.\s?[0-9][0-9,\s\-–p.]*)\]/g, '<span class="cite">[$1]</span>');
    return s;
  }
  function cells(line) {
    return line.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map(function (c) { return c.trim(); });
  }
  function renderMarkdown(text, extraDepth) {
    var lines = text.replace(/\r\n?/g, "\n").split("\n");
    var out = [], i = 0, para = [];
    function flush() {
      if (para.length) { out.push("<p>" + inline(para.join(" ")) + "</p>"); para = []; }
    }
    while (i < lines.length) {
      var line = lines[i], m;
      if (/^\s*```/.test(line)) {
        flush();
        var code = []; i++;
        while (i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i++]);
        i++;
        out.push("<pre><code>" + esc(code.join("\n")) + "</code></pre>");
        continue;
      }
      if (!line.trim()) { flush(); i++; continue; }
      if ((m = /^(#{1,6})\s+(.*)$/.exec(line))) {
        flush();
        var lvl = Math.min(m[1].length + (extraDepth || 0), 4);
        out.push("<h" + lvl + ">" + inline(m[2]) + "</h" + lvl + ">");
        i++; continue;
      }
      if (/^\s*([-*_])\s*(\1\s*){2,}$/.test(line)) { flush(); out.push("<hr>"); i++; continue; }
      if (/^\s*\|/.test(line) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
        flush();
        var head = cells(line); i += 2;
        var rows = [];
        while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(cells(lines[i++]));
        var t = '<div class="tablewrap"><table><thead><tr>' +
          head.map(function (c) { return "<th>" + inline(c) + "</th>"; }).join("") + "</tr></thead><tbody>";
        rows.forEach(function (r) {
          t += "<tr>" + r.map(function (c) { return "<td>" + inline(c) + "</td>"; }).join("") + "</tr>";
        });
        out.push(t + "</tbody></table></div>");
        continue;
      }
      if (/^\s*>/.test(line)) {
        flush();
        var quote = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) quote.push(lines[i++].replace(/^\s*>\s?/, ""));
        out.push("<blockquote>" + inline(quote.join(" ")) + "</blockquote>");
        continue;
      }
      if (/^\s*([-*]|\d+[.)])\s+/.test(line)) {
        flush();
        var ordered = /^\s*\d/.test(line), items = [];
        while (i < lines.length && /^\s*([-*]|\d+[.)])\s+/.test(lines[i])) {
          var im = /^(\s*)(?:[-*]|\d+[.)])\s+(.*)$/.exec(lines[i]);
          items.push({ depth: im[1].length >= 2 ? 1 : 0, text: im[2] });
          i++;
          while (i < lines.length && lines[i].trim() && /^\s{2,}\S/.test(lines[i]) &&
                 !/^\s*([-*]|\d+[.)])\s+/.test(lines[i])) {
            items[items.length - 1].text += " " + lines[i++].trim();
          }
        }
        var tag = ordered ? "ol" : "ul", html = "<" + tag + ">", open = false;
        items.forEach(function (it) {
          if (it.depth === 1 && !open) { html += "<ul>"; open = true; }
          if (it.depth === 0 && open) { html += "</ul>"; open = false; }
          html += "<li>" + inline(it.text) + "</li>";
        });
        if (open) html += "</ul>";
        out.push(html + "</" + tag + ">");
        continue;
      }
      para.push(line.trim());
      i++;
    }
    flush();
    return out.join("\n");
  }
  function splitSections(md) {
    var sections = [], current = { title: "", lines: [] }, fenced = false;
    md.replace(/\r\n?/g, "\n").split("\n").forEach(function (line) {
      if (/^\s*```/.test(line)) fenced = !fenced;
      var m = !fenced && /^#\s+(.*)$/.exec(line);
      if (m) { sections.push(current); current = { title: m[1].trim(), lines: [] }; }
      else current.lines.push(line);
    });
    sections.push(current);
    return sections.filter(function (s) { return s.title || s.lines.join("").trim(); });
  }
  function fillProse(node, sections, emptyText) {
    node.textContent = "";
    if (!sections.length) { node.appendChild(el("p", "empty", emptyText)); return; }
    var html = sections.map(function (s) {
      return (s.title ? "<h2>" + inline(s.title) + "</h2>" : "") + renderMarkdown(s.lines.join("\n"), 1);
    }).join("\n");
    node.innerHTML = html; // 모든 텍스트는 esc()를 거친다
  }

  /* ---------- setup rail ---------- */
  function mode() { return document.querySelector('input[name="mode"]:checked').value; }
  // 측정한 값은 25쪽 1편뿐이다. 균형은 Claude 약 5분 30초, 두 AI 약 6분(각 1회). ChatGPT 단독은 재지 않아 범위로만 적는다.
  var MODE_NAME = { fast: "빠른 검토", balanced: "균형 검토", precise: "정밀 검토" };
  var MODE_TIME = { fast: "약 5~8분", balanced: "약 5~10분", precise: "더 오래 걸림" };
  var BACKEND_SHORT = { cross: "두 AI 함께", claude: "Claude", codex: "ChatGPT", ollama: "이 컴퓨터에서만(실험적)" };
  function planSummary(b) {
    var m = mode();
    return MODE_NAME[m] + " · " + BACKEND_SHORT[b] + " · " + MODE_TIME[m];
  }
  function renderLoginSetup() {
    ["claude", "codex"].forEach(function (key) {
      var button = $("login-" + key), label = key === "claude" ? "Claude" : "ChatGPT";
      var stateNode = $("login-" + key + "-state"), ready = !!state.status[key];
      var pending = !!state.setupPending[key];
      // 연결된 계정은 버튼 대신 "연결됨"만 보인다(회색 비활성 버튼은 고장 난 것처럼 보인다).
      button.hidden = ready;
      button.disabled = state.checking || pending;
      button.textContent = pending ? "진행 중…" : "연결하기";
      button.setAttribute("aria-label", label + " 계정 " + (pending ? "연결 진행 중" : "연결하기"));
      stateNode.className = "login-state" + (ready ? " ready" : pending ? " pending" : "");
      stateNode.textContent = state.checking ? "확인 중…" : ready ? "✓ 연결됨" :
        pending ? "새 창에서 설치·로그인하는 중입니다. 이 화면에서 자동 확인합니다." :
        state.status.installed && state.status.installed[key] ? "설치됨 · 로그인 필요" : "연결 필요";
    });
    $("python-check").textContent = state.status.python_version ?
      (state.status.python_usable ? "Python " + state.status.python_version + " 사용 가능" :
        "Python " + state.status.python_version + " · 지원 버전 확인 필요") : "Python 상태 확인 중…";
    $("cli-check").textContent = ["claude", "codex"].map(function (key) {
      var name = key === "claude" ? "Claude Code" : "Codex";
      return name + ": " + (state.status[key] ? "로그인됨" :
        state.status.installed && state.status.installed[key] ? "설치됨, 미로그인" : "미설치");
    }).join(" · ");
  }
  function updateBackendStatus(status) {
    state.status = status;
    // 정밀 PDF 읽기는 선택 패키지와 Java가 모두 있을 때만 쓸 수 있다. 없으면 칸을 숨기고 선택을 해제한다.
    $("odl-row").hidden = !status.odl;
    if (!status.odl) $("pdf-parser-odl").checked = false;
    // 멀티 에이전트 모드는 선택 라이브러리(LangGraph)가 있을 때만 쓸 수 있다. 없으면 칸을 숨기고 해제한다.
    $("graph-row").hidden = !status.graph;
    if (!status.graph) $("orchestrator-graph").checked = false;
    ["claude", "codex"].forEach(function (key) {
      if (status[key]) delete state.setupPending[key];
    });
    if (!state.backendManual) state.backend = preferred(status);
    renderLoginSetup(); renderBackends(); refreshSetup();
    // 둘 다 사용 가능해질 때까지 계속 확인한다(터미널에서 직접 로그인한 경우도 반영).
    if (status.claude && status.codex && state.setupPoll) {
      clearInterval(state.setupPoll); state.setupPoll = null;
    }
  }
  function pollBackendStatus() {
    if (state.statusRequest) return;
    state.statusRequest = true;
    api("GET", "/api/backends").then(updateBackendStatus).catch(function () {})
      .then(function () { state.statusRequest = false; });
  }
  function beginSetupPolling() {
    pollBackendStatus();
    if (!state.setupPoll) state.setupPoll = setInterval(pollBackendStatus, 3000);
  }
  function startLogin(key) {
    if (!state.setupConfirmed) {
      var accepted = window.confirm("공식 설치 프로그램 또는 로그인 창을 새 콘솔에서 엽니다. 구독 계정으로 로그인하며 API 키 로그인이나 API 유료 호출은 사용하지 않습니다. 계속하시겠습니까?");
      if (!accepted) return;
      state.setupConfirmed = true;
    }
    state.setupPending[key] = true; renderLoginSetup(); beginSetupPolling();
    api("POST", "/api/setup/" + key, JSON.stringify({ confirmed: true }),
        { "Content-Type": "application/json" })
      .then(function (result) {
        if (result.state === "available") delete state.setupPending[key];
        else toast("새 콘솔에서 설치·로그인을 진행하세요.");
        beginSetupPolling();
      }).catch(function () {
        delete state.setupPending[key]; renderLoginSetup();
        toast("설치·로그인을 시작하지 못했습니다. 문제 해결 안내를 확인하세요.", true);
      });
  }
  function renderBackends() {
    var wrap = $("backends");
    wrap.textContent = "";
    wrap.setAttribute("aria-busy", String(state.checking));
    ["cross", "claude", "codex", "ollama"].forEach(function (key) {
      var ok = key === "ollama" || !!state.status[key];
      // 로그인 확인 전에는 '사용 불가'로 보이지 않게 확인 중 상태를 따로 그린다.
      var waiting = state.checking && !!EXTERNAL[key];
      var label = el("label", "choice" + (state.backend === key ? " on" : "") +
        (waiting ? " wait" : ok ? "" : " off"));
      var input = document.createElement("input");
      input.type = "radio"; input.name = "backend"; input.value = key;
      input.checked = state.backend === key;
      input.disabled = waiting;
      label.appendChild(input);
      label.appendChild(el("span", "t", BACKENDS[key][0]));
      label.appendChild(waiting ? el("span", "d checking", "로그인 확인 중…") :
        el("span", "d", ok ? BACKENDS[key][1] :
        key === "cross" ? "Claude와 ChatGPT 로그인이 모두 필요합니다" : (key === "claude" ? "Claude" : "ChatGPT") + " 로그인이 필요합니다"));
      input.addEventListener("change", function () { state.backend = key; state.backendManual = true; refreshSetup(); });
      wrap.appendChild(label);
    });
  }
  function preferred(s) {
    if (s.claude && s.codex) return "cross";
    if (s.claude) return "claude";
    if (s.codex) return "codex";
    return "ollama";
  }
  function refreshSetup() {
    var b = state.backend, ext = !!EXTERNAL[b];
    Array.prototype.forEach.call($("backends").children, function (label) {
      label.classList.toggle("on", label.firstChild.value === b);
    });
    var note = "";
    if (state.checking) {
      note = "Claude·ChatGPT 로그인 상태를 확인하고 있습니다. 몇 초 걸릴 수 있습니다.";
    } else if (!state.status.claude && !state.status.codex) {
      note = "Claude·ChatGPT 로그인이 확인되지 않아 '이 컴퓨터에서만'(실험적, 품질 낮음)으로 시작합니다. Ollama와 qwen2.5:3b가 필요합니다. 계정을 연결하면 자동으로 바뀝니다.";
    } else if (b === "cross") {
      note = state.status.cross ? "" :
        "두 AI 함께 검토하려면 Claude와 ChatGPT 로그인이 모두 필요합니다. 아직 로그인 안 됨: " +
        ["claude", "codex"].filter(function (k) { return !state.status[k]; })
          .map(function (k) { return k === "claude" ? "Claude" : "ChatGPT"; }).join(", ");
    } else if (ext) {
      var cli = b === "claude" ? "Claude" : "ChatGPT";
      note = state.status[b] ? "" : cli + " 로그인이 확인되지 않았습니다. 계정을 연결한 뒤 다시 시도하세요.";
    }
    $("backend-note").textContent = note;
    var usageNote = $("usage-note");
    usageNote.hidden = !ext;
    usageNote.textContent = b === "cross" ?
      "실행하면 Claude·GPT 구독 사용량이 소모됩니다. 두 서비스의 사용 한도가 넉넉할 때 실행하세요." :
      b === "claude" ?
        "실행하면 Claude 구독 사용량이 소모됩니다. 사용 한도가 넉넉할 때 실행하세요." :
        b === "codex" ?
          "실행하면 GPT 구독 사용량이 소모됩니다. 사용 한도가 넉넉할 때 실행하세요." : "";
    $("cross-full-row").hidden = !(b === "cross" && mode() === "precise");
    if ($("cross-full-row").hidden) $("cross-full").checked = false;
    $("cross-full").disabled = !state.status.cross;
    $("consent").hidden = !ext;
    if (ext) {
      var who = b === "cross" ? "Anthropic · OpenAI" : b === "claude" ? "Anthropic" : "OpenAI";
      $("consent-co").textContent = "처리 서버: " + (b === "cross" ? "Anthropic · OpenAI 둘 다" : who);
      $("consent-who").textContent = who;
    }
    $("plan-summary").textContent = planSummary(b);
    $("start").disabled = state.busy || state.checking || (ext && !state.status[b]);
    if (!state.busy) $("start").textContent = state.checking ? "로그인 확인 중…" : "검토 시작";
  }
  function setFile(file) {
    state.file = file;
    $("consent-box").checked = false; // 동의는 업로드마다 새로 받는다
    var drop = $("drop");
    drop.classList.toggle("has-file", !!file);
    $("drop-main").textContent = file ? file.name : "PDF를 끌어놓거나 눌러서 선택";
    $("drop-sub").textContent = file ? (file.size / 1048576).toFixed(1) + " MB" : "100 MB 이하, 파일은 저장하지 않습니다";
  }
  function formError(message) {
    var node = $("form-error");
    node.textContent = message || "";
    node.hidden = !message;
  }
  function loadFields(map) {
    state.fieldNames = map;
    var wrap = $("fields");
    wrap.textContent = "";
    Object.keys(map).forEach(function (key) {
      var label = el("label", "check");
      var input = document.createElement("input");
      input.type = "checkbox"; input.value = key; input.name = "field";
      input.addEventListener("change", function () {
        var picked = wrap.querySelectorAll("input:checked");
        if (picked.length > 2) { input.checked = false; toast("분야는 최대 2개까지 고를 수 있습니다."); }
      });
      label.appendChild(input);
      label.appendChild(el("span", null, map[key]));
      wrap.appendChild(label);
    });
  }

  function start(ev) {
    ev.preventDefault();
    formError("");
    var b = state.backend, ext = !!EXTERNAL[b];
    if (!state.file) { formError("먼저 PDF를 선택하세요."); return; }
    if (!/\.pdf$/i.test(state.file.name)) { formError("PDF 파일만 선택할 수 있습니다."); return; }
    if (state.file.size > MAX_BYTES) { formError(humanError(413)); return; }
    if (ext && !$("consent-box").checked) {
      formError("Claude·ChatGPT로 검토하려면 처리 방식 안내에 동의해 주세요.");
      $("consent-box").focus();
      return;
    }
    var fd = new FormData();
    fd.append("pdf", state.file, "upload.pdf");
    fd.append("mode", mode());
    fd.append("backend", b);
    fd.append("allow_external", String(ext && $("consent-box").checked));
    fd.append("cross_full", String(b === "cross" && mode() === "precise" && $("cross-full").checked));
    fd.append("chief", String($("chief").checked));
    fd.append("model_tier", $("tier").value);
    fd.append("pdf_parser", $("pdf-parser-odl").checked ? "odl" : "pypdf");
    fd.append("orchestrator", $("orchestrator-graph").checked ? "graph" : "pipeline");
    if ($("target-journal").value) fd.append("target_journal", $("target-journal").value);
    Array.prototype.forEach.call($("fields").querySelectorAll("input:checked"), function (i) { fd.append("field", i.value); });
    state.busy = true; refreshSetup();
    $("start").textContent = "보내는 중…";
    api("POST", "/api/runs", fd).then(function (r) {
      state.runId = r.id; state.name = state.file.name;
      save("run", JSON.stringify({ id: r.id, name: state.name }));
      beginProgress();
    }).catch(function (e) { formError(e.message); }).then(function () {
      state.busy = false; $("start").textContent = "검토 시작"; refreshSetup();
    });
  }

  /* ---------- progress ---------- */
  // 전문 검토 중에는 단계 이름 대신 검토자 id가 오므로 모두 "전문 검토"로 묶는다.
  function stageKey(stage) {
    if (!stage || STAGE_LABEL[stage]) return stage;
    return "specialists";
  }
  function stageText(stage) {
    if (STAGE_LABEL[stage] || !stage) return STAGE_LABEL[stage] || "준비";
    return "전문 검토 · " + (AGENTS[stage] || "검토자");
  }
  function renderStages(stage) {
    stage = stageKey(stage);
    var idx = -1;
    STAGES.forEach(function (s, n) { if (s[0] === stage) idx = n; });
    var list = $("stages");
    if (list.children.length !== STAGES.length) {
      list.textContent = "";
      STAGES.forEach(function (s) {
        var li = el("li");
        li.appendChild(el("span", null, s[1]));
        var bar = el("span", "bar"); bar.setAttribute("aria-hidden", "true");
        li.appendChild(bar);
        list.appendChild(li);
      });
    }
    Array.prototype.forEach.call(list.children, function (li, n) {
      li.className = n < idx || stage === "completed" ? "done" : n === idx ? "now" : "";
      if (n === idx && stage !== "completed") li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current");
    });
  }
  // 진행 화면의 쉬어가기 안내. 스크린리더에는 첫 문장만 한 번 읽히고, 화면의 문구만 천천히 바뀐다.
  var BREAK_NOTES = [
    "검토에 몇 분 걸려요. 잠깐 스트레칭하거나 차 한잔 하고 오셔도 괜찮아요.",
    "그동안 창밖을 보며 눈을 쉬어 주세요. 끝나면 이 화면에서 바로 알려 드릴게요.",
    "자리를 비워도 검토는 계속됩니다. 이 탭만 닫지 말아 주세요.",
    "물 한 잔 마시고 어깨를 풀고 오세요. 결과는 여기서 기다리고 있을게요.",
    "원고를 오래 붙들고 계셨을 테니, 이 시간만큼은 잠시 내려놓으셔도 좋아요."
  ];
  function startBreakNotes() {
    var text = $("break-text"), n = 0;
    clearInterval(state.breakTimer);
    $("break-sr").textContent = BREAK_NOTES[0];
    text.textContent = BREAK_NOTES[0];
    text.classList.remove("fading");
    state.breakTimer = setInterval(function () {
      if ($("view-progress").hidden) { clearInterval(state.breakTimer); return; }
      text.classList.add("fading");
      setTimeout(function () {
        n = (n + 1) % BREAK_NOTES.length;
        text.textContent = BREAK_NOTES[n];
        text.classList.remove("fading");
      }, 220);
    }, 45000);
  }
  function beginProgress() {
    show("view-progress");
    startBreakNotes();
    $("progress-title").textContent = state.name ? state.name : "검토 중";
    $("progress-error").hidden = true;
    $("back-to-start").hidden = true;
    renderStages("queued");
    $("m-stage").textContent = "대기"; $("m-calls").textContent = "0"; $("m-time").textContent = "0초";
    $("progress-timing").textContent = "단계 제한 4분, 전체 제한 30분";
    clearInterval(state.timer);
    poll();
    state.timer = setInterval(poll, 2000);
  }
  function poll() {
    var id = state.runId;
    api("GET", "/api/runs/" + id + "/status").then(function (s) {
      if (id !== state.runId) return;
      var st = s.state || "queued";
      if (st === "done") { clearInterval(state.timer); showResult(); return; }
      if (st === "failed" || st === "timed_out") {
        clearInterval(state.timer);
        var perr = $("progress-error");
        // 원인을 아는 실패(글자 없는 PDF 등)는 그 문장을, 모르면 기본 안내를 보인다. 예외 이름은 보이지 않는다.
        var fallback = EXTERNAL[state.backend] ?
          "Claude·ChatGPT 로그인 상태를 확인하고 다시 실행하세요." : "Ollama 상태를 확인하고 다시 실행하세요.";
        perr.textContent = "검토가 중단됐습니다. " + (s.message || fallback) +
          (st === "timed_out" ? " (" + Math.round((s.run_timeout_s || 1800) / 60) + "분 제한 초과)" : "");
        perr.hidden = false;
        $("back-to-start").hidden = false;
        drop("run");
        return;
      }
      renderStages(s.stage);
      $("m-stage").textContent = stageText(s.stage);
      $("m-calls").textContent = String(s.llm_calls || 0);
      $("m-time").textContent = duration(s.elapsed_s);
      var active = s.active_call;
      $("progress-timing").textContent = active
        ? (stageText(active.stage) + " 진행 " + Math.round(active.elapsed_s) + "초 / " +
           Math.round(active.timeout_s) + "초, 전체 제한 " + Math.round((s.run_timeout_s || 1800) / 60) + "분")
        : ("단계 제한 " + Math.round((s.stage_timeout_s || 240) / 60) + "분, 전체 제한 " +
           Math.round((s.run_timeout_s || 1800) / 60) + "분");
    }).catch(function (e) {
      if (e.status === 404) { clearInterval(state.timer); drop("run"); show("view-intro"); return; }
      var perr = $("progress-error");
      perr.textContent = e.message; perr.hidden = false;
    });
  }

  /* ---------- result ---------- */
  // 총평·판정과 같은 기준: 감수 단계에서 확신도가 낮아진 중대 지적은 경미로 센다(판정에서도 빠진다).
  // 서버가 보낸 값은 그대로 두고 화면 쪽 객체만 바로잡아, 목록·필터·판정 카드·총평 숫자가 서로 어긋나지 않게 한다.
  function normalizeSeverity(result) {
    (result.observations || []).forEach(function (o) {
      if (o.severity === "major" && o.confidence !== "high" && o.confidence !== "medium") {
        o.severity = "minor";
        o.lowered = true;
      }
    });
  }
  function showResult() {
    var id = state.runId;
    Promise.all([api("GET", "/api/runs/" + id + "/result"), api("GET", "/api/runs/" + id + "/export.md"),
                 api("GET", "/api/runs/" + id + "/journals").catch(function () { return ""; })])
      .then(function (r) {
        state.result = r[0]; state.markdown = r[1]; state.journals = r[2];
        normalizeSeverity(state.result);
        state.sel = { rev: null, obs: null };
        renderResult();
        show("view-result");
        var saved = load("tab");
        selectTab(TABS.indexOf(saved) >= 0 && !$(saved).hidden ? saved : firstFilledTab(), false);
      }).catch(function (e) {
        var perr = $("progress-error");
        show("view-progress");
        perr.textContent = e.message; perr.hidden = false;
        $("back-to-start").hidden = false;
      });
  }
  var filled = {};
  // 총평이 없는 실행(총괄 편집장 꺼짐)은 빈 탭 대신 보고서부터 연다.
  function firstFilledTab() {
    var order = ["tab-chief", "tab-report", "tab-revisions"];
    for (var i = 0; i < order.length; i++) if (filled[order[i]]) return order[i];
    return "tab-report";
  }
  function renderResult() {
    var r = state.result, meta = r.meta || {};
    $("result-name").textContent = state.name || "비공개 원고";
    $("result-meta").textContent = (meta.page_count || "?") + "쪽, AI 요청 " +
      (meta.llm_calls != null ? meta.llm_calls : "?") + "회, " + duration(meta.duration_s) + " 걸림.";
    var domains = meta.domains || {};
    var chosen = domains.user || domains.auto || [];
    $("result-fields").textContent = chosen.length ?
      "검토 분야: " + chosen.map(function (k) { return state.fieldNames[k] || k; }).join(", ") : "";

    var sections = splitSections(state.markdown);
    var chief = [], journal = splitSections(state.journals || ""), report = [];
    sections.forEach(function (s) {
      if (/편집장 총평/.test(s.title)) chief.push(s);
      else if (/근거 기반 수정안|사람 검토 의견/.test(s.title)) return;
      else report.push(s);
    });
    filled = { "tab-chief": chief.length > 0, "tab-report": report.length > 0, "tab-revisions": true };
    $("tab-chief").hidden = !chief.length; // 총괄 편집장을 끈 실행에는 총평 탭 자체를 보이지 않는다
    fillProse($("panel-chief"), chief, "편집장 총평이 없습니다. 총괄 편집장을 끄고 실행했거나 총평 단계가 생략됐습니다.");
    fillProse($("panel-report"), report, "보고서 내용이 없습니다.");
    fillProse($("panel-journal"), journal, "저널 추천이 없습니다. 검증된 저널 카탈로그가 비어 있을 수 있습니다.");
    tidyJournal($("panel-journal"));

    var revs = r.revisions || [], obs = r.observations || [];
    $("count-revisions").textContent = String(revs.length);
    $("count-obs").textContent = String(obs.length);
    renderPrioCounts(revs);
    renderSeverityFilter(obs);
    renderRevisions();
    renderObservations();
    renderJudged();
    renderVerdict(r, state.markdown);
    $("delete-confirm").checked = false;
    $("delete-run").disabled = true;
  }
  // 종합 판정은 보고서 문장("종합한 판정은 '재검토 권고'이다")에서 읽고, 건수는 지적 목록에서 센다.
  var VERDICT_CLASS = { "소폭 수정": "v-ok", "대폭 수정": "v-imp", "재검토 권고": "v-crit" };
  function renderVerdict(r, markdown) {
    var card = $("verdict-card"), obs = r.observations || [];
    var found = /판정은\s*['\u2018\u201c"]([^'\u2019\u201d"]+)['\u2019\u201d"]/.exec(markdown || "");
    var label = found ? found[1].trim() : "";
    var counts = { major: 0, verify: 0, minor: 0, strength: 0 };
    obs.forEach(function (o) { if (counts[o.severity] != null) counts[o.severity] += 1; });
    card.className = "verdict " + (VERDICT_CLASS[label] || "");
    $("verdict-title").textContent = label;
    $("verdict-title").parentNode.hidden = !label;
    var list = $("verdict-counts");
    list.textContent = "";
    [["major", "중대"], ["verify", "확인 필요"], ["minor", "경미"], ["strength", "강점"]].forEach(function (pair) {
      if (!counts[pair[0]]) return;
      var li = el("li", "vc");
      li.appendChild(el("i", "dot sev-" + pair[0]));
      li.appendChild(document.createTextNode(pair[1] + " " + counts[pair[0]]));
      list.appendChild(li);
    });
    var go = $("verdict-go");
    go.textContent = counts.major ? "중대 지적부터 보기" : "지적 보기";
    go.dataset.sev = counts.major ? "major" : "";
    card.hidden = !(obs.length || label);
  }
  // 저널 후보의 "항목: 값" 목록을 이름·값 두 칸으로 보이고, 제출 조건 세부와 출처는 접어 둔다(표시만 바꿈).
  function tidyJournal(node) {
    Array.prototype.forEach.call(node.querySelectorAll(":scope > ul"), function (ul) {
      var extra = [];
      Array.prototype.slice.call(ul.children).forEach(function (li) {
        var html = li.innerHTML, cut = html.indexOf(": ");
        var isExtra = /^(제출 조건 |확인 출처)/.test(li.textContent);
        if (cut > 0 && html.slice(0, cut).indexOf("<") < 0) {
          var key = html.slice(0, cut).replace(/^제출 조건 /, "");
          li.innerHTML = '<span class="k">' + key + '</span><span class="v">' + html.slice(cut + 2) + "</span>"; // 이미 esc()를 거친 문자열
          li.className = "kv";
        }
        if (isExtra) { extra.push(li); ul.removeChild(li); }
      });
      if (!extra.length) return;
      var d = el("details", "ev more-info");
      d.appendChild(el("summary", null, "제출 조건·출처 세부 " + extra.length + "개"));
      var inner = el("ul");
      extra.forEach(function (li) { inner.appendChild(li); });
      d.appendChild(inner);
      ul.parentNode.insertBefore(d, ul.nextSibling);
    });
  }
  function countBy(rows, key) {
    var n = {};
    rows.forEach(function (row) { n[row[key] || ""] = (n[row[key] || ""] || 0) + 1; });
    return n;
  }
  // 우선순위 개수는 목록 위 필터 한 곳에만 보인다(요약 칩·카드 반복 없음).
  function renderPrioCounts(revs) {
    var n = countBy(revs, "priority");
    var human = revs.filter(function (row) { return row.needs_human_judgment; }).length;
    Array.prototype.forEach.call(document.querySelectorAll("#prio-filter [data-n]"), function (b) {
      var key = b.getAttribute("data-n");
      b.textContent = String(key ? n[key] || 0 : revs.length);
      b.closest("label").querySelector("input").disabled = !!key && !n[key];
    });
    $("human-n").textContent = String(human);
    $("only-human-row").hidden = !human;
    if (!human) $("only-human").checked = false;
  }
  function prio() { return (document.querySelector('input[name="prio"]:checked') || {}).value || ""; }
  function setPrio(key) {
    Array.prototype.forEach.call(document.querySelectorAll('input[name="prio"]'), function (i) { i.checked = i.value === key; });
    if (key) $("only-human").checked = false;
    renderRevisions();
  }
  function renderRevisions() {
    var want = prio(), human = $("only-human").checked;
    var all = state.result.revisions || [];
    var rows = all.filter(function (row) {
      return (!want || row.priority === want) && (!human || row.needs_human_judgment);
    });
    $("rev-count").textContent = rows.length === all.length ? "" : all.length + "개 중 " + rows.length + "개 표시";
    renderList("rev", rows, all.length ?
      "이 조건에 맞는 수정안이 없습니다. 위에서 '전체'를 고르세요." : "저장된 수정안이 없습니다.");
  }
  var SEV_ORDER = ["major", "verify", "minor", "strength"];
  function renderSeverityFilter(obs) {
    var n = countBy(obs, "severity"), wrap = $("sev-filter");
    wrap.textContent = "";
    [""].concat(SEV_ORDER.filter(function (k) { return n[k]; })).forEach(function (key, i) {
      var l = document.createElement("label"), input = document.createElement("input"), span = el("span");
      input.type = "radio"; input.name = "sev"; input.value = key; input.checked = i === 0;
      input.addEventListener("change", renderObservations);
      if (key) span.appendChild(el("i", "dot sev-" + key));
      span.appendChild(document.createTextNode((key ? SEVERITIES[key] : "전체") + " "));
      span.appendChild(el("b", null, String(key ? n[key] : obs.length)));
      l.appendChild(input); l.appendChild(span);
      wrap.appendChild(l);
    });
  }
  function renderObservations() {
    var all = state.result.observations || [];
    var want = (document.querySelector('input[name="sev"]:checked') || {}).value || "";
    var rows = all.filter(function (row) { return !want || row.severity === want; });
    $("obs-count").textContent = rows.length === all.length ? "" : all.length + "개 중 " + rows.length + "개 표시";
    renderList("obs", rows, "저장된 지적이 없습니다.");
  }

  /* ---------- list + detail ---------- */
  var PANES = {
    rev: { list: "rev-list", detail: "rev-detail", panel: "panel-revisions", tab: "tab-revisions", key: "revisions", noun: "수정안" },
    obs: { list: "obs-list", detail: "obs-detail", panel: "panel-obs", tab: "tab-obs", key: "observations", noun: "지적" }
  };
  state.sel = { rev: null, obs: null };
  state.shown = { rev: [], obs: [] };
  state.buttons = { rev: [], obs: [] };
  function pageLabel(pages) {
    pages = (pages || []).filter(function (p) { return p != null; });
    if (!pages.length) return "쪽 미상";
    return (pages.length > 1 ? "pp." : "p.") + pages.join(", ");
  }
  // 목록 한 줄과 상세 머리에 함께 쓰는 요약 정보.
  function summaryOf(kind, row) {
    if (kind === "rev") {
      var t = row.target || {};
      return { cls: "p-" + (PRIORITIES[row.priority] ? row.priority : "none"),
        label: PRIORITIES[row.priority] || "검토", page: t.page != null ? "p." + t.page : "쪽 미상",
        sub: REVISION_TYPES[row.revision_type] || "수정", text: row.reason || "이유가 기록되지 않았습니다.",
        human: row.needs_human_judgment ? "사람 판단 필요" : "" };
    }
    var absence = row.evidence_kind === "absence", omission = row.evidence_kind === "omission";
    return { cls: "sev-" + (row.severity || "none"), label: SEVERITIES[row.severity] || row.severity || "검토",
      page: omission ? "누락 지적" : absence ? "자동 점검" : pageLabel(row.pages),
      sub: AGENTS[row.agent_id] || row.agent || row.agent_id || "심사위원",
      text: row.claim || "지적 내용이 없습니다.", human: (absence || omission) ? "사람 확인 필요" : "" };
  }
  function plain(text) { return String(text || "").replace(CITE, "").replace(/\s+/g, " ").trim(); }
  // 영어가 대부분인 원문·수정안은 lang="en"으로 표시해 세리프 글꼴과 행간을 따로 적용한다.
  function langify(node, text) {
    text = text || "";
    var ko = (text.match(/[가-힣]/g) || []).length, en = (text.match(/[A-Za-z]/g) || []).length;
    if (en > ko * 2) node.setAttribute("lang", "en");
    return node;
  }
  function stateBadge(row) {
    var cur = row.user_reaction || {}, wrap = el("span", "it-state");
    if (cur.status) wrap.appendChild(el("span", "st " + (cur.status === "accepted" ? "a" : "d"), REACT_LABEL[cur.status]));
    if (cur.note) wrap.appendChild(el("span", "st memo", "메모"));
    return wrap;
  }
  function listItem(kind, row) {
    var s = summaryOf(kind, row), b = el("button", "it");
    b.type = "button";
    var head = el("span", "it-head");
    var p = el("span", "it-prio " + s.cls);
    p.appendChild(el("i", "dot " + s.cls));
    p.appendChild(document.createTextNode(s.label));
    head.appendChild(p);
    head.appendChild(el("span", "it-page", s.page));
    if (s.human) head.appendChild(el("span", "it-human", s.human));
    head.appendChild(stateBadge(row));
    b.appendChild(head);
    b.appendChild(el("span", "it-text", plain(s.text)));
    b.addEventListener("click", function () { pick(kind, row, true); });
    return b;
  }
  function renderList(kind, rows, emptyText) {
    var list = $(PANES[kind].list);
    list.textContent = "";
    state.shown[kind] = rows;
    state.buttons[kind] = [];
    if (rows.indexOf(state.sel[kind]) < 0) state.sel[kind] = rows[0] || null;
    if (!rows.length) list.appendChild(el("li", "empty", emptyText));
    rows.forEach(function (row) {
      var li = el("li"), b = listItem(kind, row);
      li.appendChild(b); list.appendChild(li);
      state.buttons[kind].push(b);
    });
    markCurrent(kind);
    renderDetail(kind);
  }
  function markCurrent(kind) {
    var at = state.shown[kind].indexOf(state.sel[kind]);
    state.buttons[kind].forEach(function (b, i) {
      if (i === at) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current");
    });
    return state.buttons[kind][at];
  }
  function narrow() { return window.matchMedia("(max-width: 899px)").matches; }
  function pick(kind, row, fromClick) {
    state.sel[kind] = row;
    var b = markCurrent(kind);
    renderDetail(kind);
    if (narrow()) {
      $(PANES[kind].panel).setAttribute("data-pane", "detail");
      var h = $(PANES[kind].detail).querySelector("h2");
      if (h) { h.focus(); }
      window.scrollTo(0, $(PANES[kind].panel).offsetTop - 8);
    } else if (b && !fromClick) {
      b.scrollIntoView({ block: "nearest" });
    }
  }
  function move(kind, step) {
    var rows = state.shown[kind];
    if (!rows.length) return;
    var at = rows.indexOf(state.sel[kind]);
    var next = Math.max(0, Math.min(rows.length - 1, at + step));
    if (next !== at || at < 0) pick(kind, rows[next < 0 ? 0 : next], false);
  }
  function backToList(kind) {
    $(PANES[kind].panel).setAttribute("data-pane", "list");
    var b = markCurrent(kind);
    if (b) { b.focus(); b.scrollIntoView({ block: "center" }); }
  }
  function renderDetail(kind) {
    var box = $(PANES[kind].detail), row = state.sel[kind];
    box.textContent = "";
    if (!row) { box.appendChild(el("p", "empty", "왼쪽 목록에서 항목을 고르면 원문과 수정안이 여기에 열립니다.")); return; }
    var back = el("button", "btn quiet back", "목록으로");
    back.type = "button";
    back.addEventListener("click", function () { backToList(kind); });
    box.appendChild(back);
    var all = state.result[PANES[kind].key] || [];
    box.appendChild(detailNode(kind, row, all.indexOf(row) + 1, all.length));
  }
  function section(parent, title, node) {
    parent.appendChild(el("h3", null, title));
    parent.appendChild(node);
  }
  function flag(title, text) {
    var f = el("p", "flag");
    f.appendChild(el("strong", null, title));
    f.appendChild(document.createTextNode(text));
    return f;
  }
  function detailNode(kind, row, n, total) {
    var s = summaryOf(kind, row), box = el("article", "detail");
    var head = el("header", "d-head");
    var p = el("span", "it-prio " + s.cls);
    p.appendChild(el("i", "dot " + s.cls));
    p.appendChild(document.createTextNode(s.label));
    head.appendChild(p);
    head.appendChild(el("span", "d-page", s.page));
    head.appendChild(el("span", "d-sub", s.sub));
    head.appendChild(el("span", "d-n", PANES[kind].noun + " " + n + "/" + total));
    box.appendChild(head);
    var h = citeInto(el("h2", "d-claim"), s.text);
    h.tabIndex = -1;
    box.appendChild(h);
    if (kind === "rev") {
      var t = row.target || {};
      section(box, "원문", langify(el("blockquote", "quote", t.quote || "원문 인용이 없습니다."), t.quote));
      section(box, "이렇게 고쳐 보세요", langify(el("div", "proposal", row.proposed_text || "제안문이 없습니다."), row.proposed_text));
      var ev = row.evidence || [];
      if (ev.length) {
        var d = el("details", "ev");
        d.open = true;
        d.appendChild(el("summary", null, "근거 " + ev.length + "개"));
        ev.forEach(function (e) {
          var q = langify(el("blockquote"), e.quote);
          q.appendChild(el("span", "cite", e.citation || "[p.?]"));
          q.appendChild(document.createTextNode(" " + (e.quote || "")));
          d.appendChild(q);
        });
        box.appendChild(d);
      }
    } else {
      var absence = row.evidence_kind === "absence", omission = row.evidence_kind === "omission";
      if (omission) {
        var searched = Array.isArray(row.searched_sections) ? row.searched_sections : [];
        var scope = el("ul", "searched-sections");
        searched.forEach(function (item) {
          if (!item || typeof item !== "object") return;
          scope.appendChild(el("li", null, (item.section || "절 미상") + " · " + pageLabel(Array.isArray(item.pages) ? item.pages : [])));
        });
        if (scope.children.length) section(box, "찾아본 절과 쪽", scope);
        var evidence = row.evidence_quote || "";
        if (scope.children.length && evidence.indexOf("\uCC3E\uC544\uBCF8 \uC808: ") === 0) {
          var boundary = evidence.indexOf(". \uC6D0\uBB38 \uC804\uCCB4\uC5D0\uC11C ");
          if (boundary >= 0) evidence = evidence.slice(boundary + 2);
        }
        if (evidence) section(box, "점검 내용", citeInto(el("div", "quote auto"), evidence));
      } else if (absence) section(box, "근거", el("div", "quote auto", row.evidence_quote || ""));
      else if (row.evidence_quote) section(box, "원문", langify(el("blockquote", "quote", row.evidence_quote), row.evidence_quote));
      if (row.impact) section(box, "영향", citeInto(el("p"), row.impact));
      if (row.action) section(box, "권장 조치", citeInto(el("p"), row.action));
    }
    var flags = el("div", "flags");
    if (kind === "rev" && row.needs_human_judgment) flags.appendChild(flag("사람 판단 필요", "적용 여부를 저자가 확인하세요."));
    if (kind === "rev" && row.needs_verification) flags.appendChild(flag("확인 필요", row.request || "추가 자료를 확인하세요."));
    if (kind === "obs" && row.lowered) flags.appendChild(flag("경미로 분류", "처음에는 중대 지적이었으나 감수 단계에서 확신도가 낮아져 판정에서 제외하고 경미로 분류했습니다."));
    if (kind === "obs" && row.evidence_kind === "absence") flags.appendChild(flag("사람 확인 필요", "자동 점검 결과이므로 저자 확인이 필요합니다."));
    if (kind === "obs" && row.evidence_kind === "omission") flags.appendChild(flag("사람 확인 필요", "찾아본 범위와 원문을 확인하세요."));
    if (flags.children.length) box.appendChild(flags);
    box.appendChild(reactionNode(kind, row));
    return box;
  }

  /* ---------- reactions: 누르는 즉시 저장 ---------- */
  var REACT_LABEL = { "": "미판단", accepted: "동의", disputed: "이의" };
  var saveChain = {};
  function renderJudged() {
    var r = state.result || {}, rows = (r.revisions || []).concat(r.observations || []);
    var can = rows.filter(function (row) { return row.id; });
    var obsCount = (r.observations || []).filter(function (row) { return row.id; }).length;
    var revCount = (r.revisions || []).filter(function (row) { return row.id; }).length;
    var done = can.filter(function (row) { return (row.user_reaction || {}).status; }).length;
    $("judged").textContent = can.length ? "판단 " + done + " / " + can.length + " (\uC9C0\uC801 " + obsCount + " + \uC218\uC815\uC548 " + revCount + ")" : "";
  }
  function refreshListItem(kind, row) {
    var at = state.shown[kind].indexOf(row), b = state.buttons[kind][at];
    if (!b) return;
    var fresh = listItem(kind, row);
    if (b.hasAttribute("aria-current")) fresh.setAttribute("aria-current", "true");
    var focused = document.activeElement === b;
    b.parentNode.replaceChild(fresh, b);
    state.buttons[kind][at] = fresh;
    if (focused) fresh.focus();
  }
  // 같은 항목의 저장 요청은 순서대로 보낸다(빠르게 눌러도 마지막 선택이 남도록).
  function persist(kind, row, status, note, statusNode) {
    var id = row.id, path = "/api/runs/" + state.runId + "/reactions/" + id;
    var before = row.user_reaction || {};
    row.user_reaction = { status: status || null, note: note };
    refreshListItem(kind, row); renderJudged();
    statusNode.className = "saved busy";
    statusNode.textContent = "저장 중…";
    saveChain[id] = (saveChain[id] || Promise.resolve()).then(function () {
      return (status || note) ?
        api("PUT", path, JSON.stringify({ status: status || null, note: note }), { "Content-Type": "application/json" }) :
        api("DELETE", path);
    }).then(function () {
      statusNode.className = "saved";
      statusNode.textContent = status ? "'" + REACT_LABEL[status] + "'(으)로 저장됨" : note ? "\uBA54\uBAA8 \uC800\uC7A5\uB428" : "판단을 지웠습니다";
    }, function (e) {
      row.user_reaction = before;
      refreshListItem(kind, row); renderJudged();
      if (state.sel[kind] === row) renderDetail(kind);
      statusNode.className = "saved bad";
      statusNode.textContent = "저장하지 못했습니다";
      toast(e.message, true);
    });
  }
  function reactionNode(kind, row) {
    var cur = row.user_reaction || {}, id = row.id;
    var wrap = el("div", "react");
    if (!id) {
      wrap.appendChild(el("p", "state-note", "이 항목은 판단을 저장할 수 없습니다."));
      return wrap;
    }
    var group = el("div", "react-btns");
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", "내 판단 (누르면 바로 저장, 다시 누르면 취소)");
    var saved = el("span", "saved");
    saved.setAttribute("role", "status");
    var note = document.createElement("textarea");
    note.value = cur.note || "";
    note.setAttribute("aria-label", "메모");
    note.placeholder = "\uBA54\uBAA8\uB294 \uC790\uB3D9 \uC800\uC7A5\uB429\uB2C8\uB2E4";
    note.maxLength = 2000;
    note.rows = 3;
    note.hidden = !note.value;
    var buttons = [];
    [["accepted", "동의", "a"], ["disputed", "이의", "d"]].forEach(function (o) {
      var b = el("button", "rb " + (o[0] === "accepted" ? "a" : "d"));
      b.type = "button";
      b.appendChild(document.createTextNode(o[1]));
      b.appendChild(el("kbd", null, o[2]));
      b.setAttribute("aria-keyshortcuts", o[2]);
      b.setAttribute("data-status", o[0]);
      b.setAttribute("aria-pressed", String((cur.status || "") === o[0]));
      b.addEventListener("click", function () {
        var now = (row.user_reaction || {}).status || "";
        var next = now === o[0] ? "" : o[0];
        buttons.forEach(function (x) { x.setAttribute("aria-pressed", String(x.getAttribute("data-status") === next)); });
        persist(kind, row, next, note.value.trim(), saved);
      });
      buttons.push(b);
      group.appendChild(b);
    });
    var toggle = el("button", "note-toggle", note.value ? "메모 접기" : "메모 쓰기");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", String(!note.hidden));
    toggle.setAttribute("aria-keyshortcuts", "m");
    toggle.addEventListener("click", function () {
      note.hidden = !note.hidden;
      toggle.setAttribute("aria-expanded", String(!note.hidden));
      toggle.textContent = note.hidden ? "메모 쓰기" : "메모 접기";
      if (!note.hidden) note.focus();
    });
    var timer = null;
    function flushNote() {
      clearTimeout(timer); timer = null;
      var status = (row.user_reaction || {}).status, text = note.value.trim();
      if (text === ((row.user_reaction || {}).note || "")) return;
      persist(kind, row, status, text, saved);
    }
    note.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(flushNote, 800); });
    note.addEventListener("blur", function () { if (timer) flushNote(); });
    note.addEventListener("keydown", function (e) { if (e.key === "Escape") note.blur(); });
    group.appendChild(toggle);
    group.appendChild(saved);
    wrap.appendChild(group);
    wrap.appendChild(note);
    return wrap;
  }
  function activePane() {
    if ($("view-result").hidden) return null;
    if (!$("panel-revisions").hidden) return "rev";
    if (!$("panel-obs").hidden) return "obs";
    return null;
  }
  // j/k 이동, a 동의, d 이의, m 메모. 글 입력 중이거나 수정키를 누른 상태에서는 꺼진다.
  function listKeys(ev) {
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
    var t = ev.target, tag = (t.tagName || "").toLowerCase();
    if (tag === "textarea" || tag === "select" || t.isContentEditable ||
        (tag === "input" && !/^(radio|checkbox)$/.test(t.type))) return;
    var kind = activePane();
    if (!kind) return;
    var detail = $(PANES[kind].detail);
    if (ev.key === "j" || ev.key === "k") { ev.preventDefault(); move(kind, ev.key === "j" ? 1 : -1); return; }
    if (ev.key === "Escape" && narrow() && $(PANES[kind].panel).getAttribute("data-pane") === "detail") { backToList(kind); return; }
    var memo = ev.key === "m" && detail.querySelector(".react textarea");
    if (memo && !memo.hidden) { ev.preventDefault(); memo.focus(); return; }
    var target = { a: '.rb.a', d: '.rb.d', m: '.note-toggle' }[ev.key];
    if (target && state.sel[kind]) {
      var b = detail.querySelector(target);
      if (b) { ev.preventDefault(); b.click(); }
    }
  }

  /* ---------- tabs ---------- */
  var TABS = ["tab-chief", "tab-report", "tab-revisions", "tab-obs", "tab-journal", "tab-save"];
  function selectTab(id, focus) {
    TABS.forEach(function (t) {
      var on = t === id, tab = $(t);
      tab.setAttribute("aria-selected", String(on));
      tab.tabIndex = on ? 0 : -1;
      $(tab.getAttribute("aria-controls")).hidden = !on;
    });
    if (focus) $(id).focus();
    save("tab", id);
  }
  function tabKeys(ev) {
    var tabs = TABS.filter(function (t) { return !$(t).hidden; });
    var i = tabs.indexOf(document.activeElement.id);
    if (i < 0) return;
    var next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[ev.key];
    if (next == null) return;
    ev.preventDefault();
    selectTab(tabs[(next + tabs.length) % tabs.length], true);
  }

  /* ---------- save / delete ---------- */
  function download() {
    api("GET", "/api/runs/" + state.runId + "/export.md").then(function (md) {
      var url = URL.createObjectURL(new Blob([md], { type: "text/markdown;charset=utf-8" }));
      var a = document.createElement("a");
      var base = (state.name || "검토").replace(/\.pdf$/i, "").replace(/[\\/:*?"<>|]+/g, "_").slice(0, 60);
      a.href = url; a.download = base + "_검토결과.md";
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    }).catch(function (e) { toast(e.message, true); });
  }
  function reset() {
    clearInterval(state.timer);
    state.runId = null; state.result = null; drop("run");
    show("view-intro");
  }
  function deleteRun() {
    var id = state.runId;
    api("DELETE", "/api/runs/" + id + "?confirm=" + id).then(function () {
      reset(); toast("검토 결과를 삭제했습니다.");
    }).catch(function (e) { toast(e.message, true); });
  }

  /* ---------- init ---------- */
  function init() {
    History.init(api, show, function (row) { state.runId = row.id; state.name = row.title; showResult(); });
    $("setup").addEventListener("submit", start);
    $("pdf").addEventListener("change", function (e) { setFile(e.target.files[0] || null); });
    var dz = $("drop");
    ["dragenter", "dragover"].forEach(function (n) {
      dz.addEventListener(n, function (e) { e.preventDefault(); dz.classList.add("over"); });
    });
    ["dragleave", "drop"].forEach(function (n) {
      dz.addEventListener(n, function (e) { e.preventDefault(); dz.classList.remove("over"); });
    });
    dz.addEventListener("drop", function (e) {
      var f = e.dataTransfer && e.dataTransfer.files[0];
      if (f) { try { var dt = new DataTransfer(); dt.items.add(f); $("pdf").files = dt.files; } catch (x) { /* 지원 안 함 */ } setFile(f); }
    });
    Array.prototype.forEach.call(document.querySelectorAll('input[name="mode"]'), function (i) { i.addEventListener("change", refreshSetup); });
    $("tablist").addEventListener("click", function (e) {
      var t = e.target.closest('[role="tab"]');
      if (t) selectTab(t.id, false);
    });
    $("tablist").addEventListener("keydown", tabKeys);
    Array.prototype.forEach.call(document.querySelectorAll('input[name="prio"]'), function (i) {
      i.addEventListener("change", function () { if (i.value) $("only-human").checked = false; renderRevisions(); });
    });
    $("only-human").addEventListener("change", function () { if ($("only-human").checked) setPrio(""); else renderRevisions(); });
    document.addEventListener("keydown", listKeys);
    $("appbar-home").addEventListener("click", function () {
      if (!$("view-result").hidden) reset(); else show("view-intro");
    });
    $("verdict-go").addEventListener("click", function () {
      var radio = document.querySelector('#sev-filter input[value="' + ($("verdict-go").dataset.sev || "") + '"]');
      if (radio) radio.click();
      selectTab("tab-obs", true);
    });
    $("download").addEventListener("click", download);
    $("delete-confirm").addEventListener("change", function () { $("delete-run").disabled = !$("delete-confirm").checked; });
    $("delete-run").addEventListener("click", deleteRun);
    $("new-review").addEventListener("click", reset);
    $("back-to-start").addEventListener("click", reset);
    $("login-claude").addEventListener("click", function () { startLogin("claude"); });
    $("login-codex").addEventListener("click", function () { startLogin("codex"); });
    window.addEventListener("beforeunload", function (e) {
      if (state.busy) { e.preventDefault(); e.returnValue = ""; }
    });

    renderBackends(); renderLoginSetup(); refreshSetup();
    api("GET", "/api/fields").then(loadFields).catch(function () { /* 분야 지정 없이도 사용 가능 */ });
    api("GET", "/api/submission-journals").then(function (journals) {
      journals.forEach(function (journal) {
        var option = el("option", null, journal.name);
        option.value = journal.id; $("target-journal").appendChild(option);
      });
    }).catch(function () {});
    api("GET", "/api/backends").then(updateBackendStatus)
      .catch(function () { /* CLI 상태 확인 실패 시 로컬 안내를 유지 */ }).then(function () {
      state.checking = false;
      renderLoginSetup(); renderBackends(); refreshSetup();
      if (!(state.status.claude && state.status.codex) && !state.setupPoll)
        state.setupPoll = setInterval(pollBackendStatus, 3000);
    });

    var prev = load("run");
    if (prev) {
      try { var p = JSON.parse(prev); state.runId = p.id; state.name = p.name || ""; } catch (e) { drop("run"); }
      if (state.runId) api("GET", "/api/runs/" + state.runId + "/status").then(function (s) {
        if (s.state === "done") {
          // 결과 화면 복원: 분야 이름 목록이 늦게 와도 meta 표시는 코드 값으로 대체된다
          showResult();
        } else if (s.state === "queued" || s.state === "running") beginProgress();
        else { drop("run"); state.runId = null; }
      }).catch(function () { drop("run"); state.runId = null; });
    }
  }
  init();
})();
