/* 래더 탭: 래더 뷰어(Studio가 뒤에서 켬) + 고른 PLC에 들어 있는 래더를 기준으로 맞추기 + 래더 AI 대화.
   AI가 고른 PLC의 래더 작업본을 고치고, (ST2면) 시뮬레이터로 시험하고, 본 파일(PLC와 같은 것)에 바뀐 프로그램만 넣은 새 .gxw를 만든다.
   PLC에는 쓰지 않는다(읽기만). app.js 의 call/act/toast/esc 사용 */
"use strict";
const LAD = { session: localStorage.getItem("ladSession") || "", job: "", since: 0, timer: 0 };

function buildLadder() {
  $("#ladSend").onclick = ladSend;
  $("#ladInput").addEventListener("keydown", e => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); ladSend(); } });
  $("#ladNew").onclick = () => { LAD.session = ""; localStorage.removeItem("ladSession"); $("#ladLog").innerHTML = ""; ladSay("sys", "새 대화를 시작합니다."); };
  $("#ladStop").onclick = () => LAD.job && act("ladder_cancel", LAD.job);
  $("#ladProv").onchange = () => act("ladder_save_cfg", { provider: $("#ladProv").value });
  $$(".ladEx").forEach(b => b.onclick = () => { $("#ladInput").value = b.textContent; $("#ladInput").focus(); });
  $("#ladPlcRead").onclick = ladPlcRead;
  $("#ladPlcBase").onclick = ladPlcBase;
  $("#ladInbox").onclick = () => act("ladder_open_inbox");
  $("#ladViewReload").onclick = () => ladViewer(true);
  $("#ladPlc").onchange = ladSelectPlc;
  $("#ladFind").onclick = ladFind;
  ladGutter();
}
// 뷰어 | AI 경계선 끌기 — 비율은 localStorage에 기억
function ladGutter() {
  const g = $("#ladGutter"), split = g.parentElement, view = $(".lad-view");
  const set = pct => { view.style.flexBasis = pct + "%"; };
  const saved = parseFloat(localStorage.getItem("ladSplit") || "");
  if (saved) set(saved);
  g.addEventListener("pointerdown", e => {
    e.preventDefault(); g.setPointerCapture(e.pointerId); g.classList.add("drag"); split.classList.add("dragging");
    const rect = split.getBoundingClientRect();
    const move = ev => {
      const pct = Math.max(20, Math.min(85, (ev.clientX - rect.left) / rect.width * 100));
      set(pct.toFixed(1)); localStorage.setItem("ladSplit", pct.toFixed(1));
    };
    const up = () => { g.classList.remove("drag"); split.classList.remove("dragging");
      g.removeEventListener("pointermove", move); g.removeEventListener("pointerup", up); };
    g.addEventListener("pointermove", move); g.addEventListener("pointerup", up);
  });
  g.addEventListener("dblclick", () => { localStorage.removeItem("ladSplit"); view.style.flexBasis = ""; });
}
// 대상 PLC 바꾸기 (PLC마다 본 파일·작업본·.gxw 폴더 따로, 어느 PLC에도 쓰지 않음)
async function ladSelectPlc() {
  const id = $("#ladPlc").value;
  const r = await call("ladder_plc_select", id);
  if (!r.ok) { toast(r.msg, "err"); return ladBaseInfo(); }
  $("#ladPlcOut").textContent = r.has_ladder ? "" : `${id}: 아직 PLC에서 읽은 래더 파일이 없습니다. GX Works2로 [PLC 읽기] 후 [plc_read 폴더]에 저장하고 [PLC 기준으로 맞추기]를 누르세요. 값 읽기는 바로 됩니다(읽기만).`;
  await ladBaseInfo(); ladViewer(true);
}
// 네트워크에서 PLC 찾기 → 고르면 목록에 넣고 바로 그 PLC 보기 (쓰기 없음)
async function ladFind() {
  const b = $("#ladFind"), out = $("#ladPlcOut");
  b.disabled = true; out.textContent = "같은 네트워크에서 PLC 찾는 중… (10~30초, 접속 확인과 읽기만)";
  try {
    const r = await call("ladder_plc_discover");
    if (!r.ok) { out.textContent = "⚠ " + r.msg; return; }
    if (!r.plcs.length) { out.textContent = `${r.ranges}에서 PLC를 못 찾았습니다.`; return; }
    out.innerHTML = `<b>${esc(r.ranges)}에서 찾은 PLC ${r.plcs.length}대</b> — 눌러서 보기 (MC 포트가 없으면 값은 안 나오고, 래더는 GX Works2 PLC 읽기 파일로 봅니다)<br>` +
      r.plcs.map((p, i) => `<button class="btn small ladFound" data-i="${i}">${esc(p.listed || p.ip)}</button> ${esc(p.ip)}` +
        ` ${p.cpu ? esc(p.cpu) : ""} · ${p.mc_port ? "MC " + p.mc_port : "MC 포트 못 찾음"}${p.melsoft ? " · GX 5007" : ""}` +
        `${p.connected_port ? " · Studio 연결 중 " + p.connected_port : ""}`).join("<br>");
    document.querySelectorAll(".ladFound").forEach(x => x.onclick = async () => {
      const p = r.plcs[+x.dataset.i];
      let id = p.listed;
      if (!id) {
        const a = await call("ladder_plc_add", p.ip, p.mc_port || 0, p.cpu || "");
        if (!a.ok) { toast(a.msg, "err"); return; }
        id = a.plc.id;
      }
      $("#ladPlc").dataset.ids = "";
      await ladBaseInfo();
      $("#ladPlc").value = id;
      await ladSelectPlc();
    });
  } finally { b.disabled = false; }
}
async function ladViewer(reload) {
  const f = $("#ladFrame");
  if (f.src && !reload) return;
  $("#ladViewMsg").textContent = "래더 뷰어 켜는 중…";
  const r = await call("ladder_viewer_open");
  if (!r.ok) { $("#ladViewMsg").textContent = "⚠ " + r.msg; return; }
  if (r.warn) toast(r.warn, "err");
  $("#ladViewMsg").textContent = "";
  f.src = r.url + "/?t=" + Date.now();
}
async function ladBaseInfo() {
  const r = await call("ladder_plc_status");
  if (!r || r.ok === false) { $("#ladBase").textContent = ""; return; }
  if (r.plcs) {
    const sel = $("#ladPlc"), want = r.plcs.map(p => p.id).join();
    if (sel.dataset.ids !== want) {
      sel.innerHTML = r.plcs.map(p => `<option value="${esc(p.id)}" title="${esc(p.note || "")}">${esc(p.id)} ${esc(p.name || "")} (${esc(p.host)}${p.port ? ":" + p.port : ", 값 읽기 없음"})${p.own ? "" : " · 다른 팀"}</option>`).join("");
      sel.dataset.ids = want;
    }
    sel.value = r.plc;
  }
  if (!r.plcs) {                                          // 예전 뷰어가 응답함 (보통 다시 열면 해결)
    $("#ladPlcTitle").textContent = "래더 뷰어가 예전 버전입니다 — [뷰어 새로 고침]을 누르거나 Studio를 다시 켜 주세요";
    $("#ladHow").textContent = ""; return;
  }
  LAD.own = r.own !== false; LAD.plc = r.plc;
  $("#ladPlcTitle").textContent = `기준 = ${r.plc}에 지금 들어 있는 래더` + (LAD.own ? "" : " (다른 팀 PLC — 개선 .gxw만 만들고 PLC에는 쓰지 않음)");
  $("#ladPlcBase").textContent = "PLC 기준으로 맞추기";
  $("#ladGxwNote").textContent = `만든 .gxw는 ${r.gxw_dir || ""} 에 ${r.prefix || "ST2"}_<영문힌트>_날짜_시각.gxw로 저장되고 변경기록.txt에 한 줄 남습니다. `
    + "파라미터(이더넷 포트 등)·코멘트는 본 파일 그대로입니다. GX Works2에서 열어 [프로그램 체크] → PLC STOP → 쓰기는 직접 하세요"
    + (LAD.own ? "." : ` (${r.plc}은 다른 팀 PLC라 그 팀과 확인 후). 시뮬레이터는 ST2만 있습니다.`);
  $("#ladHow").textContent = `PLC 읽기: GX Works2로 ${r.plc} [온라인]→[PLC 읽기](파라미터+프로그램)→[다른 이름으로 저장]으로 ${r.inbox}\\ 에 영문 이름 .gxw로 저장 → [${$("#ladPlcBase").textContent}].`
    + " 이후 만드는 .gxw는 그 파일의 파라미터(이더넷 포트 등)를 그대로 씁니다."
    + ` GX Works2 없이 읽으려면: ${r.plc} PLC 파라미터 [내장 이더넷 포트 설정]→[FTP 설정]을 '사용'으로 한 번 써 두면 [PLC에서 읽어 비교]가 FTP로 직접 읽습니다.`;
  const t = (r.template || "").split(/[\\/]/).pop();
  const v = r.base_verified || {};
  $("#ladBase").innerHTML = v.file === t
    ? `본 파일 <b>${esc(t)}</b> <span class="lad-ok">= ${esc(r.plc)} (${esc(v.at || "")} 읽음${v.param === "same" ? ", 파라미터 같음" : ", 파라미터 확인 못 함"})</span>`
    : t ? `본 파일 <b>${esc(t)}</b> <span class="lad-bad">PLC와 같은지 아직 확인 안 함</span>`
        : `<span class="lad-bad">${esc(r.plc)} 본 파일 없음 — GX Works2로 읽어 저장한 뒤 [PLC 기준으로 맞추기]</span>`;
  if (r.inbox_new) $("#ladBase").innerHTML += ` · <span class="lad-ok">plc_read에 새 파일: ${esc(r.inbox_new.split(/[\\/]/).pop())}</span>`;
}
function ladRows(rows) {
  const ko = { same: "같음", diff: "다름", plc_only: "PLC에만 있음", file_only: "파일에만 있음(PLC에 없음)" };
  return (rows || []).map(x => `${x.state === "same" ? "✓" : "✗"} ${x.name}: ${ko[x.state] || x.state}`
    + (x.state === "diff" ? ` (${x.changed}줄)` : "")).join("\n");
}
async function ladPlcRead() {
  const b = $("#ladPlcRead"); b.disabled = true;
  $("#ladPlcOut").textContent = `${LAD.plc || "PLC30"} 프로그램·파라미터 가져오는 중… (읽기만)`;
  const r = await call("ladder_plc_read");
  b.disabled = false;
  if (!r.ok) { $("#ladPlcOut").textContent = "⚠ " + r.msg; return; }
  const pk = { same: "같음", differ: "다름", unknown: "형식을 몰라 비교 못 함", none: "PLC에서 못 읽음" };
  let t = `PLC ${r.cpu || ""} ${r.at} 읽음${r.via ? " (" + r.via + ": " + r.source + ")" : ""} → ${r.folder}\n본 파일 ${r.base}과 비교:\n` + ladRows(r.compare)
    + `\n파라미터(이더넷 포트 등): ${pk[r.param_vs_base] || r.param_vs_base}`;
  const probs = Object.entries(r.problems || {});
  if (probs.length) t += "\n해독 문제: " + probs.map(([k, v]) => `${k} ${v}`).join("; ");
  if (r.programs_same_as_base && r.param_vs_base === "same") t += "\n→ 본 파일이 PLC와 같습니다. [PLC 기준으로 맞추기]를 누르면 검증 표시가 남습니다.";
  else t += "\n→ 다른 곳이 있거나 아직 본 파일이 없습니다. [PLC 기준으로 맞추기]를 누르면 PLC와 똑같은 본 파일(<접두>_PLCRead_날짜_시각.gxw)을 정합니다.";
  $("#ladPlcOut").textContent = t;
}
async function ladPlcBase() {
  if (!confirm(`가장 최근에 ${LAD.plc}에서 읽은 래더(프로그램+파라미터)를 기준으로 맞춥니다.\n`
    + "필요하면 <접두>_PLCRead_날짜_시각.gxw를 새로 만들고, 그 PLC의 래더 AI 작업본을 그 내용으로 다시 시작합니다.\n"
    + "지금 작업본은 _backup 에 백업됩니다. PLC에는 쓰지 않습니다. 진행할까요?")) return;
  const b = $("#ladPlcBase"); b.disabled = true;
  $("#ladPlcOut").textContent = "PLC 기준 본 파일 맞추는 중…";
  const st = await call("ladder_plc_status");
  let r = { ok: true };
  if (!st.latest_read || st.inbox_new) {                // 새로 읽을 것이 있으면 먼저 읽기(가져오기)
    $("#ladPlcOut").textContent = "PLC에서 읽은 프로그램 가져오는 중…";
    r = await call("ladder_plc_read");
  }
  if (r.ok) r = await call("ladder_plc_base", true);
  b.disabled = false;
  if (!r.ok) { $("#ladPlcOut").textContent = "⚠ " + r.msg; return; }
  $("#ladPlcOut").textContent = `본 파일: ${r.base}\n` + (r.log || []).join("\n")
    + (r.not_in_plc && r.not_in_plc.length ? `\n파일에만 있고 PLC에 없는 프로그램(그대로 둠): ${r.not_in_plc.join(", ")}` : "")
    + (r.work ? `\n작업본 다시 시작: ${r.work.work.join(", ")}` + (r.work.old_work_backup ? ` (이전 작업본 → ${r.work.old_work_backup})` : "") : "");
  toast(`${LAD.plc} 기준 본 파일로 맞췄습니다`, "ok");
  ladBaseInfo(); ladViewer(true);
}
async function ladOpen() {
  ladViewer(false); ladBaseInfo();
  const r = await call("ladder_status");
  if (!r.ok) return;
  $("#ladProv").value = r.cfg.provider;
  $("#ladWarn").textContent = r.viewer_ok ? "" : "⚠ " + r.msg;
  if (!$("#ladLog").children.length) ladSay("sys", LAD.session ? "이전 대화에 이어서 말합니다. [새 대화]로 처음부터 시작할 수 있어요." : "무엇을 바꿀지 한국어로 적어 주세요.");
}
function ladSay(who, text) {
  const d = document.createElement("div");
  d.className = "lad-msg lad-" + who;
  d.innerHTML = esc(text).replace(/\n/g, "<br>");
  $("#ladLog").appendChild(d);
  $("#ladLog").scrollTop = $("#ladLog").scrollHeight;
  return d;
}
async function ladSend() {
  const msg = $("#ladInput").value.trim();
  if (!msg || LAD.job) return;
  ladSay("me", msg);
  const r = await call("ladder_send", msg, LAD.session, $("#ladProv").value, "");
  if (!r.ok) { ladSay("err", r.msg); return; }
  $("#ladInput").value = "";
  LAD.job = r.job; LAD.since = 0;
  $("#ladSend").disabled = true; $("#ladStop").disabled = false;
  LAD.wait = ladSay("step", "생각하는 중…");
  LAD.timer = setInterval(ladPoll, 800);
}
async function ladPoll() {
  const r = await call("ladder_poll", LAD.job, LAD.since);
  if (!r.ok) return ladEnd();
  LAD.since = r.next;
  for (const e of r.events) {
    if (e.type === "step") ladSay("step", "· " + e.text);
    else if (e.type === "say") ladSay("ai", e.text);
    else if (e.type === "done") {
      if (e.text) ladSay("ai", e.text);
      if (e.session) { LAD.session = e.session; localStorage.setItem("ladSession", e.session); }
    } else if (e.type === "error") ladSay("err", e.text);
  }
  if (LAD.wait) LAD.wait.textContent = r.done ? "" : `작업 중… ${r.elapsed}초`;
  if (r.done) ladEnd();
}
function ladEnd() {
  clearInterval(LAD.timer); LAD.job = "";
  if (LAD.wait) { LAD.wait.remove(); LAD.wait = null; }
  $("#ladSend").disabled = false; $("#ladStop").disabled = true;
}
