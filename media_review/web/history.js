var History = (function () {
  "use strict";
  var modes = {fast: "빠른", balanced: "균형", precise: "정밀"};
  var backends = {cross: "두 AI 함께", claude: "Claude", codex: "ChatGPT", ollama: "이 컴퓨터"};
  var statuses = {done: "완료", running: "진행 중", interrupted: "중단됨"};
  function dateLabel(value) {
    var date = new Date(value);
    if (!value || isNaN(date.getTime())) return "날짜 미확인";
    function pad(n) { return String(n).padStart(2, "0"); }
    return date.getFullYear() + "-" + pad(date.getMonth() + 1) + "-" + pad(date.getDate()) + " " + pad(date.getHours()) + ":" + pad(date.getMinutes());
  }
  function init(api, show, open) {
    var rows = [], list = document.getElementById("history-list"), message = document.getElementById("history-message"), search = document.getElementById("history-search");
    function render() {
      list.replaceChildren();
      var query = search.value.trim().toLowerCase();
      var filtered = rows.filter(function (row) {
        return [row.title, row.source_name, row.mode, row.backend, modes[row.mode], backends[row.backend]].some(function (value) {
          return String(value || "").toLowerCase().includes(query);
        });
      });
      message.textContent = filtered.length ? filtered.length + "건" : "표시할 검토 내역이 없습니다.";
      filtered.forEach(function (row) {
        var item = document.createElement("p"), button = document.createElement("button"), details = document.createElement("span");
        item.className = "h-row"; button.type = "button"; button.className = "h-title"; button.textContent = row.title;
        button.disabled = !row.available;
        button.addEventListener("click", function () { open(row); });
        var statusLabel = statuses[row.status] || "상태 미확인";
        details.className = "h-meta"; details.textContent = " · " + dateLabel(row.date) + " · " + (modes[row.mode] || "모드 미확인") + " · " + (backends[row.backend] || "백엔드 미확인") + " · " + statusLabel + " · 발견 사항 " + row.findings + "건" + (row.available ? "" : " · 결과 없음");
        item.append(button, details); list.appendChild(item);
      });
    }
    search.addEventListener("input", render);
    document.getElementById("history-open").addEventListener("click", function () {
      show("view-history"); message.textContent = "불러오는 중…";
      api("GET", "/api/history").then(function (data) { rows = data; render(); }).catch(function () { message.textContent = "검토 내역을 불러오지 못했습니다."; });
    });
  }
  return {init: init};
}());
