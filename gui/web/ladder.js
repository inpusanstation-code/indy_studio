/* 래더 탭: 래더 뷰어(Studio가 뒤에서 켬) + PLC30에 들어 있는 래더를 기준으로 맞추기 + 래더 AI 대화.
   AI가 ST2 래더 작업본을 고치고, 시뮬레이터로 시험하고, 본 파일(PLC와 같은 것)에 바뀐 프로그램만 넣은 새 .gxw를 만든다.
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
}
async function ladViewer(reload) {
  const f = $("#ladFrame");
  if (f.src && !reload) return;
  $("#ladViewMsg").textContent = "래더 뷰어 켜는 중…";
  const r = await call("ladder_viewer_open");
  if (!r.ok) { $("#ladViewMsg").textContent = "⚠ " + r.msg; return; }
  $("#ladViewMsg").textContent = "";
  f.src = r.url + "/?t=" + Date.now();
}
async function ladBaseInfo() {
  const r = await call("ladder_plc_status");
  if (!r || r.ok === false) { $("#ladBase").textContent = ""; return; }
  const t = (r.template || "").split(/[\\/]/).pop();
  const v = r.base_verified || {};
  $("#ladBase").innerHTML = v.file === t
    ? `본 파일 <b>${esc(t)}</b> <span class="lad-ok">= PLC30 (${esc(v.at || "")} 읽음${v.param === "same" ? ", 파라미터 같음" : ", 파라미터 확인 못 함"})</span>`
    : `본 파일 <b>${esc(t)}</b> <span class="lad-bad">PLC와 같은지 아직 확인 안 함</span>`;
  if (r.inbox_new) $("#ladBase").innerHTML += ` · <span class="lad-ok">plc_read에 새 파일: ${esc(r.inbox_new.split(/[\\/]/).pop())}</span>`;
}
function ladRows(rows) {
  const ko = { same: "같음", diff: "다름", plc_only: "PLC에만 있음", file_only: "파일에만 있음(PLC에 없음)" };
  return (rows || []).map(x => `${x.state === "same" ? "✓" : "✗"} ${x.name}: ${ko[x.state] || x.state}`
    + (x.state === "diff" ? ` (${x.changed}줄)` : "")).join("\n");
}
async function ladPlcRead() {
  const b = $("#ladPlcRead"); b.disabled = true;
  $("#ladPlcOut").textContent = "PLC30에서 프로그램·파라미터 읽는 중… (읽기만)";
  const r = await call("ladder_plc_read");
  b.disabled = false;
  if (!r.ok) { $("#ladPlcOut").textContent = "⚠ " + r.msg; return; }
  const pk = { same: "같음", differ: "다름", unknown: "형식을 몰라 비교 못 함", none: "PLC에서 못 읽음" };
  let t = `PLC ${r.cpu || ""} ${r.at} 읽음${r.via ? " (" + r.via + ": " + r.source + ")" : ""} → ${r.folder}\n본 파일 ${r.base}과 비교:\n` + ladRows(r.compare)
    + `\n파라미터(이더넷 포트 등): ${pk[r.param_vs_base] || r.param_vs_base}`;
  const probs = Object.entries(r.problems || {});
  if (probs.length) t += "\n해독 문제: " + probs.map(([k, v]) => `${k} ${v}`).join("; ");
  if (r.programs_same_as_base && r.param_vs_base === "same") t += "\n→ 본 파일이 PLC와 같습니다. [PLC 기준으로 맞추기]를 누르면 검증 표시가 남습니다.";
  else t += "\n→ 다른 곳이 있습니다. [PLC 기준으로 맞추기]를 누르면 PLC와 똑같은 본 파일(ST2_PLCRead_날짜_시각.gxw)을 만듭니다.";
  $("#ladPlcOut").textContent = t;
}
async function ladPlcBase() {
  if (!confirm("가장 최근에 PLC에서 읽은 래더(프로그램+파라미터)를 기준으로 맞춥니다.\n"
    + "필요하면 ST2_gxw에 ST2_PLCRead_날짜_시각.gxw를 새로 만들고, 래더 AI 작업본을 그 내용으로 다시 시작합니다.\n"
    + "지금 작업본은 work\\_backup 에 백업됩니다. PLC에는 쓰지 않습니다. 진행할까요?")) return;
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
  toast("PLC 기준 본 파일로 맞췄습니다", "ok");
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
