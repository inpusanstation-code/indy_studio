// [로그] 탭: 통합 서버 /api/logs 를 이어 받아 역별·수준별로 거르고 시간순(최근 위)으로 보여 준다.
(function () {
  const ST_NAME = { st1: "ST1", st2: "ST2", st3: "ST3", line: "통합" };
  const ST_COL = { st1: "#5dade2", st2: "#58d68d", st3: "#f5b041", line: "#aab7b8" };
  const LV_COL = { alarm: "#ff6b5b", warn: "#f7dc6f", info: "" };
  let items = [], seq = 0, shown = false, unseen = 0;
  const box = document.createElement("div");
  box.id = "logview";
  box.style.cssText = "position:absolute;inset:0;display:none;flex-direction:column;background:var(--bg)";
  box.innerHTML = `
    <div style="display:flex;gap:14px;align-items:center;padding:8px 12px;border-bottom:1px solid var(--line);flex-wrap:wrap;font-size:14px">
      ${["st1", "st2", "st3", "line"].map(k => `<label style="color:${ST_COL[k]}"><input type="checkbox" class="lvSt" value="${k}" checked> ${ST_NAME[k]}</label>`).join("")}
      <select id="lvLevel" style="font:inherit;background:var(--panel);color:var(--ink);border:1px solid var(--line)">
        <option value="">전체</option><option value="warn">경고·알람만</option><option value="alarm">알람만</option></select>
      <input id="lvQ" placeholder="찾기 (예: 1320, 정지, M680)" style="font:inherit;width:220px;background:var(--panel);color:var(--ink);border:1px solid var(--line);padding:3px 6px">
      <label><input type="checkbox" id="lvHold"> 멈춤</label>
      <a id="lvDl" href="#" style="color:var(--acc);margin-left:auto">오늘 로그 받기 (JSONL)</a>
      <span id="lvCnt" style="color:var(--sub)"></span>
    </div>
    <div id="lvList" style="flex:1;overflow:auto;font-family:Consolas,'Malgun Gothic',monospace;font-size:13px;padding:4px 0"></div>`;
  document.getElementById("stage").appendChild(box);
  const $ = s => box.querySelector(s);

  const esc = t => String(t).replace(/[&<>]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[c]);
  function render() {
    if (!shown || $("#lvHold").checked) return;
    const sts = new Set([...box.querySelectorAll(".lvSt")].filter(c => c.checked).map(c => c.value));
    const lv = $("#lvLevel").value, q = $("#lvQ").value.trim();
    const rows = items.filter(i => sts.has(i.st) && (!lv || i.level === "alarm" || (lv === "warn" && i.level === "warn"))
      && (!q || (i.text + " " + i.src).includes(q)));
    $("#lvCnt").textContent = rows.length + " / " + items.length + "줄";
    $("#lvList").innerHTML = rows.slice(-1500).reverse().map(i =>
      `<div style="display:flex;gap:10px;padding:2px 12px;border-bottom:1px solid #1c252b;${i.level === "alarm" ? "background:rgba(192,57,43,.18)" : ""}">
        <span style="color:var(--sub);white-space:nowrap">${esc(i.ts.slice(11, 23))}</span>
        <span style="color:${ST_COL[i.st] || "#fff"};width:34px;flex:none">${ST_NAME[i.st] || i.st}</span>
        <span style="color:var(--sub);width:110px;flex:none;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(i.src)}</span>
        <span style="color:${LV_COL[i.level] || "var(--ink)"};white-space:pre-wrap">${esc(i.text)}</span></div>`).join("");
  }
  async function pull() {
    try {
      const r = await (await fetch("/api/logs?limit=2000&after=" + seq, { cache: "no-store" })).json();
      if (r.items.length) {
        if (r.seq < seq) items = [];                 // 서버가 새로 켜짐
        items = items.concat(r.items).slice(-5000);
        if (!shown) unseen += r.items.filter(i => i.level === "alarm").length;
        seq = r.seq; render(); badge();
      } else if (r.seq < seq) { seq = 0; items = []; }
    } catch (e) { /* 서버 응답 없음: 다음에 다시 */ }
  }
  function badge() {
    const t = document.getElementById("logTab");
    if (t) t.textContent = unseen ? "로그 (알람 " + unseen + ")" : "로그";
  }
  window.logShow = on => { shown = on; box.style.display = on ? "flex" : "none"; if (on) { unseen = 0; badge(); render(); } };
  box.addEventListener("input", render);
  $("#lvDl").onclick = e => {
    e.preventDefault();
    const blob = new Blob([items.map(i => JSON.stringify(i)).join("\n") + "\n"], { type: "application/json" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob);
    a.download = "line_log_" + new Date().toISOString().slice(0, 10) + ".jsonl"; a.click();
  };
  pull(); setInterval(pull, 1000);
})();
