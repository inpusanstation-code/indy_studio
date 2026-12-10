/* 래더 AI 탭: 한국어로 말하면 AI가 ST2 래더 작업본을 고치고, 시뮬레이터로 시험하고, 새 .gxw를 만든다.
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
}
async function ladOpen() {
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
