/* Indy Studio - frontend
 * Python 호출: call('method', ...args)
 *   pywebview 창 → window.pywebview.api.method(...)
 *   --web 모드(브라우저) → POST /api/method
 */
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const RIDS = ["R1", "R2", "R3"];
const AX_T = ["X", "Y", "Z", "U", "V", "W"];
const AX_J = ["J1", "J2", "J3", "J4", "J5", "J6"];

const S = {
  settings: null, rid: "R1", tab: "conn", status: null, logId: 0,
  progs: {}, tp: {}, pal: {}, files: [], editSig: {},
  jog: { mode: "task", frame: "base", held: new Map(), timer: null },
};
RIDS.forEach(r => {
  S.progs[r] = { name: "", cmds: [], text: [], sel: -1, report: null };
  S.tp[r] = [];
  S.pal[r] = { PICK: null, P1: null, P2: null, P3: null };
});

// ------------------------------------------------------------------ bridge
async function call(name, ...args) {
  try {
    if (window.pywebview && window.pywebview.api) return await window.pywebview.api[name](...args);
    const r = await fetch("/api/" + name, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(args) });
    return await r.json();
  } catch (e) { return { ok: false, msg: String(e) }; }
}
function toast(msg, kind = "") {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast show " + kind;
  clearTimeout(t._h); t._h = setTimeout(() => t.className = "toast " + kind, kind === "err" ? 6000 : 2600);
}
async function act(name, ...args) {
  const r = await call(name, ...args);
  if (r && r.msg) toast(r.msg, r.ok ? "ok" : "err");
  return r || { ok: false };
}
// '신호가 오면 동작' 기능(신호 매핑 · 신호 이름 동작 · K2 핸드셰이크) 겹침 경고
async function overlapOk(draft, what) {
  const r = await call("trigger_overlaps", draft);
  if (!r.ok || !(r.warnings || []).length) return true;
  return confirm(`⚠ 겹침 경고 (${what})\n\n- ${r.warnings.join("\n- ")}\n\n그래도 계속할까요?`);
}
async function refreshOverlaps() {
  const r = await call("trigger_overlaps", null);
  const w = (r.ok && r.warnings) || [];
  $$(".trigWarn").forEach(el => el.innerHTML = w.length ? `<div class="note" style="color:var(--warn);border:1px solid var(--warn);border-radius:6px;padding:6px 8px;margin:6px 0">⚠ 겹침 경고 ${w.length}건<br>- ${w.map(esc).join("<br>- ")}</div>` : "");
}
const cfg = (rid = S.rid) => S.settings.robots.find(r => r.rid === rid);
const st = (rid = S.rid) => (S.status && S.status.robots[rid]) || {};
const f2 = v => (v === undefined || v === null || isNaN(v)) ? "-" : Number(v).toFixed(2);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// ------------------------------------------------------------------ init
async function init() {
  const r = await call("get_settings");
  if (!r.ok) { toast("설정 로드 실패: " + r.msg, "err"); return; }
  S.settings = r.settings;
  $("#envNote").innerHTML =
    (r.have_neuromeka ? "" : "⚠ neuromeka 패키지 없음 → 시뮬레이션만 가능 (pip install neuromeka)<br>") +
    (r.have_mc ? "" : "⚠ pymcprotocol 패키지 없음 → PLC 기능 비활성 (pip install pymcprotocol)<br>") +
    `프로그램 폴더: ${esc(r.program_dir)}`;
  buildNav(); buildRidSeg(); buildConn(); buildJog(); buildProg(); buildPallet();
  buildIO(); buildSafety(); buildPlc(); buildK2(); keepDetails($("#tab-plc")); buildProj(); buildProcLog(); buildVision(); buildLadder(); buildHeader();
  await refreshFiles();
  await pjLoad();
  refreshOverlaps();
  showTab("conn");
  poll(); setInterval(poll, 250);
}
window.addEventListener("pywebviewready", () => { if (!S.settings) init(); });
window.addEventListener("load", () => setTimeout(() => { if (!S.settings && !window.pywebview) init(); }, 300));

function buildHeader() {
  $("#btnEstop").onclick = () => { jogStopAll(); act("estop_all"); };
  // Esc / Pause = 전체 정지 (어느 탭이든, 입력칸에 커서가 있어도). 기존 Indy-Move 의 Esc 중단과 같은 역할
  document.addEventListener("keydown", e => {
    if (e.repeat || !(e.key === "Escape" || e.code === "Pause")) return;
    jogStopAll(); act("estop_all");
  }, true);
  $("#btnHomeAll").onclick = async () => {
    if (!confirm("연결된 모든 로봇을 정지 → DO 전체 OFF(공압 차단) → HOME 이동합니다.\n경로상 장애물이 없는지 확인하세요.")) return;
    toast("전체 HOME 진행 중…"); act("home_all");
  };
  $("#rbHome").onclick = async () => {
    if (!confirm(`${cfg().name}: 정지 → DO 전체 OFF → HOME 이동`)) return;
    toast("HOME 진행 중…"); act("home", S.rid);
  };
  $("#btnUpdate").onclick = studioUpdate;
  $("#btnRestart").onclick = async () => {
    const st = await call("studio_stale");
    const n = (st.files || []).length;
    if (!confirm(`Studio를 끄고 다시 켭니다 (10초쯤).${n ? `\n켠 뒤 바뀐 코드 ${n}개가 적용됩니다.` : ""}\n로봇은 움직이지 않습니다. 계속할까요?`)) return;
    const r = await call("studio_restart", false);
    if (r.ok) toast("다시 켜는 중… 창이 닫혔다가 다시 열립니다");
    else toast(r.msg || "다시 켜지 못함", "err");
  };
  const stale = async () => {                     // 켠 뒤 코드가 바뀌면 버튼을 주황으로 (다시 켜야 적용)
    const st = await call("studio_stale"), b = $("#btnRestart");
    if (!b || !st || !st.ok) return;
    const n = (st.files || []).length;
    b.style.background = n ? "var(--warn)" : ""; b.style.color = n ? "#000" : "";
    b.textContent = n ? `⟳ 다시 켜기 (새 코드 ${n})` : "⟳ 다시 켜기";
    b.title = n ? `켠 뒤 바뀐 파일: ${st.files.join(", ")} - 다시 켜야 적용` : "Studio 끄고 다시 켜기 (로봇이 움직이거나 JOB 중이면 안 됨)";
  };
  stale(); setInterval(stale, 15000);
  $("#rbRecover").onclick = () => act("recover", S.rid);
  $("#rbStop").onclick = () => act("stop", S.rid);
}

// GitHub에서 Studio 최신본 받기 (이 PC 설정·프로젝트·래더 작업본은 그대로)
async function studioUpdate() {
  toast("GitHub 확인 중…");
  const c = await call("update_check");
  if (!c.ok) return toast(c.msg, "err");
  if (c.up_to_date) return toast(`최신입니다 (${c.latest.message})`, "ok");
  const p = c.git ? { ok: true, count: "?", kept: [], local_edit: [] } : await call("update_preview");
  if (!p.ok) return toast(p.msg, "err");
  if (!c.git && !p.count) return toast("바뀐 파일이 없습니다 (이미 최신)", "ok");
  let m = `${c.msg}\n\n받을 파일 ${p.count}개`;
  if ((p.local_edit || []).length) m += `\n이 PC에서 고친 파일도 GitHub 것으로 바뀝니다(백업됨): ${p.local_edit.slice(0, 8).join(", ")}`;
  if ((p.kept || []).length) m += `\n이 PC 설정이라 그대로 둠: ${p.kept.slice(0, 8).join(", ")}${p.kept.length > 8 ? " …" : ""}`;
  m += "\n\n받은 뒤 Studio를 다시 켜야 적용됩니다. 받을까요?";
  if (!confirm(m)) return;
  const r = await call("update_apply");
  if (r.ok) alert(r.msg + (r.kept && r.kept.length ? `\n\n그대로 둔 파일: ${r.kept.join(", ")}` : ""));
  else toast(r.msg, "err");
}

function buildNav() {
  $$("#nav button").forEach(b => b.onclick = () => showTab(b.dataset.tab));
}
function showTab(t) {
  S.tab = t;
  $$("#nav button").forEach(b => b.classList.toggle("active", b.dataset.tab === t));
  $$(".tab").forEach(s => s.classList.toggle("active", s.id === "tab-" + t));
  $("#robotBar").classList.toggle("hidden", ["conn", "vision", "plc", "log", "ladder", "linehmi", "rec"].includes(t));
  if (!PAD_TABS.includes(t)) jogStopAll();
  renderRobotTab();
  if (t === "log") plgLoad(!PLG.loaded);
  if (t === "vision") visOpen();
  if (t === "ladder") ladOpen();
  if (t === "linehmi" && typeof lhOpen === "function") lhOpen();
  if (t === "rec" && typeof recOpen === "function") recOpen();
}
function buildRidSeg() {
  $("#ridSeg").innerHTML = RIDS.map(r => `<button data-v="${r}">${r}</button>`).join("");
  $$("#ridSeg button").forEach(b => b.onclick = () => { jogStopAll(); S.rid = b.dataset.v; renderRobotTab(); });
}
function renderRobotTab() {
  $$("#ridSeg button").forEach(b => { b.classList.toggle("on", b.dataset.v === S.rid);
    const own = cfg(b.dataset.v).enabled; b.classList.toggle("notmine", !own); b.title = own ? "" : "이 PC에서 제어 안 함 (다른 팀 담당)"; });
  if (!cfg().enabled) { const mine = RIDS.find(r => cfg(r).enabled); if (mine) { S.rid = mine; return renderRobotTab(); } }
  renderProg(); renderTp(); renderPalPts(); fillTool(); fillSig(); fillFb(); fillSafety(); fillK2(); renderPts();
}

// ------------------------------------------------------------------ poll
async function poll() {
  const r = await call("status", S.logId);
  if (!r || !r.ok) return;
  S.status = r;
  // header pills
  $("#robotPills").innerHTML = RIDS.map(rid => {
    const s = r.robots[rid], c = cfg(rid);
    if (!c.enabled && !s.connected) return "";
    const cls = !s.connected ? "" : s.fault ? "fault" : (s.owner ? "busy" : "on");
    return `<span class="pill ${cls}" title="${esc(c.ip)}">${rid} ${esc(s.connected ? s.op_name : "OFF")}${s.simulation && s.connected ? " · 가상" : ""}${s.ctrl_sim ? " · 컨트롤러SIM" : ""}${s.violation ? (/EMG/i.test(s.violation) ? " · EMG" : " · 위반") : ""}${s.shared && s.shared.controlling ? " · Studio 제어 중" : ""}${r.k2 && r.k2.channels[rid] && r.k2.channels[rid].skip ? " · <b style='color:var(--err)'>JOB 건너뜀</b>" : ""}</span>`;
  }).join("");
  renderPlcState(r);
  renderAlarmPill(r);
  const cm = r.cam_move, cp = $("#camPill");          // 작업 카메라가 많이 움직이면 (알림만, 라인은 안 멈춤)
  if (cp) {
    const on = !!(cm && cm.warn);
    cp.style.display = on ? "" : "none";
    if (on) { cp.textContent = cm.ok ? `⚠ 작업 카메라 움직임 ${cm.mm} mm · ${cm.deg}°` : "⚠ 작업 카메라 확인"; cp.title = cm.text; }
    if (on && !S.camWarn) toast(cm.text, "err");
    S.camWarn = on;
  }
  try { seqProgPoll(); } catch (e) { }
  if (r.project) { $("#projPill").textContent = "프로젝트: " + r.project.name; $("#projPill").className = "pill" + (r.project.id ? " on" : ""); }
  // robot bar
  const s = st();
  $("#rbLamp").className = "lamp " + (!s.connected ? "" : s.fault ? "fault" : s.owner ? "busy" : "ok");
  $("#rbName").textContent = `${S.rid} ${cfg().name}`;
  $("#rbOp").textContent = s.connected ? s.op_name : "미연결";
  $("#rbOwner").textContent = s.owner || (s.shared && s.shared.controlling ? `Studio가 ${cfg().name} 제어 중` : "");
  $("#rbPose").textContent = s.p && s.p.length ? AX_T.map((a, i) => `${a} ${f2(s.p[i])}`).join("  ") : "";
  // conn cards
  RIDS.forEach(rid => {
    const el = $(`#cs-${rid}`); if (!el) return;
    const x = r.robots[rid];
    el.innerHTML = x.connected ? `<span class="lamp ${x.fault ? "fault" : "ok"}"></span> ${esc(x.op_name)}${x.simulation ? " (앱 내부 가상 로봇)" : ""}${x.ctrl_sim ? " <b style='color:var(--err)'>⚠ 컨트롤러 시뮬레이션 모드(실기 미동작)</b>" : ""}${x.violation ? ` <b style='color:var(--err)'>⚠ ${/EMG/i.test(x.violation) ? "비상정지 회로 열림(EMG)" : esc(x.violation)}</b>` : ""}` +
      (x.last_error ? `<br><span style="color:var(--err)">${esc(x.last_error)}</span>` : "") : "미연결";
    const sh = x.shared || {};
    if (sh.shared) {
      el.innerHTML += sh.controlling
        ? `<br><b style="color:var(--warn)">● Studio가 이 로봇 제어 중</b> (${new Date(sh.since * 1000).toLocaleTimeString()}부터) - Gateway·Conty로 조작하지 마세요. [제어 돌려주기]를 누르면 다른 곳에서 조작할 수 있습니다${sh.note ? `<br><span class="dim">${esc(sh.note)}</span>` : ""}`
        : `<br><span class="dim">다른 곳(Gateway·Conty)에서 조작 가능 - Studio는 접속하지 않음</span>${sh.released ? `<br><span style="color:var(--warn)">마지막 자동 해제: ${esc(sh.released)}</span>` : ""}`;
    }
    $(`#cc-${rid}`).textContent = sh.shared ? (x.connected ? "제어 돌려주기 (해제)" : "제어 가져오기 (연결)") : (x.connected ? "해제" : "연결");
    const own = cfg(rid).enabled;
    $(`#cc-${rid}`).disabled = !own && !x.connected;
    $(`#card-${rid}`).classList.toggle("notmine", !own);
    $(`#cown-${rid}`).innerHTML = own ? "" : "<b style='color:var(--warn)'>제어 안 함</b> - 이 앱은 이 로봇에 접속하지 않습니다 (다른 팀 담당). 켜려면 '이 PC에서 제어' 체크 후 저장";
    const cs = $(`#csim-${rid}`); if (cs) cs.style.display = x.ctrl_sim ? "" : "none";
  });
  if (S.tab === "jog") renderJogLive();
  if (S.tab === "prog") renderRun();
  if (S.tab === "io") renderIoLive();
  if (S.tab === "plc") { renderSigLive(); renderK2Live(); }
  // logs
  if (r.logs && r.logs.length) {
    const box = $("#logBox");
    const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 20;
    r.logs.forEach(l => {
      const d = document.createElement("div");
      d.className = l.level;
      d.textContent = `${l.t} [${l.level}] [${l.src}] ${l.msg}`;
      box.appendChild(d);
      S.logId = l.id;
      if (l.level === "ERROR" && l.src !== "API") toast(`[${l.src}] ${l.msg}`, "err");
    });
    while (box.childNodes.length > 1500) box.removeChild(box.firstChild);
    if (atBottom) box.scrollTop = box.scrollHeight;
  }
}

// ------------------------------------------------------------------ 연결 탭
function buildConn() {
  $("#connCards").innerHTML = RIDS.map(rid => `
    <div class="card" id="card-${rid}">
      <h3>${rid}</h3>
      <div class="form">
        <label>이름<input data-k="name"></label>
        <label>IP<input data-k="ip"></label>
        <label>모델<input data-k="model"></label>
        <label>Index (듀얼암 0/1)<input data-k="index" type="number" min="0" max="1"></label>
        <label class="chk" title="끄면 이 앱은 이 로봇에 접속하지 않고, 이동·IO·HOME·정지·K2·신호 매핑 어느 것도 보내지 않습니다 (다른 팀 담당 로봇)"><input type="checkbox" data-k="enabled"> <b>이 PC에서 제어</b></label>
        <label class="chk" title="실제 컨트롤러에 접속하지 않고 이 앱 안의 가상 로봇으로 동작합니다. Indy 컨트롤러의 시뮬레이션 모드(파란불)와는 다릅니다."><input type="checkbox" data-k="simulation"> 가상 로봇 (앱 내부)</label>
        <label class="chk" title="Studio를 켜면 이 로봇에 자동으로 연결합니다(연결만, 움직이지 않음). '이 PC에서 제어'가 켜진 로봇만. 켤 때 이미 켜져 있던 K2 JOB 요청은 실행하지 않습니다"><input type="checkbox" data-k="auto_connect"> 앱 시작 시 자동 연결</label>
        <label class="chk" title="팀 Gateway·Conty와 같이 쓰는 로봇(ST3). 연결 = Studio가 제어권을 가져옴(로봇·Gateway가 쉬고 있을 때만), 해제 = 다른 곳에서 조작 가능. 연결 중 다른 곳이 로봇을 쓰기 시작하면 Studio가 멈추고 연결을 놓습니다. 자동 연결·K2 JOB·신호 매핑·전체 HOME은 이 로봇에 쓰지 않습니다. 로봇·Gateway 설정은 읽기만 합니다"><input type="checkbox" data-k="shared"> 같이 쓰는 로봇 (Gateway·Conty)</label>
        <label title="같이 쓰는 로봇의 Gateway 웹 주소. 상태(/api/state)만 읽습니다. 비우면 로봇 상태만 확인">Gateway 주소<input data-k="gateway_url" placeholder="http://192.168.3.181:8080"></label>
      </div>
      <div class="row">
        <button class="btn" data-save="${rid}">저장</button>
        <button class="btn run" id="cc-${rid}" data-conn="${rid}">연결</button>
        <button class="btn" id="csim-${rid}" data-csim="${rid}" style="display:none" title="실제 컨트롤러의 Indy 시뮬레이션 모드(파란불)를 끕니다. 켜는 기능은 없습니다.">컨트롤러 시뮬레이션 해제</button>
      </div>
      <div class="stat" id="cs-${rid}">미연결</div>
      <div class="note" id="cown-${rid}"></div>
    </div>`).join("");
  RIDS.forEach(rid => {
    const card = $(`#card-${rid}`), c = cfg(rid);
    $$("[data-k]", card).forEach(i => i.type === "checkbox" ? i.checked = !!c[i.dataset.k] : i.value = c[i.dataset.k] ?? "");
  });
  $$("[data-save]").forEach(b => b.onclick = () => saveConnCard(b.dataset.save));
  $$("[data-csim]").forEach(b => b.onclick = () => act("disable_controller_sim", b.dataset.csim));
  $$("[data-conn]").forEach(b => b.onclick = async () => {
    const rid = b.dataset.conn;
    if (st(rid).connected) return act("disconnect", rid);
    const sv = await saveConnCard(rid, true);
    if (sv && !sv.ok) return;
    b.disabled = true; b.textContent = "연결 중…";
    let cr = await call("connect", rid);
    if (!cr.ok && /^GATEWAY_UNREACHABLE/.test(cr.msg || "") &&
        confirm(cr.msg.replace(/^GATEWAY_UNREACHABLE:\s*/, "") + "\n\nGateway가 꺼져 있거나 로봇을 안 쓰는 게 확실하면 [확인]: 로봇 상태만 확인하고 Studio가 제어를 가져옵니다.")) {
      cr = await call("connect", rid, true);
    }
    toast(cr.msg || (cr.ok ? "연결됨" : "실패"), cr.ok ? "ok" : "err");
    b.disabled = false;
    const r = await call("get_settings"); if (r.ok) { S.settings = r.settings; fillSafety(); }
  });
}
async function saveConnCard(rid, quiet) {
  const card = $(`#card-${rid}`), c = JSON.parse(JSON.stringify(cfg(rid)));
  $$("[data-k]", card).forEach(i => {
    const k = i.dataset.k;
    c[k] = i.type === "checkbox" ? i.checked : (i.type === "number" ? Number(i.value) : i.value.trim());
  });
  return saveRobot(rid, c, quiet);
}
async function saveRobot(rid, c, quiet) {
  const rw = () => ((cfg(rid) || {}).k2 || {}).color_rework, old = rw();
  const r = await call("save_robot", rid, c);
  if (r.settings) S.settings = r.settings;
  if (rw() !== old) renderPts();                 // 교시점 표의 '색 혼합 재작업 켜짐/꺼짐'
  if (!quiet || !r.ok) toast(r.msg || (r.ok ? "저장됨" : "실패"), r.ok ? "ok" : "err");
  return r;
}

// ------------------------------------------------------------------ 조그
function buildJog() {
  $$("#jogMode button").forEach(b => b.onclick = () => {
    jogStopAll(); S.jog.mode = b.dataset.v;
    $$("#jogMode button").forEach(x => x.classList.toggle("on", x === b));
    drawJogRows();
  });
  $$("#jogFrame button").forEach(b => b.onclick = () => {
    jogStopAll(); S.jog.frame = b.dataset.v;
    $$("#jogFrame button").forEach(x => x.classList.toggle("on", x === b));
    drawJogRows();
  });
  drawJogRows();
  window.addEventListener("blur", jogStopAll);
  document.addEventListener("visibilitychange", jogStopAll);
  document.addEventListener("keydown", jogKey);
  document.addEventListener("keyup", jogKey);
  $("#addMovej").onclick = () => addFromPose("movej");
  $("#addMovel").onclick = () => addFromPose("movel");
  $("#tpCapture").onclick = captureTp;
  $("#tpExport").onclick = async () => {
    const list = S.tp[S.rid]; if (!list.length) return toast("티칭 포인트 없음", "err");
    const pos = {}; list.forEach(x => pos[x.name] = { joint: x.q, task: x.p });
    const name = prompt("좌표 파일 이름", $("#progName").value || "points"); if (name === null) return;
    await act("export_positions", S.rid, name, pos); refreshFiles();
  };
  $$("[data-tool]").forEach(b => b.onclick = () => { const [k, a] = b.dataset.tool.split(":"); act("tool", S.rid, k, a); });
}
function drawJogRows() {
  const names = S.jog.mode === "task" ? (S.jog.frame === "tool" ? AX_T.map(n => "툴 " + n) : AX_T) : AX_J;
  const fr = $("#jogFrame"); if (fr) fr.style.opacity = S.jog.mode === "task" ? 1 : 0.35;
  $("#jogRows").innerHTML = names.map((n, i) => `
    <div class="ax">${n}</div>
    <button class="jogbtn" data-ax="${i}" data-dir="-1">−</button>
    <button class="jogbtn" data-ax="${i}" data-dir="1">+</button>
    <div class="val mono" id="jv${i}">-</div>`).join("");
  $$(".jogbtn").forEach(b => {
    b.addEventListener("pointerdown", e => { b.setPointerCapture(e.pointerId); jogPress(+b.dataset.ax, +b.dataset.dir, b); });
    const up = () => jogRelease(+b.dataset.ax, b);
    b.addEventListener("pointerup", up); b.addEventListener("pointercancel", up); b.addEventListener("lostpointercapture", up);
  });
}
// 조그 시작·해제·정지 요청은 보낸 순서대로 서버에 도착해야 한다. 웹 서버가 요청을 동시에 처리해서,
// 키를 짧게 톡 치면 '해제'가 '시작'보다 먼저 처리돼 그 축이 서버에 눌린 채로 남고, 다른 키를 누르는 동안
// 같이 움직여 대각선 이동이 됐다 → 한 줄로 세워서 보냄 + keepalive 에 지금 누른 축 목록을 실어 서버가 맞춤
function jogCall(...a) {
  const p = (S.jog.chain || Promise.resolve()).then(() => call(...a)).catch(() => ({ ok: false }));
  S.jog.chain = p;
  return p;
}
async function jogPress(ax, dir, btn) {
  if (S.jog.held.has(ax)) return;
  S.jog.held.set(ax, btn);
  if (btn) btn.classList.add("active");
  // 프로젝트 탭 패드 조그는 항상 작업좌표 + 베이스 기준 (9 = 위로 Z+).
  // 전에는 조그 탭에서 '툴' 기준을 골라 두면 그 설정이 프로젝트 탭 패드에도 그대로 적용돼,
  // 툴(흡착 파이프)이 아래를 보고 있을 때 9 가 툴 Z+ = 아래·비스듬히로 움직였음
  const pjTab = S.tab !== "jog";
  const mode = pjTab ? "task" : S.jog.mode;
  const frame = pjTab ? "base" : S.jog.frame;
  const r = await jogCall("jog_start", S.rid, mode, ax, dir, $("#jogFine").checked, frame);
  if (!r.ok) { if (r.msg) toast(r.msg, "err"); jogRelease(ax, btn); return; }
  if (!S.jog.timer && S.jog.held.size) S.jog.timer = setInterval(() => call("jog_keepalive", S.rid, [...S.jog.held.keys()]), 100);
}
function jogRelease(ax, btn) {
  if (!S.jog.held.has(ax)) return;
  const b = S.jog.held.get(ax); if (b) b.classList.remove("active");
  S.jog.held.delete(ax);
  jogCall("jog_release", S.rid, ax);
  if (!S.jog.held.size && S.jog.timer) { clearInterval(S.jog.timer); S.jog.timer = null; }
}
function jogStopAll() {
  S.jog.held.forEach(b => b && b.classList.remove("active"));
  S.jog.held.clear();
  if (S.jog.timer) { clearInterval(S.jog.timer); S.jog.timer = null; }
  RIDS.forEach(r => jogCall("jog_stop", r));
}
const KEYMAP = { Numpad8: [0, 1], Numpad2: [0, -1], Numpad6: [1, 1], Numpad4: [1, -1], Numpad9: [2, 1], Numpad3: [2, -1],
  Numpad7: [3, 1], Numpad1: [3, -1], NumpadDivide: [4, 1], NumpadMultiply: [4, -1], NumpadAdd: [5, 1], NumpadSubtract: [5, -1] };
// 패드(숫자키패드) 티칭: 조그·티칭 탭과 프로젝트 탭에서 동작 (기존 Indy-Move / test_hsj 키 배치와 같음)
//   8/2 X · 4/6 Y · 9/3 Z · 7/1 U · / * V · + - W · CapsLock 미세
//   Enter 저장 (조그 탭: 티칭 포인트 / 프로젝트 탭: 선택한 교시점에 교시 → 다음 점 선택)
//   Numpad0 · Home 긴급 HOME · S 흡착 ON/OFF · A BLOW · G 그리퍼 열기/닫기
const PAD_TABS = ["jog", "proj", "vision"];   // 비전 탭: 카메라 보며 패드 조그 (12/16 Dan)
const PAD = { vac: false, grip: false };
function jogKey(e) {
  if (!PAD_TABS.includes(S.tab) || ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) return;
  if (e.type === "keydown" && e.ctrlKey && (e.code === "KeyZ" || e.code === "KeyY") && S.tab === "proj" && pjHas()) {   // 방금 교시한 점 되돌리기
    e.preventDefault();
    if (S.lastUndo === "seq" || (!S.lastTaught && PJ.seq)) return seqUndo(e.code === "KeyY");
    const x = ((PJ.d.points || {})[S.rid] || []).find(p => p.name === S.lastTaught);
    if (!x) return toast("되돌릴 교시가 없습니다 (이 화면에서 방금 교시한 점만 Ctrl+Z)", "err");
    return ptUndo(x, e.code === "KeyY");
  }
  if (e.code === "CapsLock" && e.type === "keyup") { $("#jogFine").checked = e.getModifierState("CapsLock"); padHint(); return; }
  if (e.type === "keydown" && !e.repeat && padKey(e)) { e.preventDefault(); return; }
  const m = KEYMAP[e.code]; if (!m) return;
  e.preventDefault();
  const btn = S.tab === "jog" ? $(`.jogbtn[data-ax="${m[0]}"][data-dir="${m[1]}"]`) : null;
  if (e.type === "keydown") { if (!e.repeat) jogPress(m[0], m[1], btn); }
  else jogRelease(m[0], btn);
}
function renderJogLive() {
  const s = st();
  const vals = S.jog.mode === "task" ? s.p : s.q;
  for (let i = 0; i < 6; i++) { const el = $("#jv" + i); if (el) el.textContent = vals ? f2(vals[i]) : "-"; }
  $("#jogMsg").textContent = s.jog_block ? "⚠ " + s.jog_block : "";
  if (s.p && s.q) {
    $("#poseTbl").innerHTML = AX_T.map((a, i) =>
      `<tr><td class="k">${a}</td><td class="v">${f2(s.p[i])}</td><td style="width:30px"></td><td class="k">${AX_J[i]}</td><td class="v">${f2(s.q[i])}</td></tr>`).join("");
  } else $("#poseTbl").innerHTML = "<tr><td class='dim'>미연결</td></tr>";
}
async function addFromPose(type) {
  const r = await call("capture", S.rid);
  if (!r.ok) return toast(r.msg, "err");
  const c = type === "movej" ? { type, jpos: r.q, vel: null, acc: null, label: "" } : { type, tpos: r.p, vel: null, acc: null, label: "" };
  const pr = S.progs[S.rid];
  pr.cmds.push(c); pr.sel = pr.cmds.length - 1; await redescribe();
  toast(`${type} 추가 (${pr.cmds.length}번)`, "ok");
}
async function captureTp() {
  const r = await call("capture", S.rid);
  if (!r.ok) return toast(r.msg, "err");
  const list = S.tp[S.rid];
  let name = ($("#tpName").value || "").trim() || `WP${list.length + 1}`;
  const ex = list.findIndex(x => x.name === name);
  const item = { name, q: r.q, p: r.p };
  if (ex >= 0) list[ex] = item; else list.push(item);
  $("#tpName").value = ""; renderTp();
}
function renderTp() {
  const list = S.tp[S.rid];
  $("#tpTbl").innerHTML = list.length ? "<tr><th>이름</th><th>X Y Z U V W</th><th></th></tr>" + list.map((x, i) => `
    <tr><td>${esc(x.name)}</td><td>${x.p.map(f2).join(" ")}</td>
    <td style="white-space:nowrap"><button class="btn" data-tpj="${i}">+J</button> <button class="btn" data-tpl="${i}">+L</button> <button class="btn" data-tpd="${i}">✕</button></td></tr>`).join("") : "";
  $$("[data-tpj]").forEach(b => b.onclick = () => pushCmd({ type: "movej", jpos: list[b.dataset.tpj].q, label: list[b.dataset.tpj].name }));
  $$("[data-tpl]").forEach(b => b.onclick = () => pushCmd({ type: "movel", tpos: list[b.dataset.tpl].p, label: list[b.dataset.tpl].name }));
  $$("[data-tpd]").forEach(b => b.onclick = () => { list.splice(+b.dataset.tpd, 1); renderTp(); });
}
async function pushCmd(c) {
  const pr = S.progs[S.rid]; pr.cmds.push(c); pr.sel = pr.cmds.length - 1; await redescribe();
  toast(`${c.type} 추가 (${pr.cmds.length}번)`, "ok");
}

// ------------------------------------------------------------------ 프로그램
const FIELDS = {
  movej: [["jpos", "관절 J1~J6 (deg, 쉼표)", "vec"], ["vel", "속도 % (빈칸=기본)", "num"], ["acc", "가속 %", "num"], ["label", "라벨", "str"]],
  movel: [["tpos", "X,Y,Z,U,V,W (mm/deg)", "vec"], ["vel", "속도 %", "num"], ["acc", "가속 %", "num"], ["label", "라벨", "str"]],
  home: [["label", "라벨", "str"]],
  do: [["addr", "DO 번호", "int"], ["state", "상태", "bool"], ["label", "라벨", "str"]],
  gripper: [["action", "동작", ["close", "open"]], ["label", "라벨", "str"]],
  vacuum: [["action", "동작", ["on", "off", "blow"]], ["label", "라벨", "str"]],
  wait: [["sec", "대기 (초)", "num"], ["label", "라벨", "str"]],
  wait_di: [["addr", "DI 번호", "int"], ["state", "기다릴 상태", "bool"], ["timeout", "타임아웃 (초)", "num"], ["label", "라벨", "str"]],
  plc_write: [["device", "디바이스 (M200)", "str"], ["value", "값", "int"], ["label", "라벨", "str"]],
  wait_plc: [["device", "디바이스", "str"], ["value", "값", "int"], ["timeout", "타임아웃 (초)", "num"], ["label", "라벨", "str"]],
  comment: [["text", "메모", "str"]],
};
const TYPE_NAMES = { movej: "movej 관절이동", movel: "movel 직선이동", home: "HOME", do: "DO 출력", gripper: "그리퍼",
  vacuum: "진공", wait: "대기", wait_di: "DI 대기", plc_write: "PLC 쓰기", wait_plc: "PLC 대기", comment: "메모" };
function buildProg() {
  $("#cmdType").innerHTML = Object.keys(FIELDS).map(k => `<option value="${k}">${TYPE_NAMES[k]}</option>`).join("");
  $("#cmdType").onchange = () => drawForm($("#cmdType").value);
  drawForm("movej");
  $("#cmdAdd").onclick = async () => {
    const c = readForm(); if (!c) return;
    const pr = S.progs[S.rid];
    const at = pr.sel >= 0 ? pr.sel + 1 : pr.cmds.length;
    pr.cmds.splice(at, 0, c); pr.sel = at; await redescribe();
  };
  $("#cmdApply").onclick = async () => {
    const pr = S.progs[S.rid]; if (pr.sel < 0) return toast("행을 선택하세요", "err");
    const c = readForm(); if (!c) return; pr.cmds[pr.sel] = c; await redescribe();
  };
  $("#cmdUp").onclick = () => moveSel(-1);
  $("#cmdDown").onclick = () => moveSel(1);
  $("#cmdDup").onclick = async () => { const pr = S.progs[S.rid]; if (pr.sel < 0) return; pr.cmds.splice(pr.sel + 1, 0, JSON.parse(JSON.stringify(pr.cmds[pr.sel]))); pr.sel++; await redescribe(); };
  $("#cmdDel").onclick = async () => { const pr = S.progs[S.rid]; if (pr.sel < 0) return; pr.cmds.splice(pr.sel, 1); pr.sel = Math.min(pr.sel, pr.cmds.length - 1); await redescribe(); };
  $("#cmdMove").onclick = () => { const pr = S.progs[S.rid]; if (pr.sel < 0) return toast("행을 선택하세요", "err"); act("move_single", S.rid, pr.cmds[pr.sel]); };
  $("#cmdSetPose").onclick = async () => {
    const pr = S.progs[S.rid], c = pr.cmds[pr.sel];
    if (!c || !["movej", "movel"].includes(c.type)) return toast("movej/movel 행을 선택하세요", "err");
    const r = await call("capture", S.rid); if (!r.ok) return toast(r.msg, "err");
    if (c.type === "movej") c.jpos = r.q; else c.tpos = r.p;
    await redescribe(); toast("현재 위치로 갱신", "ok");
  };
  $("#progValidate").onclick = validateProg;
  $("#progRun").onclick = () => runProg(false);
  $("#progLoop").onclick = () => runProg(true);
  $("#progStop").onclick = () => act("stop", S.rid);
  $("#progDry").onclick = openDry;
  $("#progNew").onclick = () => { if (!confirm("편집 중인 프로그램을 비웁니다")) return; Object.assign(S.progs[S.rid], { name: "", cmds: [], text: [], sel: -1, report: null }); renderProg(); };
  $("#progName").oninput = e => S.progs[S.rid].name = e.target.value;
  $("#progExport").onclick = async () => {
    const pr = S.progs[S.rid]; if (!pr.cmds.length) return toast("명령이 없습니다", "err");
    await act("export_program", S.rid, pr.name || "program", pr.cmds, ""); refreshFiles();
  };
  $("#progLoad").onclick = async () => { const f = $("#progFiles").value; if (!f) return; loadInto(await call("import_program", f, S.rid)); };
  $("#progBrowse").onclick = async () => loadInto(await call("browse_import"));
}
function loadInto(r) {
  if (!r.ok) return toast(r.msg, "err");
  const pr = S.progs[S.rid];
  if (pr.cmds.length && !confirm(`${S.rid} 편집기의 기존 명령을 '${r.name}'(${r.commands.length}개)로 교체할까요?`)) return;
  Object.assign(pr, { name: r.name, cmds: r.commands, text: r.text, sel: -1, report: null,
    file: r.file || "", loadedSig: JSON.stringify(r.commands) });
  renderProg(); toast(r.msg, "ok");
}
// 편집기에 '움직임 순서' 파일(IndyProg_SEQ_*.py)을 열어 둔 뒤 교시점(좌표·진입 방향·경유)을 바꾸면
// 편집기 명령은 열 때 계산한 좌표 그대로라 옛 경로로 움직인다 → 손대지 않은 편집기는 새 좌표로 다시 불러옴
async function reloadSeqProgs() {
  let n = 0;
  for (const rid of RIDS) {
    const pr = S.progs[rid];
    if (!pr || !pr.file || !/^IndyProg_SEQ_/.test(pr.file)) continue;
    if (JSON.stringify(pr.cmds) !== pr.loadedSig) {
      toast(`${rid} 편집기의 ${pr.file} 은(는) 고친 내용이 있어 자동으로 다시 불러오지 않았습니다 - 순서의 '열기'로 다시 여세요 (옛 좌표로 움직임)`, "err");
      continue;
    }
    const r = await call("import_program", pr.file, rid);
    if (!r.ok) continue;
    Object.assign(pr, { cmds: r.commands, text: r.text, sel: -1, report: null, loadedSig: JSON.stringify(r.commands) });
    n++;
  }
  if (n) { renderProg(); toast(`편집기에 열린 순서 프로그램 ${n}개를 새 교시점 설정으로 다시 불러왔습니다`, "ok"); }
}
async function refreshFiles() {
  const r = await call("list_programs"); if (!r.ok) return;
  S.files = r.files;
  const opts = r.files.map(f => `<option value="${esc(f.file)}">${f.kind === "program" ? "[동작]" : f.kind === "positions" ? "[좌표]" : "[?]"} ${esc(f.file)}</option>`).join("");
  $("#progFiles").innerHTML = opts || "<option value=''>(programs 폴더 비어 있음)</option>";
  fillSig(); fillK2();
}
async function moveSel(d) {
  const pr = S.progs[S.rid], i = pr.sel, j = i + d;
  if (i < 0 || j < 0 || j >= pr.cmds.length) return;
  [pr.cmds[i], pr.cmds[j]] = [pr.cmds[j], pr.cmds[i]]; pr.sel = j; await redescribe();
}
async function redescribe() {
  const pr = S.progs[S.rid];
  const r = await call("describe", pr.cmds);
  if (!r.ok) { toast(r.msg, "err"); return; }
  pr.cmds = r.commands; pr.text = r.text; pr.report = null; renderProg();
}
function drawForm(type, c) {
  $("#cmdType").value = type;
  $("#cmdForm").innerHTML = FIELDS[type].map(([k, lab, t]) => {
    let v = c ? c[k] : (t === "bool" ? true : "");
    if (t === "vec") v = Array.isArray(v) ? v.map(x => Number(x).toFixed(3)).join(", ") : "";
    if (Array.isArray(t)) return `<label>${lab}<select data-f="${k}">${t.map(o => `<option ${o === v ? "selected" : ""}>${o}</option>`).join("")}</select></label>`;
    if (t === "bool") return `<label>${lab}<select data-f="${k}"><option value="1" ${v ? "selected" : ""}>ON</option><option value="0" ${!v ? "selected" : ""}>OFF</option></select></label>`;
    return `<label style="${t === "vec" ? "grid-column:1/-1" : ""}">${lab}<input data-f="${k}" value="${esc(v ?? "")}"></label>`;
  }).join("");
  if ((type === "movej" || type === "movel") && !c) {
    const s = st(); const v = type === "movej" ? s.q : s.p;
    if (v) $('[data-f="' + (type === "movej" ? "jpos" : "tpos") + '"]').value = v.map(x => Number(x).toFixed(3)).join(", ");
  }
}
function readForm() {
  const type = $("#cmdType").value, c = { type };
  for (const [k, lab, t] of FIELDS[type]) {
    const el = $(`[data-f="${k}"]`); let v = el.value.trim();
    if (t === "vec") {
      const a = v.split(/[,\s]+/).filter(Boolean).map(Number);
      if (a.length !== 6 || a.some(isNaN)) { toast(`${lab}: 숫자 6개 필요`, "err"); return null; }
      v = a;
    } else if (t === "num") v = v === "" ? null : Number(v);
    else if (t === "int") v = parseInt(v, 10);
    else if (t === "bool") v = v === "1";
    c[k] = v;
  }
  return c;
}
function renderProg() {
  const pr = S.progs[S.rid];
  $("#progName").value = pr.name || "";
  const rep = pr.report, run = st().run || {};
  const runningHere = run.running;
  $("#cmdTbl").innerHTML = "<tr><th>#</th><th class='st'></th><th>명령</th><th>라벨</th></tr>" + pr.cmds.map((c, i) => {
    const it = rep && rep.items[i];
    const cls = [i === pr.sel ? "sel" : "", runningHere && run.index === i ? "cur" : "", it && !it.ok ? "bad" : "",
      it && it.warnings.length ? "warn" : "", c.type === "comment" ? "comment" : ""].join(" ");
    const mark = !it ? "" : !it.ok ? "✕" : it.warnings.length ? "!" : "✓";
    return `<tr class="${cls}" data-i="${i}"><td>${i + 1}</td><td class="st">${mark}</td><td class="d">${esc(pr.text[i] || c.type)}</td><td>${esc(c.label || "")}</td></tr>`;
  }).join("");
  $$("#cmdTbl tr[data-i]").forEach(tr => tr.onclick = () => {
    pr.sel = +tr.dataset.i; drawForm(pr.cmds[pr.sel].type, pr.cmds[pr.sel]); renderProg();
  });
  renderReport();
}
function renderReport() {
  const pr = S.progs[S.rid], rep = pr.report, el = $("#valReport");
  if (!rep) { el.innerHTML = ""; return; }
  const lines = [`<div class="${rep.ok ? "o" : "e"}">${rep.ok ? "✓ 사전검증 통과" : "✕ 사전검증 실패"} - 오류 ${rep.errors} / 경고 ${rep.warnings}${rep.connected ? "" : " (미연결: IK/FK 검사 생략)"}</div>`];
  rep.items.forEach(it => {
    it.errors.forEach(e => lines.push(`<div class="e">${it.i + 1}: ${esc(e)}</div>`));
    it.warnings.forEach(w => lines.push(`<div class="w">${it.i + 1}: ${esc(w)}</div>`));
  });
  el.innerHTML = lines.join("");
}
async function validateProg() {
  const pr = S.progs[S.rid];
  if (!pr.cmds.length) return toast("명령이 없습니다", "err");
  $("#valReport").textContent = "검증 중…";
  const r = await call("validate", S.rid, pr.cmds);
  if (!r.ok) return toast(r.msg, "err");
  pr.report = r.report; renderProg();
}
async function runProg(loop) {
  const pr = S.progs[S.rid];
  if (!pr.cmds.length) return toast("명령이 없습니다", "err");
  await validateProg();
  if (!pr.report || !pr.report.ok) return toast("사전검증 실패 - 실행하지 않습니다", "err");
  act("run", S.rid, pr.name || "untitled", pr.cmds, loop);
}
function renderRun() {
  const run = st().run || {};
  const pct = run.total ? Math.round(((run.index + 1) / run.total) * 100) : 0;
  $("#progBar").style.width = (run.running ? pct : run.msg === "완료" ? 100 : pct) + "%";
  $("#progState").textContent = run.name ? `${run.running ? "▶" : "■"} ${run.name}  ${run.index + 1}/${run.total}  loop ${run.loop}  ${run.msg || ""}${run.error ? "  ✕ " + run.error : ""}` : "";
  const pr = S.progs[S.rid];
  const cur = run.running ? run.index : -1;
  $$("#cmdTbl tr[data-i]").forEach(tr => tr.classList.toggle("cur", +tr.dataset.i === cur));
}

// ------------------------------------------------------------------ 팔레타이징
function buildPallet() {
  $("#palBuild").onclick = async () => {
    const P = S.pal[S.rid];
    for (const k of ["PICK", "P1", "P2", "P3"]) if (!P[k]) return toast(`${k} 위치를 먼저 기록하세요`, "err");
    const prm = {
      pick: P.PICK.p, p1: P.P1.p, p2: P.P2.p, p3: P.P3.p,
      rows: +$("#palRows").value, cols: +$("#palCols").value, layers: +$("#palLayers").value, dz: +$("#palDz").value,
      approach: +$("#palApp").value, vel: +$("#palVel").value, acc: +$("#palAcc").value, tool: $("#palTool").value,
      depal: $("#palMode").value === "1", approach_mode: $("#palAM").value, unify: $("#palUnify").value.trim(),
    };
    const r = await call("pallet_build", prm);
    if (!r.ok) return toast(r.msg, "err");
    const pr = S.progs[S.rid];
    if (pr.cmds.length && !confirm(`편집기의 기존 ${pr.cmds.length}개 명령을 교체할까요?`)) return;
    Object.assign(pr, { name: `${prm.depal ? "depallet" : "pallet"}_${prm.rows}x${prm.cols}x${prm.layers}`, cmds: r.commands, text: r.text, sel: -1, report: null });
    $("#palMsg").textContent = r.msg + " → 프로그램 탭에서 사전검증/실행/Export";
    toast(r.msg, "ok"); showTab("prog");
  };
}
function renderPalPts() {
  const P = S.pal[S.rid];
  $("#palPts").innerHTML = "<tr><th>점</th><th>X Y Z U V W</th><th></th></tr>" + ["PICK", "P1", "P2", "P3"].map(k => `
    <tr><td><b>${k}</b></td><td>${P[k] ? P[k].p.map(f2).join(" ") : "<span class='dim'>미기록</span>"}</td>
    <td><button class="btn" data-pcap="${k}">현재 위치 기록</button></td></tr>`).join("");
  $$("[data-pcap]").forEach(b => b.onclick = async () => {
    const r = await call("capture", S.rid); if (!r.ok) return toast(r.msg, "err");
    S.pal[S.rid][b.dataset.pcap] = { q: r.q, p: r.p }; renderPalPts();
  });
}

// ------------------------------------------------------------------ IO / 신호
function buildIO() {
  $("#doAllOff").onclick = () => act("all_do_off", S.rid);
  $("#toolSave").onclick = () => saveSection("tool", "#toolForm");
  buildTcp();
  $("#fbSave").onclick = () => saveSection("feedback", "#fbForm");
  $("#sigAdd").onclick = () => { readSig(); S.editSig[S.rid].push({ enabled: true, name: "SIG", source: "robot_di", address: "0", action: "run", program: "", loop: false }); drawSig(); };
  $("#sigSave").onclick = async () => { readSig();
    if (!await overlapOk({ rid: S.rid, signals: S.editSig[S.rid] }, "신호 매핑 저장")) return;
    const c = JSON.parse(JSON.stringify(cfg())); c.signals = S.editSig[S.rid]; await saveRobot(S.rid, c); refreshOverlaps(); };
}
function renderIoLive() {
  const s = st(), io = s.io || { di: {}, do: {} };
  const keys = o => { const k = Object.keys(o).map(Number); return k.length ? k.sort((a, b) => a - b) : [...Array(16).keys()]; };
  $("#doGrid").innerHTML = keys(io.do).map(a => `<div class="io ${io.do[a] ? "on" : ""}" data-do="${a}">DO${a}</div>`).join("");
  $$("[data-do]").forEach(d => d.onclick = () => act("set_do", S.rid, +d.dataset.do, !io.do[d.dataset.do]));
  $("#diHint").textContent = s.simulation ? "가상 로봇: 클릭 = 강제 입력" : "";
  $("#diGrid").innerHTML = keys(io.di).map(a => `<div class="io di ${s.simulation ? "sim" : ""} ${io.di[a] ? "on" : ""}" data-di="${a}">DI${a}</div>`).join("");
  if (s.simulation) $$("[data-di]").forEach(d => d.onclick = () => call("sim_set_di", S.rid, +d.dataset.di, !io.di[d.dataset.di]));
}
const TOOL_F = [["gripper_close_do", "그리퍼 닫기 DO", "int"], ["gripper_open_do", "그리퍼 열기 DO", "int"], ["double_solenoid", "더블 솔레노이드", "bool"],
  ["gripper_close_delay", "닫기 대기(s)", "num"], ["gripper_open_delay", "열기 대기(s)", "num"], ["vacuum_do", "진공 DO", "int"],
  ["blow_do", "BLOW DO", "int"], ["use_blow", "BLOW 사용", "bool"], ["vacuum_delay", "진공 대기(s)", "num"], ["blow_time", "BLOW 시간(s)", "num"],
  ["home_off_do", "HOME 시 OFF 할 DO (빈칸=전부)", "list"]];
const FB_F = [["busy_device", "BUSY 비트 (예 M300)", "str"], ["done_device", "DONE 비트", "str"], ["error_device", "ERROR 비트", "str"], ["home_device", "HOME 완료 비트", "str"]];
function formHtml(fields, obj) {
  return fields.map(([k, lab, t]) => {
    if (t === "bool") return `<label class="chk"><input type="checkbox" data-s="${k}" data-t="${t}" ${obj[k] ? "checked" : ""}> ${lab}</label>`;
    const v = t === "list" ? (obj[k] || []).join(",") : obj[k];
    return `<label>${lab}<input data-s="${k}" data-t="${t}" value="${esc(v ?? "")}"></label>`;
  }).join("");
}
function formRead(sel, target) {
  $$("[data-s]", $(sel)).forEach(i => {
    const t = i.dataset.t, k = i.dataset.s;
    target[k] = t === "bool" ? i.checked : t === "int" ? parseInt(i.value, 10) : t === "num" ? Number(i.value)
      : t === "list" ? i.value.split(/[,\s]+/).filter(Boolean).map(Number) : t === "vec" ? i.value.split(/[,\s]+/).filter(Boolean).map(Number) : i.value.trim();
  });
}
function fillTool() { $("#toolForm").innerHTML = formHtml(TOOL_F, cfg().tool); fillTcp(); }
function fillTcp() {
  const t = cfg().tcp || [0, 0, 0, 0, 0, 0];
  $("#tcpIn").innerHTML = AX_T.map((a, i) => `<label class="small">${a} <input type="number" step="0.1" data-tcp="${i}" value="${Number(t[i] || 0)}" style="width:70px"></label>`).join("");
  $("#tcpNow").textContent = t.some(v => Math.abs(v) > 1e-9) ? `현재 [${t.map(v => +Number(v).toFixed(2)).join(", ")}]` : "현재 0 (플랜지 기준)";
}
function buildTcp() {
  const read = () => $$("[data-tcp]").map(i => Number(i.value || 0));
  $("#tcpSave").onclick = async () => {
    const v = read();
    if (!confirm(`${S.rid} TCP 를 [${v.join(", ")}] 로 바꿉니다.\n교시점은 관절값 그대로, 좌표만 새 기준으로 환산됩니다.`)) return;
    const r = await call("tcp_save", S.rid, v); toast(r.msg, r.ok ? "ok" : "err");
    if (r.ok) { if (r.settings) S.settings = r.settings; await pjLoad(r); fillTcp(); }
  };
  $("#tcpZero").onclick = () => { $$("[data-tcp]").forEach(i => i.value = 0); toast("0 으로 채움 → [TCP 저장]"); };
  $("#tcpTest").onclick = async () => {
    const t = cfg().tcp || [];
    const deg = Number($("#tcpTestDeg").value || 10), vel = Number($("#tcpTestVel").value || 10);
    if (!confirm(`TCP 확인 동작 (TCP [${t.join(", ")}])\n지금 위치에서 끝점은 그대로 두고 손목을 ±${deg}° 기울이고 ±${deg * 2}° 돌린 뒤 원위치합니다.\n주변에 부딪힐 것이 없는 빈 공간에서, 컵 끝 아래 뾰족한 표시를 두고 실행하세요. (Esc = 정지)`)) return;
    act("tcp_test", S.rid, deg, vel);
  };
  $("#tcpCtrl").onclick = async () => { const r = await call("tcp_ctrl_info", S.rid); toast(r.info || r.msg, r.ok ? "ok" : "err"); };
  const pv = async a => { const r = await call("tcp_pivot", S.rid, a); $("#pvMsg").textContent = `기록 ${r.n ?? 0}개 · ${r.msg}`; if (!r.ok) toast(r.msg, "err");
    if (r.tcp_xyz) { r.tcp_xyz.forEach((v, i) => $(`[data-tcp="${i}"]`).value = v); toast(r.msg); } };
  $("#pvAdd").onclick = () => pv("add"); $("#pvCalc").onclick = () => pv("calc"); $("#pvClr").onclick = () => pv("clear");
}
function fillFb() { $("#fbForm").innerHTML = formHtml(FB_F, cfg().feedback); }
async function saveSection(key, sel) {
  const c = JSON.parse(JSON.stringify(cfg())); formRead(sel, c[key]); await saveRobot(S.rid, c);
}
function fillSig() { S.editSig[S.rid] = JSON.parse(JSON.stringify(cfg().signals || [])); drawSig(); }
function drawSig() {
  const list = S.editSig[S.rid] || [];
  const progOpts = sel => `<option value=""></option>` + S.files.filter(f => f.kind === "program" || f.kind === "positions")
    .map(f => `<option ${f.file === sel ? "selected" : ""}>${esc(f.file)}</option>`).join("") +
    (sel && !S.files.some(f => f.file === sel) ? `<option selected>${esc(sel)}</option>` : "");
  $("#sigTbl").innerHTML = "<tr><th>사용</th><th>이름</th><th>source</th><th>PLC</th><th>DI번호/디바이스</th><th>동작</th><th>프로그램 (run)</th><th>반복</th><th></th></tr>" +
    list.map((s, i) => `<tr data-si="${i}">
      <td><input type="checkbox" data-g="enabled" ${s.enabled ? "checked" : ""}></td>
      <td><input data-g="name" value="${esc(s.name)}"></td>
      <td><select data-g="source"><option ${s.source === "robot_di" ? "selected" : ""}>robot_di</option><option ${s.source === "plc" ? "selected" : ""}>plc</option></select></td>
      <td>${s.source === "plc" ? plcSel('data-g="plc"', s.plc, " ") : '<span class="dim">-</span>'}</td>
      <td><input data-g="address" value="${esc(s.address)}" style="width:80px"></td>
      <td><select data-g="action">${["run", "stop", "home", "recover", "estop"].map(a => `<option ${s.action === a ? "selected" : ""}>${a}</option>`).join("")}</select></td>
      <td><select data-g="program">${progOpts(s.program)}</select></td>
      <td><input type="checkbox" data-g="loop" ${s.loop ? "checked" : ""}></td>
      <td><button class="btn" data-sdel="${i}">✕</button></td></tr>`).join("");
  $$("[data-sdel]").forEach(b => b.onclick = () => { readSig(); list.splice(+b.dataset.sdel, 1); drawSig(); });
}
function readSig() {
  const list = S.editSig[S.rid];
  $$("#sigTbl tr[data-si]").forEach(tr => {
    const s = list[+tr.dataset.si];
    $$("[data-g]", tr).forEach(i => s[i.dataset.g] = i.type === "checkbox" ? i.checked : i.value.trim());
  });
}

// ------------------------------------------------------------------ 안전설정
const SAFE_F = [["x_min", "X 최소 (mm)", "num"], ["x_max", "X 최대", "num"], ["y_min", "Y 최소", "num"], ["y_max", "Y 최대", "num"],
  ["z_min", "Z 최소 (바닥)", "num"], ["z_max", "Z 최대", "num"], ["reach_max_mm", "최대 도달반경", "num"], ["reach_min_mm", "베이스 금지반경(XY)", "num"],
  ["joint_margin_deg", "관절 여유각 (deg)", "num"], ["vel_max", "속도 상한 %", "int"], ["acc_max", "가속 상한 %", "int"],
  ["default_vel", "기본 속도 %", "int"], ["default_acc", "기본 가속 %", "int"], ["warn_joint_step_deg", "큰 회전 경고 (deg)", "num"],
  ["max_joint_step_deg", "1회 회전 거부 (deg)", "num"], ["path_samples", "직선경로 검사 샘플수", "int"], ["ik_jump_deg", "자세반전 판정 (deg)", "num"],
  ["singular_j5_deg", "손목특이점 |J5|<", "num"], ["singular_j3_deg", "팔펴짐 |J3|<", "num"], ["move_timeout_s", "동작 타임아웃 (s)", "num"],
  ["task_motion_enabled", "직선(작업좌표) 이동 허용 - 끄면 movel·작업좌표 조그 거부, 관절 이동만 (ST3 규칙)", "bool"]];
const HOME_F = [["home_jpos", "HOME 관절값 J1~J6", "vec"], ["home_vel", "HOME 속도 %", "int"], ["home_acc", "HOME 가속 %", "int"], ["home_retract_mm", "HOME 전 Z+ 후퇴 (mm, 0=안함)", "num"]];
function fillSafety() {
  const c = cfg(), s = c.safety;
  $("#limTbl").innerHTML = "<tr><th></th>" + AX_J.map(j => `<th>${j}</th>`).join("") + "</tr>" +
    ["joint_lower", "joint_upper"].map(k => `<tr><td>${k === "joint_lower" ? "하한" : "상한"}</td>` +
      s[k].map((v, i) => `<td><input type="number" data-lim="${k}" data-i="${i}" value="${v}"></td>`).join("") + "</tr>").join("");
  $("#limAuto").checked = s.read_limits_from_controller;
  $("#safeForm").innerHTML = formHtml(SAFE_F, s);
  S.hv = JSON.parse(JSON.stringify(c.home_via || []));
  S.vv = JSON.parse(JSON.stringify(c.vias || [])); drawVv();
  $("#hvOn").checked = !!c.home_via_enabled; $("#hvVel").value = c.home_via_vel ?? 20; $("#hvAcc").value = c.home_via_acc ?? 20; $("#hvSkip").value = c.home_via_skip_deg ?? 5;
  drawHv();
  $("#homeForm").innerHTML = HOME_F.map(([k, lab, t]) => `<label style="${t === "vec" ? "grid-column:1/-1" : ""}">${lab}<input data-s="${k}" data-t="${t}" value="${esc(t === "vec" ? c[k].join(", ") : c[k])}"></label>`).join("");
}
function drawHv() {
  if (!Array.isArray(S.hv)) S.hv = [];
  const L = S.hv;
  $("#hvTbl").innerHTML = !L.length ? "<tr><td class='dim'>경유점 없음 - 로봇을 거칠 자세로 옮기고 [+ 현재 위치를 경유점으로]</td></tr>" :
    "<tr><th>순서</th>" + AX_J.map(j => `<th>${j}</th>`).join("") + "<th></th></tr>" + L.map((q, i) => `<tr data-hv="${i}"><td>${i + 1}</td>` +
      q.map((v, k) => `<td><input type="number" step="0.1" data-hk="${k}" value="${Number(v).toFixed(2)}" style="width:68px"></td>`).join("") +
      `<td style="white-space:nowrap"><button class="btn" data-hvre="${i}" title="현재 위치로 다시 교시">교시</button>
        <button class="btn run" data-hvgo="${i}" title="이 경유점 자세로 경유 속도로 이동해서 위치 확인 (사전검증 후)">▶ 안전 이동</button>
        <button class="btn" data-hvup="${i}" ${i ? "" : "disabled"}>▲</button><button class="btn" data-hvdn="${i}" ${i < L.length - 1 ? "" : "disabled"}>▼</button>
        <button class="btn" data-hvx="${i}">✕</button></td></tr>`).join("") + `<tr><td>→</td><td colspan="6" class="dim">HOME ${esc((cfg().home_jpos || []).join(", "))}</td><td></td></tr>`;
  const curQ = () => { const st = S.status && S.status.robots[S.rid]; if (!st || !st.connected || !Array.isArray(st.q)) { toast("로봇이 연결돼 있어야 현재 위치를 읽을 수 있습니다", "err"); return null; } return st.q.map(v => Math.round(v * 100) / 100); };
  $$("[data-hvre]").forEach(b => b.onclick = () => { readHv(); const q = curQ(); if (q) { L[+b.dataset.hvre] = q; drawHv(); toast(`경유점 ${+b.dataset.hvre + 1} 다시 교시 → [저장]`); } });
  $$("[data-hvup]").forEach(b => b.onclick = () => { readHv(); const i = +b.dataset.hvup; [L[i - 1], L[i]] = [L[i], L[i - 1]]; drawHv(); });
  $$("[data-hvdn]").forEach(b => b.onclick = () => { readHv(); const i = +b.dataset.hvdn; [L[i + 1], L[i]] = [L[i], L[i + 1]]; drawHv(); });
  $$("[data-hvx]").forEach(b => b.onclick = () => { readHv(); L.splice(+b.dataset.hvx, 1); drawHv(); });
  $$("[data-hvgo]").forEach(b => b.onclick = () => { readHv(); const i = +b.dataset.hvgo; viaGo(L[i], `HOME 경유점 ${i + 1}`); });
  $("#hvAdd").onclick = () => { readHv(); const q = curQ(); if (q) { L.push(q); drawHv(); toast(`경유점 ${L.length} 추가 → [저장]`); } };
}
async function viaGo(q, label, vset) {
  if (!q || q.length !== 6) return toast("관절값 6개가 필요합니다", "err");
  if (!confirm(`${S.rid} 를 '${label}' 자세 [${q.map(v => Number(v).toFixed(1)).join(", ")}] 로 옮깁니다 (경유 속도, 사전검증 후). 툴 Z 교시점에 있으면 먼저 툴 방향으로 빠지고, 경유점이 더 높으면 먼저 수직으로 올라갑니다. 주변을 확인하세요.`)) return;
  act("via_move_safe", S.rid, q, label, vset || "");
}
function drawVv() {
  if (!Array.isArray(S.vv)) S.vv = [];          // 설정에 vias 가 없을 때 새 배열을 S.vv 에 붙여야 추가한 점이 화면에 남음
  const L = S.vv;
  $("#vvTbl").innerHTML = !L.length ? "<tr><td class='dim'>등록한 경유점 없음 - 로봇을 거칠 자세로 옮기고 이름을 넣은 뒤 [+ 현재 위치를 이 이름으로]</td></tr>" :
    "<tr><th>이름</th>" + AX_J.map(j => `<th>${j}</th>`).join("") + `<th title="이 경유점을 지날 때 속도 %. 비우면 위 HOME 경유점의 '경유 속도 %' (${cfg().home_via_vel})">속도 %</th><th title="비우면 위 '가속 %' (${cfg().home_via_acc})">가속 %</th><th></th></tr>` + L.map((v, i) => `<tr data-vv="${i}"><td><input data-vn value="${esc(v.name)}" style="width:120px"></td>` +
      (v.q || []).map((x, k) => `<td><input type="number" step="0.1" data-vk="${k}" value="${Number(x).toFixed(2)}" style="width:68px"></td>`).join("") +
      `<td><input type="number" min="1" max="100" data-vvel value="${v.vel || ""}" placeholder="${cfg().home_via_vel}" style="width:56px"></td><td><input type="number" min="1" max="100" data-vacc value="${v.acc || ""}" placeholder="${cfg().home_via_acc}" style="width:56px"></td>` +
      `<td style="white-space:nowrap"><button class="btn" data-vvre="${i}" title="현재 위치로 다시 교시">교시</button>
        <button class="btn run" data-vvgo="${i}" title="이 경유점 자세로 경유 속도로 이동해서 위치 확인 (사전검증 후)">▶ 안전 이동</button>
        <button class="btn" data-vvx="${i}">✕</button></td></tr>`).join("");
  $$("[data-vvgo]").forEach(b => b.onclick = () => { readVv(); const v = L[+b.dataset.vvgo]; viaGo(v.q, v.name || "경유점", v.name); });
  const curQ = () => { const st = S.status && S.status.robots[S.rid]; if (!st || !st.connected || !Array.isArray(st.q)) { toast("로봇이 연결돼 있어야 현재 위치를 읽을 수 있습니다", "err"); return null; } return st.q.map(v => Math.round(v * 100) / 100); };
  $$("[data-vvre]").forEach(b => b.onclick = () => { readVv(); const q = curQ(); if (q) { L[+b.dataset.vvre].q = q; drawVv(); toast("다시 교시 → [저장]"); } });
  $$("[data-vvx]").forEach(b => b.onclick = () => { readVv(); L.splice(+b.dataset.vvx, 1); drawVv(); });
  $("#vvAdd").onclick = async () => { readVv(); const n = $("#vvName").value.trim();
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(n)) return toast("이름은 영문·숫자·_ (예: VISION_UP)", "err");
    if (L.some(x => x.name === n)) return toast("이미 있는 이름 - 표에서 [교시]로 다시 잡으세요", "err");
    const q = curQ(); if (!q) return;
    L.push({ name: n, q }); $("#vvName").value = ""; drawVv();
    const c = JSON.parse(JSON.stringify(cfg())); if (!readHvInto(c)) return;   // 추가하면 바로 저장 (교시점 '경유' 드롭다운에 바로 보이게)
    await saveRobot(S.rid, c); fillSafety(); renderPts(); toast(`경유점 ${n} 추가·저장`, "ok"); };
}
function readVv() { $$("#vvTbl tr[data-vv]").forEach(tr => { const v = S.vv[+tr.dataset.vv]; v.name = $("[data-vn]", tr).value.trim(); $$("[data-vk]", tr).forEach(i => v.q[+i.dataset.vk] = Number(i.value));
  for (const k of ["vel", "acc"]) { const n = parseInt($(`[data-v${k}]`, tr).value, 10); if (n >= 1 && n <= 100) v[k] = n; else delete v[k]; } }); }
function readHv() { $$("#hvTbl tr[data-hv]").forEach(tr => { const q = S.hv[+tr.dataset.hv]; $$("[data-hk]", tr).forEach(i => q[+i.dataset.hk] = Number(i.value)); }); }
function readHvInto(c) {
  readHv();
  c.home_via = S.hv; c.home_via_enabled = $("#hvOn").checked;
  readVv(); c.vias = (S.vv || []).filter(v => v.name);
  if (new Set(c.vias.map(v => v.name)).size !== c.vias.length) { toast("경유점 이름이 겹칩니다", "err"); return false; }
  c.home_via_vel = Number($("#hvVel").value || 20); c.home_via_acc = Number($("#hvAcc").value || 20); c.home_via_skip_deg = Number($("#hvSkip").value || 5);
  if (c.home_via_enabled && !c.home_via.length) {   // 경유점을 다 지움 = 경유 끄기 (전에는 저장 거부라 지운 게 안 남았음)
    c.home_via_enabled = false; $("#hvOn").checked = false;
    const uses = (((PJ.d && PJ.d.points) || {})[S.rid] || []).filter(x => x.via === "@home" || x.via === true).map(x => x.name);
    toast("HOME 경유점이 없어 '경유점 사용'을 껐습니다" + (uses.length ? ` · 주의: ${uses.join(", ")} 은(는) 'HOME 경유점'을 쓰도록 돼 있어 그 점으로 갈 때 멈춥니다 (교시점 표 '경유'를 바꾸세요)` : ""), uses.length ? "err" : "ok");
  }
  return true;
}
function buildSafety() {
  const readHome = c => {                     // HOME 칸(속도·가속·관절값)은 어느 [저장]을 눌러도 같이 저장 (예전엔 맨 아래 [저장]만 읽어 경유점 [저장]을 누르면 사라짐)
    formRead("#homeForm", c);
    if (!Array.isArray(c.home_jpos) || c.home_jpos.length !== 6 || c.home_jpos.some(isNaN)) { toast("HOME 관절값: 숫자 6개", "err"); return false; }
    return true;
  };
  $("#vvSave").onclick = async () => { const c = JSON.parse(JSON.stringify(cfg())); if (!readHome(c) || !readHvInto(c)) return; await saveRobot(S.rid, c); fillSafety(); renderPts(); };
  $("#hvSave").onclick = async () => { const c = JSON.parse(JSON.stringify(cfg())); if (!readHome(c) || !readHvInto(c)) return; await saveRobot(S.rid, c); fillSafety(); };
  $("#safeSave").onclick = async () => {
    const c = JSON.parse(JSON.stringify(cfg()));
    formRead("#safeForm", c.safety);
    $$("[data-lim]").forEach(i => c.safety[i.dataset.lim][+i.dataset.i] = Number(i.value));
    c.safety.read_limits_from_controller = $("#limAuto").checked;
    formRead("#homeForm", c);
    if (!readHvInto(c)) return;
    if (!Array.isArray(c.home_jpos) || c.home_jpos.length !== 6 || c.home_jpos.some(isNaN)) return toast("HOME 관절값: 숫자 6개", "err");
    await saveRobot(S.rid, c); fillSafety();
  };
  $("#limRead").onclick = async () => { const r = await act("reload_limits", S.rid); if (r.settings) { S.settings = r.settings; fillSafety(); } };
}

// ------------------------------------------------------------------ PLC
const PLC_F = [["name", "이름", "str"], ["ip", "PLC IP", "str"], ["port", "포트", "int"], ["plctype", "PLC 종류", ["Q", "L", "QnA", "iQ-R", "iQ-L"]],
  ["commtype", "통신코드", ["binary", "ascii"]], ["poll_ms", "감시 주기 (ms)", "int"], ["enabled", "시작 시 자동 연결", "bool"]];
function buildPlc() {
  const p = S.settings.plc;
  $("#plcForm").innerHTML = PLC_F.map(([k, lab, t]) => Array.isArray(t)
    ? `<label>${lab}<select data-s="${k}" data-t="str">${t.map(o => `<option ${p[k] === o ? "selected" : ""}>${o}</option>`).join("")}</select></label>`
    : formHtml([[k, lab, t]], p)).join("");
  $("#routerOn").checked = S.settings.signal_router_enabled;
  S.editPlcs = JSON.parse(JSON.stringify(S.settings.plcs || []));
  drawPlcs();
  $("#plcsAdd").onclick = () => { readPlcs(); const n = S.editPlcs.length + 2;
    S.editPlcs.push({ name: n === 2 ? "MAIN" : `PLC${n}`, enabled: true, ip: "192.168.3.", port: 5011, plctype: "Q", commtype: "binary", poll_ms: 50, allow_write: false, note: "" }); drawPlcs(); };
  $("#plcsSave").onclick = async () => { readPlcs(); const r = await act("plcs_save", S.editPlcs);
    if (r.ok && r.settings) { S.settings = r.settings; S.editPlcs = JSON.parse(JSON.stringify(S.settings.plcs || [])); drawPlcs(); } };
  const save = async () => { const c = { ...S.settings.plc }; formRead("#plcForm", c); S.settings.plc = c; return act("save_plc", c, $("#routerOn").checked); };
  $("#plcSave").onclick = save;
  $("#plcConn").onclick = async () => { await save(); act("plc_connect"); };
  $("#plcDisc").onclick = () => act("plc_disconnect");
  $("#routerOn").onchange = async e => {
    if (e.target.checked && !await overlapOk(null, "신호 감시 시작")) { e.target.checked = false; return; }
    act("router_enable", e.target.checked); refreshOverlaps();
  };
  const plcDev = () => { const d = $("#plcDev").value.trim().toUpperCase(); if (!d) { toast("디바이스를 입력하세요 (예: M100, D200)", "err"); $("#plcDev").focus(); } return d; };
  $("#plcRead").onclick = async () => { const d = plcDev(); if (!d) return; const r = await call("plc_read", d); $("#plcTestOut").textContent = r.ok ? `${d} = ${r.value}` : r.msg; };
  $("#plcWrite").onclick = async () => { const d = plcDev(); if (!d) return; await act("plc_write", d, Number($("#plcVal").value || 0)); };
  $("#logClear").onclick = () => $("#logBox").innerHTML = "";
  $("#scanIp").value = S.settings.plc.ip;
  call("plc_discover_info").then(r => { if (!r.ok) return;
    if (!$("#discRange").value) $("#discRange").value = r.ranges;
    $("#discLocal").textContent = r.local.length ? `이 PC: ${r.local.join(", ")}` : "이 PC의 네트워크 주소를 찾지 못함 (랜선 확인)"; });
  $("#discBtn").onclick = plcDiscover;
  call("plc_scan_default").then(r => { if (r.ok) { SCAN.def = r.spec; SCAN.ranges = parseRanges(r.spec); drawChips(); } });
  $("#scanBtn").onclick = plcScan;
  const addTxt = () => { const t = $("#scanAdd").value.trim(); if (!t) return; const add = parseRanges(t);
    if (!add.length) return toast("형식: 5000-5010 또는 6000 (쉼표로 여러 개)", "err");
    SCAN.ranges = mergeRanges(SCAN.ranges.concat(add)); $("#scanAdd").value = ""; drawChips(); };
  $("#scanAddBtn").onclick = addTxt;
  $("#scanAdd").onkeydown = e => { if (e.key === "Enter") addTxt(); };
  $("#scanAddCfg").onclick = () => { const v = parseInt($('#plcForm [data-s="port"]').value, 10);
    if (!v) return toast("연결 설정의 포트가 비어 있습니다", "err");
    SCAN.ranges = mergeRanges(SCAN.ranges.concat([[v, v]])); drawChips(); };
  $("#scanReset").onclick = () => { SCAN.ranges = parseRanges(SCAN.def); drawChips(); };
  $("#scanClear").onclick = () => { SCAN.ranges = []; drawChips(); };
}
// ------------------------------------------------------------------ PLC 여러 대
function plcNames() { return [(S.settings.plc && S.settings.plc.name) || "ST_PLC"].concat((S.settings.plcs || []).map(p => p.name)); }
function plcSel(attr, val, blankLabel) {   // 빈칸 = 기본 PLC
  const names = plcNames(), v = (val || "").toUpperCase();
  return `<select ${attr}>` + names.map((n, i) => `<option value="${i === 0 ? "" : esc(n)}" ${(i === 0 ? !v || v === n : v === n) ? "selected" : ""}>${esc(n)}${i === 0 ? (blankLabel || " (기본)") : ""}</option>`).join("") +
    (v && !names.includes(v) ? `<option value="${esc(v)}" selected>${esc(v)} (없음)</option>` : "") + "</select>";
}
function drawPlcs() {
  const p = S.settings.plc || {}, L = S.editPlcs || [];
  const opt = (arr, v) => arr.map(o => `<option ${v === o ? "selected" : ""}>${o}</option>`).join("");
  $("#plcsTbl").innerHTML = "<tr><th>이름</th><th>IP</th><th>포트</th><th>종류</th><th>코드</th><th>연결</th><th>쓰기</th><th>상태</th><th>메모</th><th></th></tr>" +
    `<tr class="cur-plc"><td><b>${esc(p.name || "ST_PLC")}</b> <span class="dim">기본</span></td><td>${esc(p.ip)}</td><td>${p.port}</td><td>${esc(p.plctype)}</td><td>${esc(p.commtype)}</td>
      <td>${p.enabled ? "자동" : "-"}</td><td>허용</td><td id="plcsSt-0">-</td><td class="dim">아래 '기본 PLC 연결'에서 수정</td><td></td></tr>` +
    L.map((x, i) => `<tr data-pi="${i}">
      <td><input data-p="name" value="${esc(x.name)}" style="width:80px"></td>
      <td><input data-p="ip" value="${esc(x.ip)}" style="width:110px"></td>
      <td><input data-p="port" value="${x.port}" style="width:55px"></td>
      <td><select data-p="plctype">${opt(["Q", "L", "QnA", "iQ-R", "iQ-L"], x.plctype)}</select></td>
      <td><select data-p="commtype">${opt(["binary", "ascii"], x.commtype)}</select></td>
      <td><label class="chk" title="시작 시·저장 시 자동 연결"><input type="checkbox" data-p="enabled" ${x.enabled ? "checked" : ""}></label></td>
      <td><label class="chk" title="끄면 읽기만 (권장)"><input type="checkbox" data-p="allow_write" ${x.allow_write ? "checked" : ""}></label></td>
      <td id="plcsSt-${i + 1}">-</td>
      <td><input data-p="note" value="${esc(x.note || "")}" placeholder="예: MAIN 담당이 5011 열어 줌" style="width:150px"></td>
      <td style="white-space:nowrap"><button class="btn" data-pon="${esc(x.name)}">연결</button><button class="btn" data-poff="${esc(x.name)}" style="display:none">해제</button> <button class="btn" data-pdel="${i}" title="목록에서 빼기">✕</button></td></tr>`).join("");
  $$("#plcsTbl [data-p='allow_write']").forEach(el => el.onchange = () => {
    const x = L[+el.closest("tr").dataset.pi];
    if (el.checked && !confirm(`${x.name} (${x.ip}:${x.port}) 에 Studio 가 쓰게 됩니다.\n쓰는 주소가 그 PLC 래더·다른 프로그램과 겹치지 않는지 담당자와 확인했나요?`)) el.checked = false; });
  $$("[data-pdel]").forEach(b => b.onclick = () => { readPlcs(); const x = L[+b.dataset.pdel];
    if (!confirm(`${x.name} 을 목록에서 뺄까요? (이 이름을 쓰는 신호·진단은 '없음'으로 표시됨, [목록 저장]해야 반영)`)) return;
    L.splice(+b.dataset.pdel, 1); drawPlcs(); });
  $$("[data-pon]").forEach(b => b.onclick = () => act("plc_connect", b.dataset.pon));
  $$("[data-poff]").forEach(b => b.onclick = () => act("plc_disconnect", b.dataset.poff));
  if (S.status) renderPlcsState(S.status);
}
function readPlcs() {
  $$("#plcsTbl tr[data-pi]").forEach(tr => { const x = S.editPlcs[+tr.dataset.pi];
    $$("[data-p]", tr).forEach(i => x[i.dataset.p] = i.type === "checkbox" ? i.checked : i.dataset.p === "port" ? Number(i.value || 0) : i.dataset.p === "name" ? i.value.trim().toUpperCase() : i.value.trim()); });
}
function renderPlcsState(r) {
  const L = r.plcs || [];
  L.forEach((p, i) => {
    const el = i === 0 ? $("#plcsSt-0") : $(`#plcsSt-${(S.editPlcs || []).findIndex(x => x.name === p.name) + 1}`);
    if (!el) return;
    const lv = plcLevel(p);
    el.innerHTML = `<span class="lv lv-${{ ok: "OK", warn: "WARNING", bad: "FAULT", off: "OFF" }[lv]}" title="${esc(p.connected ? `${p.cpu || ""} · ${p.rtt_ms ?? "-"} ms` : p.error || "")}">${{ ok: "● 정상", warn: "응답 늦음", bad: "끊김", off: p.manual_off ? "해제됨" : "꺼짐" }[lv]}</span>`;
    const tr = el.closest("tr"), on = tr && tr.querySelector("[data-pon]"), off = tr && tr.querySelector("[data-poff]");
    if (on) on.style.display = p.connected ? "none" : ""; if (off) off.style.display = p.connected ? "" : "none";
  });
}
function renderSigLive() {
  const v = S.status.router.values || {};
  const rows = [];
  RIDS.forEach(rid => (cfg(rid).signals || []).forEach((s, i) => {
    const val = v[`${rid}:${i}`], err = v[`${rid}:${i}:err`];
    rows.push(`<tr><td>${rid}</td><td>${esc(s.name)}</td><td>${s.source === "plc" && s.plc ? esc(s.plc) + ":" : s.source + ":"}${esc(s.address)}</td><td>${s.action}</td>
      <td>${val === true ? "<b style='color:var(--ok)'>ON</b>" : val === false ? "OFF" : `<span class="dim">${err ? esc(err) : "-"}</span>`}</td></tr>`);
  }));
  $("#sigLive").innerHTML = "<tr><th>로봇</th><th>이름</th><th>입력</th><th>동작</th><th>값</th></tr>" + rows.join("");
}

// ------------------------------------------------------------------ K2 JOB 핸드셰이크
const K2_JOBS = { ST1: ["101"], ST2: ["200", "201", "202", "203"], ST3: ["301", "401"] };
const K2_NAMES = { "101": "하부차체", "200": "파워팩 사전조립", "201": "파워팩 탱크 투입", "203": "재작업 (조립+투입)", "202": "덮개", "301": "포탑", "401": "번호 표기" };
const K2_F = [["enabled", "K2 핸드셰이크 사용", "bool"], ["station", "스테이션", ["ST1", "ST2", "ST3"]],
  ["job_req", "JOB_REQ 비트 (PLC→)", "str"], ["job_reset", "JOB_RESET 비트 (PLC→)", "str"],
  ["cycle_id", "CYCLE_ID 워드 (PLC→)", "str"], ["cycle_id_words", "CYCLE_ID 워드 수", [1, 2]], ["job_code", "JOB_CODE 워드 (PLC→)", "str"],
  ["job_ready", "JOB_READY 비트 (→PLC)", "str"], ["job_busy", "JOB_BUSY 비트 (→PLC)", "str"],
  ["job_done", "JOB_DONE 비트 (→PLC)", "str"], ["job_error", "JOB_ERROR 비트 (→PLC)", "str"],
  ["job_reason_code", "JOB_REASON_CODE 워드 (→PLC)", "str"], ["echo_cycle_id", "ECHO_CYCLE_ID 워드 (→PLC)", "str"],
  ["echo_job_code", "ECHO_JOB_CODE 워드 (→PLC)", "str"], ["robot_clear", "ROBOT_CLEAR 비트 (선택, HOME 정지)", "str"],
  ["heartbeat", "HEARTBEAT 비트 (선택, 1초 반전)", "str"], ["home_tol_deg", "HOME 판정 허용오차(deg)", "num"],
  ["echo_clear_on_idle", "REQ OFF 뒤 Echo 0 으로 지움", "bool"],
  ["check_enabled", "CHECK(Camera 1) 채널 사용", "bool"], ["check_mode", "CHECK 판정", ["manual", "vision", "pass", "ng"]],
  ["vsn_req", "VSN_REQ (PLC→)", "str"], ["vsn_cycle_id", "VSN CYCLE_ID (PLC→)", "str"], ["vsn_recovery_seq", "RECOVERY_SEQ (PLC→, 선택)", "str"],
  ["vsn_check_id", "CHECK_ID (PLC→)", "str"], ["vsn_attempt", "ATTEMPT_NO (PLC→)", "str"], ["vsn_ack", "VSN_ACK (PLC→)", "str"],
  ["vsn_ready", "VSN_READY (→PLC)", "str"], ["vsn_done", "VSN_DONE (→PLC)", "str"], ["vsn_echo_cycle_id", "ECHO_CYCLE_ID (→PLC)", "str"],
  ["vsn_echo_check_id", "ECHO_CHECK_ID (→PLC)", "str"], ["vsn_echo_attempt", "ECHO_ATTEMPT_NO (→PLC)", "str"], ["vsn_result", "VSN_RESULT (→PLC)", "str"]];
// ST2 = 래더 담당 'ST2 로컬 임시 주소' (2026-12-04), 전부 D 워드 0/1. core/config.py K2_ST2_ADDR 과 같게 유지
// (백업: MAIN/ST1 표준 배치 D7080~/D7090~ 는 core/config.py K2_ST2_ADDR_ST1STD)
const K2_ST2_ADDR = { job_req: "D1040", cycle_id: "D1041", cycle_id_words: 1, job_code: "D1042", job_reset: "",
  job_ready: "D1044", job_busy: "D1045", job_done: "D1046", job_error: "D1078",
  job_reason_code: "D1050", echo_cycle_id: "D1047", echo_job_code: "D1048", robot_clear: "", heartbeat: "", echo_clear_on_idle: true,
  check_enabled: true, check_mode: "manual", vsn_req: "D1060", vsn_cycle_id: "D1061", vsn_recovery_seq: "D1062",
  vsn_check_id: "D1063", vsn_attempt: "D1064", vsn_ack: "D1065", vsn_ready: "D1069", vsn_done: "D1070",
  vsn_echo_cycle_id: "D1071", vsn_echo_check_id: "D1072", vsn_echo_attempt: "D1073", vsn_result: "D1074",
  jig_full_word: "D1049", jig_state_word: "D1051", jig_clear_bit: "M3105,D7000" };
function k2Default(rid) {
  const st = { R1: "ST1", R2: "ST2", R3: "ST3" }[rid], b = Number(st[2]) * 100, jobs = K2_JOBS[st];
  if (st === "ST2") return { enabled: false, station: st, ...K2_ST2_ADDR, jig_mode: "on", jig_rev: 5, home_tol_deg: 2.0,
    job_programs: Object.fromEntries(jobs.map(c => [c, ""])), job_timeouts_ms: Object.fromEntries(jobs.map(c => [c, 0])) };
  return { enabled: false, station: st, job_req: `M${b + 40}`, job_reset: `M${b + 41}`, cycle_id: `D${b}`, job_code: `D${b + 2}`,
    cycle_id_words: 1, job_ready: `M${b + 50}`, job_busy: `M${b + 51}`, job_done: `M${b + 52}`, job_error: `M${b + 53}`,
    robot_clear: `M${b + 54}`, heartbeat: `M${b + 55}`, job_reason_code: `D${b + 10}`, echo_cycle_id: `D${b + 11}`,
    echo_job_code: `D${b + 13}`, home_tol_deg: 2.0,
    job_programs: Object.fromEntries(jobs.map(c => [c, ""])), job_timeouts_ms: Object.fromEntries(jobs.map(c => [c, 0])) };
}
function k2Cfg() { return cfg().k2 || k2Default(S.rid); }
// 화면 배치·설명 (저장 키는 K2_F 와 같음)
const K2_IN_JOB = [["job_req", "JOB 요청", "신호 0/1", "PLC 가 1로 올리면 작업 요청. 0→1 순간 1회만 실행"],
  ["cycle_id", "사이클 번호", "값", "이번 작업 번호. 받은 값을 Echo 로 그대로 돌려줌"],
  ["cycle_id_words", "사이클 번호 크기", [[1, "1워드"], [2, "2워드"]], "1워드 = 0~65535, 2워드 = 이어진 두 칸 (MAIN 과 맞춤)"],
  ["job_code", "JOB 번호", "값", "200 파워팩 사전조립 / 201 탱크 투입 / 202 덮개 → 아래 ⑤ 표의 프로그램 실행"],
  ["job_reset", "오류 리셋", "신호 0/1", "오류 해제 신호. 비우면 PLC 가 REQ 를 0 으로 내리면 해제"],
  ["pack_color_word", "제품 색", "값", "JOB 200·201·202 때 읽음: 1 흰색 / 2 검정 / 3 파랑 → 순서 JOB200_PACK_색 / JOB201_TANK_INSERT_색 / JOB202_COVER_색. 비우거나 0 이면 아래 '기본 색'"],
  ["jig_mode", "색별 지그 3개", [["off", "끔 (예전: 200 은 Studio 색으로 조립, 201 은 그 팩 투입)"], ["on", "켬 (지그 3개 상태 기억, 지그 full 을 PLC 에 줌)"]],
    "켬: 200 = 빈 지그 하나(흰→검→파 순)에 조립. 201·203 = 탱크 색(PLC 색 값 → 도착 검사 카메라 → 아래 기본 색) 지그에 팩 있으면 바로 투입, 없으면 그 색 먼저 조립하고 투입. 지그 상태는 아래 실시간 칸에서 고침"],
  ["jig_clear_bit", "지그 처음부터 (라인 초기화)", "신호 0/1", "0→1 이면 지그 세 개 전부 '빔', 기억한 탱크 색도 지움. 여러 개는 쉼표. ST2 = M3105,D7000 (초기화, MAIN 통합 시작·단독 시작). 비우면 안 씀"],
  ["pack_color", "제품 색 (Studio에서 고름)", [[1, "흰색"], [2, "검정"], [3, "파랑"]], "PLC 색 값이 없을 때 JOB 200 이 이 색으로 쌓음. 201·202·203 은 마지막 200 이 쌓은 색을 따라감 (중간에 바꿔도 포켓의 팩과 안 섞임)"],
  ["slide_end_mode", "슬라이드 끝 센서 없을 때", [["stop", "멈춤 (정해진 시간 기다리고 없으면 멈춤)"], ["retry", "1회 다시 조립+투입, 그래도 없으면 멈춤·MAIN 알림·로그"], ["supply", "공급 확인: 한 번 다시 집고, 그래도 없으면 투입 없이 완료 → 비전이 NG 판정"], ["ignore", "센서 무시하고 계속"]],
    "SLIDE_END(DI3). 다시 하기는 JOB 201·203 에서 재작업 순서(JOB203_REWORK_색)를 한 번 더 돌림. 기록: logs\\slide_end.log"],
  ["color_ng", "색 조합 다르면 NG", [[1, "켬 (엔진·변속기·냉각팩·탱크 색이 다르면 NG)"], [0, "끔"]],
    "조립 후 검사(CHECK 1, 카메라 판정)에서만 봄. 세 부품 색은 넣기 직전 작업 카메라, 탱크 색은 검사 카메라. 못 읽은 색은 비교에서 뺌. 색 NG 제품의 JOB 203 은 팩이 이미 들어 있어 로봇을 움직이지 않음"],
  ["color_rework", "색 섞인 팩 빼고 다시 조립", [[0, "끔 (JOB 203 이 와도 로봇 안 움직임 → 재검사 NG → 보류)"], [1, "켬 (TANK_PULL 에서 빼서 NG_DROP 에 버리고 다시 조립·투입)"]],
    "색 조합 NG 제품의 JOB 203 에서만. TANK_PULL·NG_DROP 교시와 작업 카메라가 있어야 함. 들린 것을 카메라로 확인 못 하면 도로 내려놓고 새 팩은 안 넣음. 투입할 시간이 모자라면 새 팩은 지그에 두고 끝냄"],
  ["asm_ng_block", "조립불량 제품 로봇 막기", [[1, "켬 (도착 검사 4 → 그 사이클 JOB 201·202·203 안 함)"], [0, "끔"]],
    "도착 검사(CHECK 3)에서 조립불량 NG(4)를 보낸 제품(같은 CYCLE_ID)에 JOB 이 오면 로봇을 움직이지 않고 오류로 답함. JOB 200 사전조립은 그대로"],
  ["slide_ignore_wait_s", "센서 무시 때 기다릴 초", "값", "센서 무시일 때 슬라이드에 놓은 뒤 이만큼 기다리고 집으러 감 (기본 1.5)"]];
// ② JOB 신호 표에 섞여 있던 운전 방식 선택 칸 (주소가 아님) → 화면에서 따로 묶음. 저장 키는 그대로
const K2_JOB_OPT_KEYS = ["jig_mode", "pack_color", "slide_end_mode", "color_ng", "color_rework", "asm_ng_block", "slide_ignore_wait_s"];
const K2_OUT_JOB = [["job_ready", "준비됨", "신호 0/1", "1 = 요청 받을 수 있음"],
  ["job_busy", "실행 중", "신호 0/1", "1 = 로봇 동작 중"],
  ["job_done", "완료", "신호 0/1", "1 = JOB 끝남. PLC 가 REQ 를 내리면 0"],
  ["job_error", "오류", "신호 0/1", "1 = JOB 실패 (래더에 없으면 비움)"],
  ["job_reason_code", "오류 코드", "값", "실패 원인 번호 (4001 시간초과 등)"],
  ["echo_cycle_id", "사이클 번호 Echo", "값", "받은 사이클 번호를 그대로 돌려줌 (요청 받자마자)"],
  ["echo_job_code", "JOB 번호 Echo", "값", "받은 JOB 번호를 그대로 돌려줌"],
  ["jig_full_word", "지그 full", "신호 0/1", "색별 지그 켬일 때: 1 = 빈 지그 없음 (PLC 가 JOB 200 을 안 보냄). ST2 D1049"],
  ["jig_state_word", "지그 상태", "값", "bit0~2 팩 있음(흰·검정·파랑), bit4~6 확인 필요, bit8~10 조립·꺼내는 중. ST2 D1051 (D1050 은 래더 오류 코드)"]];
const K2_OPT = [["robot_clear", "로봇 비켜남", "신호 0/1", "1 = 프로그램 없이 HOME 자세로 정지 (팔레트 이동 허가용)"],
  ["heartbeat", "생존 신호", "신호 0/1", "1초마다 0/1 반전 (앱이 살아 있음)"]];
const K2_IN_CHK = [["vsn_req", "검사 요청", "신호 0/1", "PLC 가 1로 올리면 Camera 1 판정 요청"],
  ["vsn_cycle_id", "사이클 번호", "값", "검사할 작업 번호"],
  ["vsn_recovery_seq", "재작업 순번", "값", "선택. 재작업 몇 번째인지"],
  ["vsn_check_id", "검사 번호", "값", "어느 검사인지 (CHECK 1 등)"],
  ["vsn_attempt", "시도 횟수", "값", "같은 검사의 몇 번째 시도인지"],
  ["vsn_ack", "결과 받음", "신호 0/1", "PLC 가 결과를 읽었다는 표시 → 앱이 DONE 내림"]];
const K2_OUT_CHK = [["vsn_ready", "검사 준비됨", "신호 0/1", "1 = 검사 요청 받을 수 있음"],
  ["vsn_done", "결과 게시", "신호 0/1", "1 = 아래 결과를 썼음"],
  ["vsn_echo_cycle_id", "사이클 번호 Echo", "값", "받은 값 그대로"],
  ["vsn_echo_check_id", "검사 번호 Echo", "값", "받은 값 그대로"],
  ["vsn_echo_attempt", "시도 횟수 Echo", "값", "받은 값 그대로"],
  ["vsn_result", "검사 결과", "값", "1 PASS / 2 NG / 3 ERROR"]];
// 접기 상태 기억: <details data-keep="이름"> 은 열고 닫은 상태를 이 PC 브라우저에 저장해 다시 그려도·다시 켜도 그대로
function keepDetails(root) {
  $$("details[data-keep]", root).forEach(d => {
    const key = "studio.open." + d.dataset.keep, v = localStorage.getItem(key);
    if (v !== null) d.open = v === "1";
    if (!d._keep) { d._keep = 1; d.addEventListener("toggle", () => localStorage.setItem(key, d.open ? "1" : "0")); }
  });
}
function k2Field([key, name, kind, hint], k) {
  const v = k[key] ?? "";
  const ctl = Array.isArray(kind)
    ? `<select data-s="${key}" data-t="${typeof kind[0][0] === "number" ? "int" : "str"}">${kind.map(([o, l]) => `<option value="${o}" ${String(v) === String(o) ? "selected" : ""}>${l}</option>`).join("")}</select>`
    : `<input data-s="${key}" data-t="str" value="${esc(v)}" placeholder="미사용" class="${String(v).trim() ? "" : "unused"}">`;
  return `<div class="k2f" title="${esc(hint)}"><div class="nm">${name}<code>${key.toUpperCase()}</code></div>${ctl}
    <div class="hint">${esc(hint)}${Array.isArray(kind) ? "" : ` <span class="kind">· ${kind}</span>`}</div></div>`;
}
function k2Cols(inF, outF, k) {
  return `<div class="k2cols"><div class="k2col in"><h4>PLC → 로봇 <small>PLC 가 쓰고 이 앱이 읽음</small></h4>${inF.map(f => k2Field(f, k)).join("")}</div>
    <div class="k2col out"><h4>로봇 → PLC <small>이 앱이 씀</small></h4>${outF.map(f => k2Field(f, k)).join("")}</div></div>`;
}
function k2FormHtml(k) {
  const sel = (key, opts) => `<select data-s="${key}" data-t="str">${opts.map(([o, l]) => `<option value="${esc(o)}" ${String(k[key] ?? "") === String(o) ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  const chk = (key, lab, tip) => `<label class="chk" title="${esc(tip)}"><input type="checkbox" data-s="${key}" data-t="bool" ${k[key] ? "checked" : ""}> ${lab}</label>`;
  const plcs = plcNames(), plcOpts = plcs.map(n => [n, n]);
  if (k.plc && !plcs.map(x => x.toUpperCase()).includes(String(k.plc).toUpperCase())) plcOpts.push([k.plc, k.plc]);
  // 주소 묶음 제목에 '몇 칸 쓰는 중'을 보여 줌 (접어 둬도 설정이 들어 있는지 알 수 있게)
  const used = fs => { const a = fs.filter(([, , kind]) => !Array.isArray(kind)); return `${a.filter(([key]) => String(k[key] ?? "").trim()).length}/${a.length}칸 사용`; };
  const isOpt = ([key]) => K2_JOB_OPT_KEYS.includes(key);
  const inAddr = K2_IN_JOB.filter(f => !isOpt(f)), opts = K2_IN_JOB.filter(isOpt);
  return `<details class="k2grp" data-keep="k2.basic" open><summary>기본 <small>이 로봇이 PLC 와 K2 핸드셰이크로 JOB 을 주고받을지</small></summary>
      <div class="k2row">${chk("enabled", "<b>K2 핸드셰이크 사용</b>", "켜면 PLC 요청을 감시해서 JOB 실행")}
        <label title="공정 스테이션 (JOB 번호 목록이 바뀜)">스테이션 ${sel("station", [["ST1", "ST1"], ["ST2", "ST2"], ["ST3", "ST3"]])}</label>
        <label title="핸드셰이크를 주고받을 PLC (PLC 목록에서 추가)">핸드셰이크 PLC ${sel("plc", plcOpts)}</label></div></details>
    <details class="k2grp" data-keep="k2.opts" open><summary>운전 방식 <small>색별 지그 3개 · 제품 색 · 슬라이드 끝 센서 · 조립불량 막기</small></summary>
      <div class="k2opts">${opts.map(f => k2Field(f, k)).join("")}</div></details>
    <details class="k2grp k2addr" data-keep="k2.job"><summary>JOB 신호 주소 <small>${used([...inAddr, ...K2_OUT_JOB])} · 요청 → Echo·준비 0 → 실행 중 → 완료 → PLC 가 요청 0 → 완료 0 → 준비 1 · 지그 full·지그 상태 주소도 여기</small></summary>
      ${k2Cols(inAddr, K2_OUT_JOB, k)}</details>
    <details class="k2grp k2addr" data-keep="k2.opt"><summary>선택 신호 · Echo 규칙 <small>${used(K2_OPT)} · 래더에 없으면 비워 둠 · 로봇 비켜남 · 생존 신호 · HOME 허용오차</small></summary>
      ${k2Cols([], K2_OPT, k).replace('<div class="k2col in"><h4>PLC → 로봇 <small>PLC 가 쓰고 이 앱이 읽음</small></h4></div>', "")}
      <div class="k2row"><label title="로봇 비켜남 판정에 쓰는 HOME 관절 허용오차">HOME 판정 허용오차(°) <input data-s="home_tol_deg" data-t="num" value="${esc(k.home_tol_deg ?? 2)}" style="width:70px"></label>
        ${chk("echo_clear_on_idle", "PLC 가 요청을 0 으로 내리면 Echo 도 0 으로 지움", "ST2 래더 규칙: REQ OFF 뒤 Echo 0")}</div></details>
    <details class="k2grp" data-keep="k2.check" open><summary>CHECK (Camera 1 중간 검사) <small>검사 요청 → 판정 → 결과·DONE 게시 → PLC 결과 받음(ACK) → DONE 0 → ACK 0 → 준비 1</small></summary>
      <div class="k2row">${chk("check_enabled", "<b>CHECK 채널 사용</b>", "켜면 Camera 1 검사 요청도 감시")}
        <label title="판정을 누가 하나">판정 방식 ${sel("check_mode", [["manual", "manual - 화면에서 PASS/NG 선택"], ["vision", "vision - 카메라 판정 (불가면 화면에서 선택)"], ["pass", "pass - 시험용 자동 PASS"], ["ng", "ng - 시험용 자동 NG"]])}</label>
        <span class="dim small">판정 방식은 고르면 바로 저장·적용</span></div>
      <details class="k2grp k2addr k2sub" data-keep="k2.checkaddr"><summary>CHECK 신호 주소 <small>${used([...K2_IN_CHK, ...K2_OUT_CHK])}</small></summary>
        ${k2Cols(K2_IN_CHK, K2_OUT_CHK, k)}</details></details>`;
}
function fillK2(k) {
  k = k || k2Cfg();
  $("#k2Rid").textContent = S.rid;
  $("#k2Form").innerHTML = k2FormHtml(k);
  keepDetails($("#k2Form"));
  $$('#k2Form input[data-t="str"]').forEach(i => i.oninput = () => i.classList.toggle("unused", !i.value.trim()));
  // 판정 방식은 고르면 바로 저장·적용 (예전엔 맨 아래 [저장]을 눌러야 해서, 고른 게 안 먹는 것처럼 보였음). 다른 칸의 저장 안 한 변경은 건드리지 않음
  const cm = $('#k2Form select[data-s="check_mode"]');
  if (cm) cm.onchange = async () => {
    const c = JSON.parse(JSON.stringify(cfg())); c.k2 = { ...c.k2, check_mode: cm.value };
    const r = await saveRobot(S.rid, c, true);
    if (r.ok) toast(`${S.rid} CHECK 판정 방식: ${cm.value} (바로 적용)`, "ok");
    else cm.value = (cfg().k2 || {}).check_mode || "manual";
  };
  const codes = K2_JOBS[k.station] || Object.keys(k.job_programs || {});
  const progOpts = sel => `<option value=""></option>` + (S.files || []).filter(f => f.kind === "program").map(f => `<option ${f.file === sel ? "selected" : ""}>${esc(f.file)}</option>`).join("") +
    (sel && !(S.files || []).some(f => f.file === sel) ? `<option selected>${esc(sel)}</option>` : "");
  $("#k2Jobs").innerHTML = "<tr><th>JOB</th><th>프로그램</th><th>제한시간(ms)</th></tr>" + codes.map(c => `<tr data-jc="${c}">
    <td>${c} ${K2_NAMES[c] || ""}</td><td><select data-jp>${progOpts((k.job_programs || {})[c] || "")}</select></td>
    <td><input data-jt type="number" min="0" value="${(k.job_timeouts_ms || {})[c] || 0}" style="width:90px"></td></tr>`).join("");
}
function readK2() {
  const k = JSON.parse(JSON.stringify(k2Cfg())); formRead("#k2Form", k);
  k.job_programs = {}; k.job_timeouts_ms = {};
  $$("#k2Jobs [data-jc]").forEach(tr => { const c = tr.dataset.jc;
    k.job_programs[c] = $("[data-jp]", tr).value; k.job_timeouts_ms[c] = parseInt($("[data-jt]", tr).value, 10) || 0; });
  return k;
}
function buildK2() {
  $("#k2Check").onclick = async () => { const r = await call("k2_check", S.rid, readK2()); toast(r.msg, r.ok ? "ok" : "err"); };
  $("#k2Save").onclick = async () => {
    const k = readK2(), chk = await call("k2_check", S.rid, k);
    if (k.enabled && !chk.ok) return toast("저장 안 함: " + chk.msg, "err");
    if (!await overlapOk({ rid: S.rid, k2: k }, "K2 저장")) return;
    const c = JSON.parse(JSON.stringify(cfg())); c.k2 = k; await saveRobot(S.rid, c); fillK2(); refreshOverlaps();
  };
  $("#k2Export").onclick = () => exportStandalone(S.rid);
  $("#k2Default").onclick = () => { const d = k2Default(S.rid); d.enabled = k2Cfg().enabled; d.job_programs = { ...d.job_programs, ...(k2Cfg().job_programs || {}) }; fillK2(d); toast(d.station === "ST2" ? "ST2 래더 담당 주소(JOB D1040~, CHECK D1060~)를 채웠습니다. 저장을 눌러야 적용됩니다" : "임시 기본값을 채웠습니다. 저장을 눌러야 적용됩니다"); };
}
async function exportStandalone(rid) {
  if (!confirm(`${rid} 의 JOB 프로그램(저장된 움직임 순서·교시점·HOME 경유점·진공·K2 주소)을 단독 실행 폴더로 내보냅니다.\n저장 안 한 변경은 들어가지 않습니다. 계속할까요?`)) return;
  const r = await call("export_standalone", rid);
  toast(r.msg, r.ok ? "ok" : "err");
  if (r.ok) alert(`${r.path}\n\n이 폴더를 PLC 쪽 PC 로 복사 → pip install -r requirements.txt → 실행.bat\n(Studio 와 같은 PLC 포트로 동시에 켜지 마세요. 자세한 건 폴더의 README.md)`);
}
function renderK2Live() {
  const k2 = S.status.k2; if (!k2) return;
  $("#k2Mode").innerHTML = (k2.running ? "<b style='color:var(--ok)'>감시 중</b>" : "<span class='dim'>꺼짐</span>") +
    (S.status.vplc ? " · <b style='color:var(--warn)'>가상 PLC (시험)</b>" : "") +
    ` · <label class="chk" title="켜면 PLC의 JOB 요청에 로봇을 움직이지 않고 바로 DONE을 보냅니다(BUSY 0.5초 뒤). 로봇 연결이 없어도 됩니다. Studio를 다시 켜면 꺼집니다"><input type="checkbox" id="k2Skip" ${(k2.channels[S.rid] || {}).skip ? "checked" : ""}> ${esc(S.rid)} JOB 했다치고 넘어가기</label>` +
    ((k2.channels[S.rid] || {}).skip ? " <b style='color:var(--err)'>⚠ 로봇 실행 없이 DONE 보내는 중</b>" : "");
  const sk = $("#k2Skip"); if (sk) sk.onchange = async () => { const r = await call("k2_skip", S.rid, sk.checked); toast(r.msg, r.ok ? "ok" : "err"); };
  const col = { IDLE: "var(--ok)", BUSY: "var(--acc)", DONE: "var(--ok)", ERROR: "var(--err)", CONFIG_ERROR: "var(--err)" };
  $("#k2Tbl").innerHTML = "<tr><th>로봇</th><th>ST</th><th>상태</th><th>REQ</th><th>RESET</th><th>JOB</th><th>CYCLE_ID</th><th>경과(s)</th><th>REASON</th><th>내용</th></tr>" +
    RIDS.map(rid => { const c = k2.channels[rid]; if (!c) return "";
      return `<tr><td>${rid}</td><td>${esc(c.station)}</td><td><b style="color:${col[c.state] || "var(--dim)"}">${c.enabled ? c.state : "사용 안 함"}</b></td>
        <td>${c.req}</td><td>${c.reset}</td><td>${c.job_code || "-"} ${esc(c.job_name)}</td><td>${c.cycle_id || "-"}</td><td>${c.elapsed_s || ""}</td>
        <td>${c.reason ? c.reason + " " + esc(c.reason_name) : "-"}</td><td class="small">${esc(c.detail)}</td></tr>`; }).join("");
  const cc = k2.channels[S.rid] || {}, ck = cc.check, kc = k2Cfg();
  $("#k2ChkBox").innerHTML = (kc.check_enabled && ck) ? `<h3>CHECK (Camera 1 중간 검사) <small>${esc(S.rid)} · 판정 ${esc(kc.check_mode || "manual")}</small></h3>
    <div class="row wrap"><b style="color:${ck.state === "JUDGING" ? "var(--warn)" : ck.state === "IDLE" ? "var(--ok)" : "var(--acc)"}">${esc(ck.state)}</b>
    <span class="mono">REQ ${ck.req} · ACK ${ck.ack} · CYCLE_ID ${ck.cycle_id || "-"} · CHECK_ID ${ck.check_id || "-"} · ATTEMPT ${ck.attempt || "-"} · 결과 ${ck.result ? ck.result + " " + esc(ck.result_name) : "-"}${ck.elapsed_s ? " · " + ck.elapsed_s + "s" : ""}</span>
    ${ck.state === "JUDGING" && ["manual", "vision"].includes(kc.check_mode || "manual") ? `${kc.check_mode === "vision" ? `<span class="small">${esc(ck.detail)}</span>` : ""}` + `<button class="btn run" data-chk="1">PASS</button><button class="btn" data-chk="2">NG</button><button class="btn" data-chk="4" title="ST1에서 조립불량으로 넘어온 제품 - PLC30 D1074=4, 공정 밖으로 배출">조립불량 NG</button><button class="btn" data-chk="3">ERROR (판정 불가)</button>` : ""}</div>` : "";
  if (cc.jig_mode && cc.jig) {
    const JN = { empty: "빔", full: "팩 있음", check: "확인 필요", build: "조립 중", use: "꺼내는 중" }, JC = { empty: "var(--dim)", full: "var(--ok)", check: "var(--err)", build: "var(--acc)", use: "var(--acc)" };
    const one = (en, ko) => { const st = cc.jig[en]; const busy = st === "build" || st === "use";
      return `<label style="margin-right:14px">${ko} <b style="color:${JC[st] || "var(--dim)"}">${JN[st] || esc(st)}</b>
        ${busy ? "" : `<button class="btn" data-jig="${en}" data-st="full" title="지그를 눈으로 보고 누르세요">팩 있음</button><button class="btn" data-jig="${en}" data-st="empty" title="지그를 눈으로 보고 누르세요">빔</button>`}</label>`; };
    const t = cc.tank;
    $("#k2ChkBox").insertAdjacentHTML("beforeend", `<h3>색별 지그 <small>${esc(S.rid)} · 지그 full ${cc.jig_full ? "<b style='color:var(--warn)'>1 (200 안 옴)</b>" : "0"}</small></h3>
      <div class="row wrap">${one("WHITE", "흰색")}${one("BLACK", "검정")}${one("BLUE", "파랑")}
      <span class="small">마지막 도착 검사 탱크 색: ${t ? `${esc(t.name)} (CYCLE ${t.cycle})` : "-"}</span></div>`);
    $$("#k2ChkBox [data-jig]").forEach(b => b.onclick = async () => {
      const ko = { WHITE: "흰색", BLACK: "검정", BLUE: "파랑" }[b.dataset.jig];
      if (!confirm(`지그 ${ko} 를 '${b.dataset.st === "full" ? "팩 있음" : "빔"}' 으로 바꿉니다. 실제 지그를 눈으로 확인했나요?\n(빈 지그로 잘못 두면 팩 위에 또 쌓습니다)`)) return;
      const r = await call("k2_jig", S.rid, b.dataset.jig, b.dataset.st); toast(r.msg, r.ok ? "ok" : "err"); });
  }
  $$("#k2ChkBox [data-chk]").forEach(b => b.onclick = async () => { const r = await call("k2_check_result", S.rid, Number(b.dataset.chk)); toast(r.msg, r.ok ? "ok" : "err"); });
  const h = cc.history || [];
  $("#k2Hist").innerHTML = "<tr><th>시각</th><th>이벤트</th><th>내용</th></tr>" + h.slice().reverse().map(e => `<tr><td>${e.t}</td><td>${e.ev}</td><td>${esc(e.msg)}</td></tr>`).join("");
  const k = k2Cfg();
  $("#k2VplcNote").innerHTML = S.status.vplc
    ? `가상 PLC 시험: 위 '디바이스 테스트'에서 ${esc(k.cycle_id)}=1234, ${esc(k.job_code)}=${(K2_JOBS[k.station] || ["201"])[0]} 을 쓰고 ${esc(k.job_req)}=1 → ${esc(k.job_done)} 확인 후 ${esc(k.job_req)}=0.`
    : "실기 시험 전에는 <code>python main.py --sim --vplc</code> 로 가상 로봇·가상 PLC에서 먼저 흐름을 확인하세요.";
}

// ------------------------------------------------------------------ 가상 실행 (Dry Run)
// 로봇은 움직이지 않음. 서버가 계산한 frames[{t,i,q,p,seg,bad}]를 시간축으로 재생.
const DRY = { data: null, t: 0, playing: false, last: 0, raf: 0, bound: false };
async function openDry() {
  const pr = S.progs[S.rid];
  if (!pr.cmds.length) return toast("명령이 없습니다", "err");
  if (!DRY.bound) bindDry();
  toast("가상 실행 계산 중…");
  const r = await call("dry_run", S.rid, pr.cmds);
  if (!r.ok) return toast(r.msg, "err");
  DRY.data = r; DRY.t = 0; DRY.playing = false;
  pr.report = r.report; renderProg();
  const rep = r.report;
  $("#dryInfo").textContent = `${S.rid} · ${pr.name || "untitled"} · 시작: ${r.start} · 예상 ${r.total.toFixed(1)}s · ` +
    (rep.ok ? "검증 통과" : `검증 오류 ${rep.errors}건 (빨간 구간)`);
  $("#dryNotes").innerHTML = r.notes.map(n => `<div class="w">${esc(n)}</div>`).join("") +
    `<div class="dim">※ 시간은 속도% 기반 추정치입니다. wait_di / wait_plc 는 즉시 충족으로 가정합니다.</div>`;
  $("#dryModal").classList.remove("hidden");
  requestAnimationFrame(() => { drySize(); dryDraw(); });
}
function bindDry() {
  DRY.bound = true;
  $("#progDry").onclick = openDry;
  $("#dryClose").onclick = () => { DRY.playing = false; $("#dryModal").classList.add("hidden"); renderRun(); };
  $("#dryPlay").onclick = () => {
    if (!DRY.data) return;
    if (DRY.t >= DRY.data.total) DRY.t = 0;
    DRY.playing = !DRY.playing; DRY.last = performance.now();
    if (DRY.playing) dryLoop();
    $("#dryPlay").textContent = DRY.playing ? "❚❚" : "▶";
  };
  $("#dryScrub").oninput = e => { if (!DRY.data) return; DRY.t = DRY.data.total * e.target.value / 1000; dryDraw(); };
  window.addEventListener("resize", () => { if (DRY.data) { drySize(); dryDraw(); } });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("#dryModal").classList.contains("hidden")) $("#dryClose").click(); });
}
function dryLoop() {
  if (!DRY.playing) return;
  const now = performance.now();
  DRY.t += (now - DRY.last) / 1000 * Number($("#drySpeed").value);
  DRY.last = now;
  if (DRY.t >= DRY.data.total) { DRY.t = DRY.data.total; DRY.playing = false; $("#dryPlay").textContent = "▶"; }
  dryDraw();
  if (DRY.playing) requestAnimationFrame(dryLoop);
}
function drySize() {
  ["#cvTop", "#cvSide"].forEach(id => {
    const c = $(id), r = c.getBoundingClientRect(), d = window.devicePixelRatio || 1;
    c.width = r.width * d; c.height = r.height * d;
  });
}
function dryFrameAt(t) {
  const F = DRY.data.frames;
  let lo = 0, hi = F.length - 1;
  while (lo < hi) { const m = (lo + hi + 1) >> 1; if (F[m].t <= t) lo = m; else hi = m - 1; }
  const a = F[lo], b = F[Math.min(lo + 1, F.length - 1)];
  if (b === a || b.t <= a.t) return { ...a, idx: lo };
  const s = (t - a.t) / (b.t - a.t);
  const mix = (x, y) => (x && y) ? x.map((v, k) => v + (y[k] - v) * s) : (x || y);
  return { ...b, t, q: mix(a.q, b.q), p: mix(a.p, b.p), idx: lo };
}
function dryDraw() {
  const d = DRY.data; if (!d) return;
  const f = dryFrameAt(DRY.t);
  drawView($("#cvTop"), 0, 1, f, true);
  drawView($("#cvSide"), 0, 2, f, false);
  $("#dryTime").textContent = `${DRY.t.toFixed(1)} / ${d.total.toFixed(1)} s`;
  $("#dryScrub").value = d.total ? Math.round(DRY.t / d.total * 1000) : 0;
  const it = f.i >= 0 ? d.report.items[f.i] : null;
  const cmd = $("#dryCmd");
  cmd.className = "mono dry-cmd" + (it && !it.ok ? " bad" : "");
  cmd.innerHTML = f.i >= 0 ? `${f.i + 1}/${d.text.length}  ${esc(d.text[f.i])}` + (it && !it.ok ? `<br>✕ ${esc(it.errors.join(" / "))}` : "") : "시작 자세";
  $("#dryPose").innerHTML = AX_T.map((a, k) =>
    `<tr><td class="k">${a}</td><td class="v">${f.p ? f2(f.p[k]) : "-"}</td><td style="width:20px"></td><td class="k">${AX_J[k]}</td><td class="v">${f.q ? f2(f.q[k]) : "-"}</td></tr>`).join("");
  const L = d.limits;
  $("#dryJoints").innerHTML = AX_J.map((j, k) => {
    const lo = L.lower[k], hi = L.upper[k], span = hi - lo || 1, v = f.q ? f.q[k] : null;
    const mw = L.margin / span * 100, pos = v === null ? -10 : (v - lo) / span * 100;
    const near = v !== null && (v < lo + L.margin || v > hi - L.margin);
    return `<div class="jbar"><span>${j}</span><div class="tr"><div class="m" style="left:0;width:${mw}%"></div><div class="m" style="right:0;width:${mw}%"></div>
      ${v === null ? "" : `<div class="k ${near ? "near" : ""}" style="left:calc(${pos}% - 1px)"></div>`}</div><span class="mono">${v === null ? "-" : v.toFixed(1)}</span></div>`;
  }).join("");
  $("#dryEvents").innerHTML = d.events.map(e => `<div class="${e.t <= DRY.t ? "" : "dim"}">${e.t.toFixed(1)}s  #${e.i + 1} ${esc(e.text)}</div>`).join("") || "<span class='dim'>없음</span>";
  // 메인 편집기 행 하이라이트
  $$("#cmdTbl tr[data-i]").forEach(tr => tr.classList.toggle("cur", +tr.dataset.i === f.i));
}
function drawView(cv, ax, ay, f, top) {
  const d = DRY.data, W = d.workspace, ctx = cv.getContext("2d"), dpr = window.devicePixelRatio || 1;
  const w = cv.width, h = cv.height;
  ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, w, h);
  // 표시 범위: 작업공간 + 경로
  // 경로 + 베이스 기준으로 확대 (작업공간 경계선은 화면 밖이면 잘림)
  let xs = [0], ys = top ? [0] : [0, W.z_min];
  d.frames.forEach(fr => { if (fr.p) { xs.push(fr.p[ax]); ys.push(fr.p[ay]); } });
  let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const pad = Math.max(60, 0.15 * Math.max(x1 - x0, y1 - y0));
  x0 -= pad; x1 += pad; y0 -= pad; y1 += pad;
  const sc = Math.min(w / (x1 - x0), h / (y1 - y0));
  const ox = (w - (x1 - x0) * sc) / 2, oy = (h - (y1 - y0) * sc) / 2;
  const X = v => ox + (v - x0) * sc, Y = v => h - oy - (v - y0) * sc;
  ctx.lineWidth = dpr;
  // 격자 100mm
  ctx.strokeStyle = "#161c22";
  for (let g = Math.ceil(x0 / 100) * 100; g < x1; g += 100) { ctx.beginPath(); ctx.moveTo(X(g), 0); ctx.lineTo(X(g), h); ctx.stroke(); }
  for (let g = Math.ceil(y0 / 100) * 100; g < y1; g += 100) { ctx.beginPath(); ctx.moveTo(0, Y(g)); ctx.lineTo(w, Y(g)); ctx.stroke(); }
  // 작업공간
  ctx.strokeStyle = "#3a4654"; ctx.setLineDash([6 * dpr, 4 * dpr]);
  ctx.strokeRect(X(W.x_min), Y(top ? W.y_max : W.z_max), (W.x_max - W.x_min) * sc, ((top ? W.y_max - W.y_min : W.z_max - W.z_min)) * sc);
  ctx.beginPath(); ctx.arc(X(0), Y(0), W.reach_max_mm * sc, 0, Math.PI * 2); ctx.stroke();
  ctx.setLineDash([]);
  if (top) { ctx.strokeStyle = "#5a2a2a"; ctx.beginPath(); ctx.arc(X(0), Y(0), W.reach_min_mm * sc, 0, Math.PI * 2); ctx.stroke(); }
  else { ctx.strokeStyle = "#7a3b2a"; ctx.lineWidth = 2 * dpr; ctx.beginPath(); ctx.moveTo(0, Y(W.z_min)); ctx.lineTo(w, Y(W.z_min)); ctx.stroke(); ctx.lineWidth = dpr; }
  // 베이스
  ctx.fillStyle = "#5c6b7a"; ctx.beginPath(); ctx.arc(X(0), Y(0), 6 * dpr, 0, Math.PI * 2); ctx.fill();
  // 경로 (지나온 구간은 진하게)
  const F = d.frames;
  for (let k = 1; k < F.length; k++) {
    const a = F[k - 1], b = F[k];
    if (!a.p || !b.p || b.seg === "hold") continue;
    const done = b.t <= DRY.t;
    ctx.strokeStyle = b.bad ? "#f0514a" : b.seg === "movel" ? (done ? "#33c27a" : "#1e4a34") : (done ? "#3fa7ff" : "#1d3a55");
    ctx.lineWidth = (done ? 2 : 1.5) * dpr;
    ctx.beginPath(); ctx.moveTo(X(a.p[ax]), Y(a.p[ay])); ctx.lineTo(X(b.p[ax]), Y(b.p[ay])); ctx.stroke();
  }
  // IO 이벤트 위치
  d.events.forEach(e => {
    const fr = dryFrameAt(e.t); if (!fr.p) return;
    ctx.fillStyle = "#f0a020"; ctx.fillRect(X(fr.p[ax]) - 2.5 * dpr, Y(fr.p[ay]) - 2.5 * dpr, 5 * dpr, 5 * dpr);
  });
  // 현재 TCP + 베이스 연결선
  if (f.p) {
    ctx.strokeStyle = "#556270"; ctx.lineWidth = dpr; ctx.beginPath(); ctx.moveTo(X(0), Y(0)); ctx.lineTo(X(f.p[ax]), Y(f.p[ay])); ctx.stroke();
    ctx.fillStyle = f.bad ? "#f0514a" : "#ffffff";
    ctx.beginPath(); ctx.arc(X(f.p[ax]), Y(f.p[ay]), 5 * dpr, 0, Math.PI * 2); ctx.fill();
  }
  // 범례
  ctx.font = `${11 * dpr}px sans-serif`; ctx.fillStyle = "#7d8a97";
  ctx.fillText("파랑 movej · 초록 movel · 빨강 검증오류 · 주황 IO · 점선 작업공간/도달반경" + (top ? "" : " · 갈색 Z최소"), 8 * dpr, h - 8 * dpr);
}

// ------------------------------------------------------------------ PLC 연결 상태 (상단 배지 + PLC 탭 카드)
function plcLevel(p) {
  if (!p.connected && p.manual_off) return "off";                       // [해제]로 끊음 (자동 재연결 멈춤)
  if (p.connected && p.ok_age !== null && p.ok_age < 3) return "ok";     // 3초 안에 실제 응답 있음
  if (p.connected) return "warn";                                       // 연결은 돼 있는데 응답이 늦음
  return p.enabled || p.error ? "bad" : "off";
}
function renderPlcState(r) {
  const p = r.plc, lv = plcLevel(p), where = `${p.ip || p.cfg_ip}:${p.port || p.cfg_port}`;
  $("#plcPill").className = "pill " + ({ ok: "on", warn: "warn", bad: "fault", off: "" }[lv]);
  $("#plcPill").textContent = ({ ok: `PLC ● ${r.vplc ? "가상" : where}`, warn: "PLC 응답 늦음", bad: "PLC 끊김", off: p.manual_off ? "PLC 해제됨" : "PLC OFF" }[lv]) + (r.router.enabled ? " · 감시" : "");
  $("#plcPill").title = p.connected ? `${where} ${p.cpu || ""} · 마지막 응답 ${p.ok_age}초 전` : (p.error || "PLC 미연결");
  const ex = (r.plcs || []).slice(1).filter(x => x.enabled);
  if (ex.length) {
    const bad = ex.filter(x => plcLevel(x) !== "ok");
    $("#plcPill").textContent += ` · 추가 ${ex.length - bad.length}/${ex.length}`;
    if (bad.length && lv === "ok") $("#plcPill").className = "pill warn";
    $("#plcPill").title += "\n" + ex.map(x => `${x.name} ${x.ip}:${x.port} ${x.connected ? "연결" : "끊김 " + (x.error || "")}`).join("\n");
  }
  if ($("#plcsTbl")) renderPlcsState(r);
  const head = { ok: "연결됨 · 통신 정상", warn: "연결됨 · 응답 없음 (확인 중)", bad: "연결 끊김 (자동 재연결 중)", off: p.manual_off ? "해제됨" : "연결 안 함" }[lv];
  const sub = p.connected
    ? `${esc(where)} · ${esc(p.cpu || p.plctype)} · ${esc(p.commtype || "")} · 마지막 응답 ${p.ok_age}초 전${p.rtt_ms != null ? ` (${p.rtt_ms} ms)` : ""}${p.up_s != null ? ` · 연결 ${fmtDur(p.up_s)}` : ""}`
    : p.manual_off ? `${esc(where)} · [해제]로 끊음 - 자동으로 다시 붙지 않음, [연결]을 누르면 다시 연결`
    : `${esc(where)}${p.error ? " · " + esc(p.error) : " · [연결]을 누르세요"}`;
  ["#plcState", "#plcStateTop"].forEach(id => { const el = $(id); if (!el) return;
    el.className = "plc-state " + (lv === "off" ? "" : lv);
    el.innerHTML = `<span class="lamp"></span><div><b>PLC ${head}</b><div class="sub">${sub}</div></div>`; });
  const key = `${p.connected}|${where}`;
  if (DISC.r && DISC.key !== key) renderDisc();
}
function fmtDur(s) { return s < 60 ? `${s}초` : s < 3600 ? `${Math.floor(s / 60)}분` : `${Math.floor(s / 3600)}시간 ${Math.floor(s % 3600 / 60)}분`; }

// ------------------------------------------------------------------ 네트워크에서 PLC 찾기
const DISC = { r: null, key: "" };
async function plcDiscover() {
  const btn = $("#discBtn"); btn.disabled = true; btn.textContent = "찾는 중…";
  $("#discSum").textContent = ""; $("#discTbl").innerHTML = "";
  const r = await call("plc_discover", $("#discRange").value.trim());
  btn.disabled = false; btn.textContent = "PLC 찾기";
  if (!r.ok) return toast(r.msg, "err");
  $("#discSum").innerHTML = `${esc(r.ranges)} · IP ${r.hosts}개 · 포트 ${r.ports.join(",")}<br>` +
    `<span class="b" style="color:var(--ok)">PLC ${r.plcs}</span><span class="b">응답한 장비 ${r.found.length}</span>` +
    (!r.found.length ? `<br><span style="color:var(--err)">응답한 장비가 없습니다 → 랜선, PC IP 대역(PLC와 같은 192.168.3.x 인지), 범위를 확인하세요</span>` : "");
  DISC.r = r; renderDisc();
}
function renderDisc() {
  const r = DISC.r; if (!r || !r.found.length) return;
  const p = (S.status && S.status.plc) || {}, cur = p.connected ? { ip: p.ip, port: +p.port } : null;
  DISC.key = `${p.connected}|${(p.ip || p.cfg_ip)}:${(p.port || p.cfg_port)}`;
  $("#discTbl").innerHTML = "<tr><th>IP</th><th>판단</th><th>열린 포트</th><th></th></tr>" + r.found.map((x, i) => {
    const isCur = cur && x.ip === cur.ip && (x.mc.some(m => m.port === cur.port) || x.connected_port === cur.port || x.open.includes(cur.port));
    let what, btns = "";
    if (x.mc.length) {
      what = x.mc.map(m => `<b style="color:var(--ok)">MC 응답</b> ${m.port} · ${esc(m.cpu || m.plctype)} · ${m.commtype}`).join("<br>");
      btns = x.mc.map((m, j) => `<button class="btn run" data-duse="${i}:${j}" title="기본 PLC 로 사용">사용 + 연결</button> <button class="btn" data-dadd="${i}:${j}" title="추가 PLC 로 목록에 넣음 (읽기 전용)">+ 목록에 추가</button>`).join(" ");
    } else if (x.connected_port) {
      what = `<b style="color:var(--ok)">지금 연결 중</b> (포트 ${x.connected_port})`;
    } else if (x.melsoft) {
      what = `미쓰비시 PLC 추정 · <span style="color:var(--warn)">MC 포트 없음</span>`;
      btns = `<button class="btn" data-dscan="${esc(x.ip)}" title="아래 '열린 포트 탐색'으로 더 많은 포트를 확인">포트 탐색</button>`;
    } else {
      what = `<span class="dim">${esc(x.label || "다른 장비")}</span>`;
    }
    if (x.label && (x.mc.length || x.melsoft)) what = `${esc(x.label)} · ` + what;
    if (isCur) { what = `<b style="color:var(--ok)">● 지금 연결 중</b> (포트 ${cur.port})` + (x.mc.length || x.melsoft && !x.connected_port ? " · " + what : ""); btns = ""; }
    return `<tr class="${isCur ? "cur-plc" : ""}"><td>${esc(x.ip)}${!isCur && x.ip === (p.cfg_ip || r.current.ip) ? " <span class='dim small'>(설정)</span>" : ""}</td><td>${what}</td>
      <td class="small">${x.open.join(", ") || "-"}</td><td style="white-space:nowrap">${btns}</td></tr>`;
  }).join("");
  $$("[data-duse]").forEach(b => b.onclick = async () => {
    const [i, j] = b.dataset.duse.split(":").map(Number), x = r.found[i], m = x.mc[j];
    if (!confirm(`PLC 설정을 ${x.ip}:${m.port} (${m.plctype}, ${m.commtype}) 로 바꾸고 연결할까요?`)) return;
    const res = await act("plc_use", x.ip, m.port, m.plctype, m.commtype, true);
    if (res.settings) { S.settings = res.settings; buildPlc(); }
  });
  $$("[data-dscan]").forEach(b => b.onclick = () => { $("#scanIp").value = b.dataset.dscan; plcScan(); });
  $$("[data-dadd]").forEach(b => b.onclick = async () => {
    const [i, j] = b.dataset.dadd.split(":").map(Number), x = r.found[i], m = x.mc[j];
    const name = prompt(`${x.ip}:${m.port} 의 이름 (영문, 예 MAIN, ST3_PLC)`, x.ip.endsWith(".10") ? "MAIN" : `PLC_${x.ip.split(".").pop()}`);
    if (!name) return;
    const res = await act("plc_add", name, x.ip, m.port, m.plctype, m.commtype);
    if (res.settings) { S.settings = res.settings; buildPlc(); }
  });
}

// ------------------------------------------------------------------ PLC 포트 탐색
async function plcScan() {
  const ip = $("#scanIp").value.trim();
  if (!ip) return toast("PLC IP를 입력하세요", "err");
  const btn = $("#scanBtn"); btn.disabled = true; btn.textContent = "탐색 중…";
  $("#scanSum").textContent = ""; $("#scanTbl").innerHTML = "";
  if (!SCAN.ranges.length) { btn.disabled = false; btn.textContent = "탐색"; return toast("탐색할 포트를 추가하세요", "err"); }
  const r = await call("plc_scan", ip, specOf(SCAN.ranges));
  btn.disabled = false; btn.textContent = "탐색";
  if (!r.ok) return toast(r.msg, "err");
  const mcPorts = r.open.filter(o => o.mc);
  $("#scanSum").innerHTML =
    `${esc(r.ip)} · ${r.scanned}개 탐색<br>` +
    `<span class="b" style="color:var(--ok)">MC응답 ${mcPorts.length}</span><span class="b">열림 ${r.open.length}</span>` +
    `<span class="b">거부 ${r.closed}</span><span class="b">응답없음 ${r.timeout}</span>` +
    (r.skipped ? `<span class="b">${r.skipped} 연결 중(건너뜀)</span>` : "") +
    (!r.reachable ? `<br><span style="color:var(--err)">응답한 포트가 하나도 없습니다 → IP/랜선/PC 네트워크 대역 확인</span>` : "");
  if (!r.open.length) { $("#scanTbl").innerHTML = "<tr><td class='dim'>열린 포트 없음</td></tr>"; return; }
  $("#scanTbl").innerHTML = "<tr><th>포트</th><th>MC 프로토콜</th><th></th></tr>" + r.open.map(o => `
    <tr><td>${o.port}</td>
    <td>${o.mc ? `<b style="color:var(--ok)">응답 OK</b> · ${o.mc.plctype} · ${o.mc.commtype}` : `<span class='dim'>MC 응답 없음${[5006, 5007].includes(o.port) ? " (GX Works2 접속용 포트)" : " (다른 용도 포트)"}</span>`}</td>
    <td>${o.mc ? `<button class="btn" data-useport="${o.port}" data-pt="${o.mc.plctype}" data-ct="${o.mc.commtype}">이 설정 사용</button>` : ""}</td></tr>`).join("");
  $$("[data-useport]").forEach(b => b.onclick = () => {
    const set = (k, v) => { const el = $(`#plcForm [data-s="${k}"]`); if (el) el.value = v; };
    set("ip", ip); set("port", b.dataset.useport); set("plctype", b.dataset.pt); set("commtype", b.dataset.ct);
    toast(`IP ${ip} · 포트 ${b.dataset.useport} · ${b.dataset.pt} · ${b.dataset.ct} 입력됨 → 저장/연결을 누르세요`, "ok");
  });
}

// 포트 범위 칩: [[from,to], ...]
const SCAN = { ranges: [], def: "" };
function parseRanges(txt) {
  const out = [];
  String(txt || "").split(/[,\s]+/).filter(Boolean).forEach(t => {
    const m = t.match(/^(\d+)(?:-(\d+))?$/); if (!m) return;
    let a = +m[1], b = m[2] ? +m[2] : a; if (a > b) [a, b] = [b, a];
    if (a >= 1 && b <= 65535) out.push([a, b]);
  });
  return mergeRanges(out);
}
function mergeRanges(rs) {
  const s = rs.map(r => [...r]).sort((x, y) => x[0] - y[0]), out = [];
  s.forEach(r => { const l = out[out.length - 1]; if (l && r[0] <= l[1] + 1) l[1] = Math.max(l[1], r[1]); else out.push(r); });
  return out;
}
const specOf = rs => rs.map(([a, b]) => a === b ? `${a}` : `${a}-${b}`).join(",");
function drawChips() {
  const total = SCAN.ranges.reduce((n, [a, b]) => n + b - a + 1, 0);
  $("#scanCount").textContent = `${SCAN.ranges.length}개 구간 · 포트 ${total}개${total > 3000 ? " (3000개 초과!)" : ""}`;
  $("#scanChips").innerHTML = SCAN.ranges.length ? SCAN.ranges.map(([a, b], i) =>
    `<span class="chip">${a === b ? a : `${a} – ${b}`}${a === b ? "" : `<span class="n">${b - a + 1}</span>`}<button data-rmr="${i}" title="삭제">×</button></span>`).join("")
    : "<span class='empty'>탐색할 포트 없음 — 아래에서 추가</span>";
  $$("[data-rmr]").forEach(x => x.onclick = () => { SCAN.ranges.splice(+x.dataset.rmr, 1); drawChips(); });
}

// ------------------------------------------------------------------ 프로젝트 프로필
const STEP_NAMES = { home: "HOME", movej: "관절 이동 (movej)", movel: "직선 이동 (movel)", speed: "속도", vacuum: "흡착",
  gripper: "그리퍼", wait: "대기(초)", wait_sig: "신호 기다리기", set_sig: "신호 쓰기", comment: "메모" };
const PJ = { d: null, seq: null, io: [] };
function pjHas() { return PJ.d && PJ.d.active; }
async function pjLoad(r) {
  r = r || await call("project_get");
  if (!r || r.ok === false && !r.list) { if (r && r.msg) toast(r.msg, "err"); return; }
  if (r.msg) toast(r.msg, r.ok ? "ok" : "err");
  const changed = PJ.d && PJ.d.active !== r.active;
  PJ.d = r;
  if (r.settings) S.settings = r.settings;
  if (changed) { buildConn(); renderRobotTab(); await refreshFiles();
    $("#envNote").innerHTML = $("#envNote").innerHTML.replace(/프로그램 폴더: .*$/, "프로그램 폴더: " + esc(r.program_dir)); }
  PJ.io = Object.entries(r.io_names || {}).map(([name, v]) => ({ name, ...v }));
  if (!PJ.seq || (r.sequences && PJ.seq.orig && !r.sequences[PJ.seq.orig])) PJ.seq = null;
  renderProj();
}
function buildProj() {
  $("#pjCreate").onclick = async () => {
    const name = $("#pjNewName").value.trim(); if (!name) return toast("이름을 입력하세요", "err");
    const r = await call("project_create", name, "", $("#pjNewMode").value, true);
    if (r.ok) $("#pjNewName").value = "";
    PJ.seq = null; await pjLoad(r);
  };
  $("#pjSnapSave").onclick = async () => { const r = await call("project_snapshot_save", $("#pjSnapMemo").value); if (r.ok) $("#pjSnapMemo").value = ""; pjLoad(r); };
  $("#pjExport").onclick = async () => pjLoad(await call("project_export", ""));
  $("#pjImport").onclick = async () => {
    let r = await call("project_import", "");
    if (!r.ok && /경로/.test(r.msg || "")) {            // 브라우저 모드: 경로 직접 입력
      const p = prompt("가져올 .json 파일 전체 경로"); if (!p) return;
      r = await call("project_import", p);
    }
    pjLoad(r);
  };
  $("#ioAdd").onclick = () => { pjReadIo(); PJ.io.push({ name: "", source: "plc", address: "", desc: "", action: "", target: "" }); renderIo(); };
  $("#ioSave").onclick = async () => {
    pjReadIo(); const o = {};
    for (const x of PJ.io) { if (!x.name) continue; o[x.name] = { source: x.source, address: x.address, desc: x.desc, action: x.action || "", target: x.action ? (x.target || "") : "" }; }
    if (!await overlapOk({ io_names: o }, "신호 이름 저장")) return;
    await pjLoad(await call("io_names_save", o)); refreshOverlaps();
  };
  const add = async teach => {
    const name = $("#ptNewName").value.trim(); if (!name) return toast("이름을 입력하세요", "err");
    let r = await call("point_save", S.rid, { name, desc: $("#ptNewDesc").value, group: $("#ptNewGroup").value });
    if (r.ok && teach) r = await call("point_teach", S.rid, name);
    if (r.ok) { $("#ptNewName").value = ""; $("#ptNewDesc").value = ""; }
    pjLoad(r);
  };
  $("#ptAdd").onclick = () => add(false);
  $("#ptAddTeach").onclick = () => add(true);
  $("#seqAddType").innerHTML = Object.entries(STEP_NAMES).map(([k, v]) => `<option value="${k}">${v}</option>`).join("");
  $("#seqSel").onchange = () => { const n = $("#seqSel").value; PJ.seq = n ? seqCopy(n) : null; renderSeq(); };
  $("#seqNew").onclick = () => { PJ.seq = { orig: "", name: "", rid: S.rid, desc: "", steps: [{ type: "home" }] }; renderSeq(); };
  $("#seqAdd").onclick = () => {
    if (!PJ.seq) PJ.seq = { orig: "", name: "", rid: S.rid, desc: "", steps: [] };
    seqReadHead(); const t = $("#seqAddType").value, s = { type: t };
    if (t === "movel" || t === "movej") s.dz = null; if (t === "vacuum") s.action = "on"; if (t === "gripper") s.action = "close";
    if (t === "wait_sig") { s.value = 1; s.timeout = 10; } if (t === "set_sig") s.value = 1; if (t === "speed") { s.vel = 30; s.acc = 30; }
    seqSnap(); PJ.seq.steps.push(s); renderSeq();
  };
  $("#seqUndo").onclick = () => seqUndo(false);
  $("#seqRedo").onclick = () => seqUndo(true);
  $("#seqSave").onclick = async () => {
    if (!PJ.seq) return; seqReadHead();
    const q = PJ.seq, r = await call("seq_save", q.name, { rid: q.rid, desc: q.desc, steps: q.steps }, q.orig);
    if (r.ok) { PJ.seq = null; await pjLoad(r); PJ.seq = seqCopy(q.name); renderSeq(); await refreshFiles(); }
    else toast(r.msg, "err");
  };
  $("#apSave").onclick = async () => {
    const v = Number($("#apMm").value); if (!(v > 0)) return toast("높이를 입력하세요", "err");
    if (!confirm(`진입·후퇴 높이를 ${v} mm 로 하고, 모든 순서의 '위로' 값(0 제외)을 이 값으로 일괄 적용할까요?`)) return;
    const keep = PJ.seq && PJ.seq.orig; PJ.seq = null;
    await pjLoad(await call("project_approach", v, true)); await refreshFiles();
    if (keep && PJ.d.sequences[keep]) { PJ.seq = seqCopy(keep); renderSeq(); }
  };
  $("#seqExport").onclick = () => exportStandalone((PJ.seq && PJ.seq.rid) || S.rid);
  $("#seqDel").onclick = async () => {
    if (!PJ.seq || !PJ.seq.orig) return;
    const typed = prompt(`순서 '${PJ.seq.orig}' 전체를 삭제합니다 (${PJ.seq.steps.length}단계, 생성 파일은 _old 폴더로 옮겨짐).\n정말 지우려면 순서 이름 ${PJ.seq.orig} 을(를) 그대로 입력하세요.`);
    if (typed === null) return;
    if (typed.trim() !== PJ.seq.orig) return toast("이름이 달라 삭제하지 않았습니다", "err");
    const r = await call("seq_delete", PJ.seq.orig); PJ.seq = null; await pjLoad(r); await refreshFiles();
  };
  $("#seqOpen").onclick = async () => {
    if (!PJ.seq || !PJ.seq.orig) return toast("먼저 저장하세요", "err");
    S.rid = PJ.seq.rid; renderRobotTab();
    const r = await call("import_program", `IndyProg_SEQ_${PJ.seq.orig}.py`, PJ.seq.rid);
    if (r.ok) { showTab("prog"); } loadInto(r);
  };
  $("#seqRun").onclick = async () => {
    if (!PJ.seq || !PJ.seq.orig) return toast("먼저 저장하세요", "err");
    if (!confirm(`${PJ.seq.rid} 에서 '${PJ.seq.orig}' 를 실행합니다 (사전검증 후). 주변을 확인하세요.`)) return;
    act("seq_run", PJ.seq.rid, PJ.seq.orig);
  };
  $("#seqRunTop").onclick = () => $("#seqRun").onclick();   // 순서 고르는 칸 옆 [실행] = 아래 [실행]과 같은 동작
}
// 순서 편집 되돌리기: 단계 추가·삭제·이동·복제·⇄·칸 수정 직전 상태를 순서 이름별로 쌓음 (저장해도 남음 → 지우고 저장한 것도 되살림)
function seqUndoBox(q) { PJ.seqUndo = PJ.seqUndo || {}; const k = (q && (q.orig || q.name)) || "_new"; return PJ.seqUndo[k] = PJ.seqUndo[k] || { undo: [], redo: [] }; }
function seqState(q) { return JSON.stringify({ steps: q.steps, rid: q.rid, desc: q.desc }); }
function seqSnap() { const q = PJ.seq; if (!q) return; const u = seqUndoBox(q); u.undo.push(seqState(q)); if (u.undo.length > 100) u.undo.shift(); u.redo = []; S.lastUndo = "seq"; }
function seqUndo(redo) {
  const q = PJ.seq; if (!q) return false;
  const u = seqUndoBox(q), from = redo ? u.redo : u.undo, to = redo ? u.undo : u.redo;
  if (!from.length) { toast(redo ? "다시 할 순서 편집이 없습니다" : "되돌릴 순서 편집이 없습니다", "err"); return true; }
  to.push(seqState(q)); const st0 = JSON.parse(from.pop());
  q.steps = st0.steps; q.rid = st0.rid; q.desc = st0.desc;
  renderSeq(); toast(`순서 편집 ${redo ? "다시 실행" : "되돌림"} - [저장]해야 반영됩니다`, "ok"); return true;
}
function seqProg(q) { const p = (q && st(q.rid).seq_prog) || {}; return p.seq === q.orig ? p : {}; }
function seqProgKey(q) { const p = seqProg(q); return q ? `${q.orig}|${p.done || 0}|${(p.running || []).join("-")}` : ""; }
function seqProgPoll() {   // 진행이 바뀌면 (실행 끝·중단) 순서 표 다시 그림
  const q = PJ.seq; if (!q || !q.orig || !pjHas()) return;
  const p = st(q.rid).seq_prog || {};
  if (p.lost && p.seq === q.orig) toast(`${q.orig}: [여기까지] 실행이 중간에 멈춰 진행 표시를 지웠습니다 - 처음부터 다시 하세요`, "err");
  if (seqProgKey(q) !== PJ.progKey) renderSeq();
}
function seqCopy(n) { const s = PJ.d.sequences[n]; return { orig: n, name: n, rid: s.rid, desc: s.desc || "", steps: JSON.parse(JSON.stringify(s.steps)) }; }
function seqReadHead() { if (!PJ.seq) return; PJ.seq.name = $("#seqName").value.trim(); PJ.seq.rid = $("#seqRid").value; PJ.seq.desc = $("#seqDesc").value; }
function renderProj() {
  const d = PJ.d; if (!d) return;
  $("#pjActive").textContent = "사용 중: " + d.active_name;
  $("#pjList").innerHTML = "<tr><th></th><th>이름</th><th>설명</th><th>교시점</th><th>순서</th><th>수정</th><th></th></tr>" +
    `<tr><td>${d.active ? "" : "●"}</td><td>기본</td><td class="dim">프로필 없이 settings.json + programs/</td><td></td><td></td><td></td>
      <td>${d.active ? `<button class="btn" data-pja="">사용</button>` : ""}</td></tr>` +
    d.list.map(p => `<tr><td>${p.active ? "●" : ""}</td><td><b>${esc(p.name)}</b></td><td class="small">${esc(p.description)}</td>
      <td>${p.points ?? ""}</td><td>${p.sequences ?? ""}</td><td class="small dim">${esc((p.modified || "").replace("T", " "))}</td>
      <td style="white-space:nowrap">${p.active ? "" : `<button class="btn" data-pja="${esc(p.id)}">사용</button> <button class="btn" data-pjx="${esc(p.id)}" title="projects/_archive/ 로 옮김 (되살릴 수 있음)">보관</button> <button class="btn" data-pjd="${esc(p.id)}" title="프로필 폴더 통째로 삭제 (되돌릴 수 없음)">삭제</button>`}</td></tr>`).join("");
  $$("[data-pja]").forEach(b => b.onclick = async () => {
    if (!confirm("프로필을 바꾸면 로봇·PLC 설정이 그 프로필 것으로 바뀌고, 연결 정보가 다르면 다시 연결합니다. 바꿀까요?")) return;
    PJ.seq = null; pjLoad(await call("project_activate", b.dataset.pja));
  });
  $$("[data-pjd]").forEach(b => b.onclick = async () => {
    const id = b.dataset.pjd;
    if (!confirm(`프로필 '${id}' 을(를) 삭제할까요?\n교시점·순서·프로그램·백업이 모두 지워집니다.`)) return;
    if (!confirm(`정말 삭제합니까? '${id}' 은(는) 되돌릴 수 없습니다.\n(되살릴 가능성이 있으면 [취소] 후 [보관]을 쓰세요)`)) return;
    pjLoad(await call("project_delete", id));
  });
  $$("[data-pjx]").forEach(b => b.onclick = async () => { if (confirm("이 프로필을 보관함으로 옮길까요?")) pjLoad(await call("project_archive", b.dataset.pjx)); });
  $("#pjMeta").innerHTML = d.active ? `<div class="row wrap"><label>이름 <input id="pjMetaName" value="${esc(d.meta.name)}" style="width:180px"></label>
      <input id="pjMetaDesc" value="${esc(d.meta.description)}" placeholder="설명" style="width:280px"><button class="btn" id="pjMetaSave">저장</button></div>
      <p class="note">폴더: projects/${esc(d.active)}/ · 프로그램 폴더: ${esc(d.program_dir)}</p>` : "";
  if (d.active) $("#pjMetaSave").onclick = async () => pjLoad(await call("project_meta", $("#pjMetaName").value, $("#pjMetaDesc").value));
  $("#pjSnapWrap").style.display = d.active ? "" : "none";
  if (d.active) {
    const sn = d.snapshots || [];
    $("#pjSnaps").innerHTML = sn.length ? "<tr><th>저장 시각</th><th>메모</th><th>교시</th><th>순서</th><th></th></tr>" + sn.slice(0, 15).map(x => `<tr>
      <td class="small">${esc((x.saved || x.file).replace("T", " "))}</td><td>${esc(x.memo)}</td><td>${x.taught ?? ""}/${x.points ?? ""}</td><td>${x.sequences ?? ""}</td>
      <td style="white-space:nowrap">${x.broken ? "" : `<button class="btn" data-snr="${esc(x.file)}">불러오기</button>`} <button class="btn" data-snd="${esc(x.file)}" title="이 백업 파일 삭제">✕</button></td></tr>`).join("")
      : "<tr><td class='dim'>백업이 없습니다. 교시를 끝낼 때마다 [백업 저장]을 눌러 두세요. (교시할 때마다 project.json 에는 자동 저장됨)</td></tr>";
    $$("[data-snd]").forEach(b => b.onclick = async () => {
      if (!confirm(`백업 '${b.dataset.snd}' 을(를) 삭제할까요?`)) return;
      if (!confirm(`정말 삭제합니까? 되돌릴 수 없습니다.`)) return;
      pjLoad(await call("project_snapshot_delete", b.dataset.snd));
    });
    $$("[data-snr]").forEach(b => b.onclick = async () => {
      if (!confirm(`'${b.dataset.snr}' 상태로 되돌릴까요?\n지금 상태는 자동으로 한 번 더 백업됩니다.`)) return;
      pjLoad(await call("project_snapshot_restore", b.dataset.snr));
    });
  }
  const off = '<p class="note">프로젝트 프로필을 만들거나 고르면 사용할 수 있습니다.</p>';
  ["ioWrap", "ptWrap", "seqWrap"].forEach(id => { const el = $("#" + id); el.style.display = d.active ? "" : "none";
    let n = el.nextElementSibling; if (n && n.classList.contains("pjoff")) n.remove();
    if (!d.active) el.insertAdjacentHTML("afterend", `<div class="pjoff">${off}</div>`); });
  if (!d.active) return;
  renderIo(); renderPts(); renderSeq();
}
function renderIo() {
  const seqs = Object.entries((PJ.d && PJ.d.sequences) || {});
  const robots = (S.settings.robots || []).filter(r => r.enabled).map(r => r.rid);
  const tgtOpts = x => x.action === "run"
    ? `<option value="">(순서 선택)</option>` + seqs.map(([n, s]) => `<option value="${esc(n)}" ${x.target === n ? "selected" : ""}>${esc(n)} (${esc(s.rid)})</option>`).join("")
    : x.action ? robots.map(r => `<option ${x.target === r ? "selected" : ""}>${r}</option>`).join("") : `<option value="">-</option>`;
  const ACTS = [["", "없음"], ["run", "순서 실행"], ["stop", "정지"], ["home", "HOME"]];
  $("#ioTbl").innerHTML = "<tr><th>이름</th><th>종류</th><th>주소</th><th>설명</th><th title='신호 OFF→ON 때 바로 실행 (신호 감시 사용 시)'>동작</th><th>대상</th><th></th></tr>" + PJ.io.map((x, i) => `<tr data-io="${i}">
    <td><input data-f="name" value="${esc(x.name)}" placeholder="SLIDE_END"></td>
    <td><select data-f="source">${["plc", "robot_di", "robot_do"].map(o => `<option ${x.source === o ? "selected" : ""}>${o}</option>`).join("")}</select></td>
    <td><input data-f="address" value="${esc(x.address)}" placeholder="${x.source === "plc" ? "M260" : "4"}" style="width:80px"></td>
    <td><input data-f="desc" value="${esc(x.desc)}"></td>
    <td><select data-f="action" data-ioact="${i}">${ACTS.map(([v, l]) => `<option value="${v}" ${(x.action || "") === v ? "selected" : ""}>${l}</option>`).join("")}</select></td>
    <td><select data-f="target" ${x.action ? "" : "disabled"}>${tgtOpts(x)}</select></td>
    <td><button class="btn" data-iox="${i}">✕</button></td></tr>`).join("");
  $$("[data-iox]").forEach(b => b.onclick = () => { pjReadIo(); PJ.io.splice(+b.dataset.iox, 1); renderIo(); });
  $$("[data-ioact]").forEach(s => s.onchange = () => { pjReadIo(); const x = PJ.io[+s.dataset.ioact];
    x.target = x.action === "run" ? "" : x.action ? (robots[0] || "") : ""; renderIo(); });
}
function pjReadIo() { $$("#ioTbl [data-io]").forEach(tr => { const x = PJ.io[+tr.dataset.io]; $$("[data-f]", tr).forEach(i => x[i.dataset.f] = i.value.trim()); }); }
async function ptUndo(x, redo) {
  const tgt = redo ? x.redo : (x.history || []).slice(-1)[0];
  if (!tgt) return toast(redo ? "다시 실행할 것이 없습니다" : "되돌릴 이전 좌표가 없습니다", "err");
  const f = v => v ? v.slice(0, 3).map(n => Number(n).toFixed(1)).join(", ") : "-";
  if (!confirm(`${x.name} ${redo ? "다시 실행" : "교시 되돌리기"}\n지금: ${f(x.task)}\n→ ${redo ? "되돌리기 전" : "이전"}: ${f(tgt.task)} (${(tgt.taught || "").slice(5, 16).replace("T", " ")})`)) return;
  pjLoad(await call("point_undo", S.rid, x.name, !!redo));
}
function viaOpts(sel) {
  const named = (cfg().vias || []).map(v => v.name);
  const o = [["", "없음"], ["@home", "HOME 경유점 (기본)"], ...named.map(n => [n, n])];
  if (sel && sel !== "@home" && !named.includes(sel)) o.push([sel, sel + " (없음!)"]);
  return o.map(([v, t]) => `<option value="${esc(v)}" ${v === sel ? "selected" : ""}>${esc(t)}</option>`).join("");
}
function ptDragInit(list) {
  // 좌클릭 드래그로 교시점 순서 바꾸기 (입력칸·버튼 위에서는 드래그 안 함)
  let from = -1;
  const rows = $$("#ptTbl tr[data-ptrow]");
  const clear = () => rows.forEach(r => r.classList.remove("drop-above", "drop-below", "dragging"));
  rows.forEach(tr => {
    tr.onmousedown = e => { tr.draggable = e.button === 0 && !e.target.closest("input,select,button,option,textarea"); };
    tr.ondragstart = e => { from = +tr.dataset.ptrow; tr.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", String(from)); };
    tr.ondragend = () => { tr.draggable = false; from = -1; clear(); };
    tr.ondragover = e => {
      if (from < 0) return;
      e.preventDefault();
      const r = tr.getBoundingClientRect(), below = e.clientY > r.top + r.height / 2;
      rows.forEach(x => x !== tr && x.classList.remove("drop-above", "drop-below"));
      tr.classList.toggle("drop-below", below); tr.classList.toggle("drop-above", !below);
    };
    tr.ondrop = async e => {
      e.preventDefault();
      const to0 = +tr.dataset.ptrow, below = tr.classList.contains("drop-below"), f = from;
      clear();
      if (f < 0) return;
      const names = list.map(x => x.name), [m] = names.splice(f, 1);
      let to = to0 + (below ? 1 : 0); if (f < to) to--;
      names.splice(to, 0, m);
      if (names.join() === list.map(x => x.name).join()) return;
      pjLoad(await call("point_reorder", S.rid, names));
    };
  });
}
function ptUseBadge(name) {
  // 움직임 순서에서 이 점으로 가는 방법: 관절(movej, 교시 관절값) / 직선(movel, 작업좌표) / 혼합
  const J = [], L = [];
  Object.entries((PJ.d && PJ.d.sequences) || {}).forEach(([sn, q]) => {
    if (q.rid !== S.rid) return;
    (q.steps || []).forEach((s, i) => {
      if (s.point !== name || (s.type !== "movej" && s.type !== "movel")) return;
      const h = s.dz === null || s.dz === undefined ? "위 기본" : Number(s.dz) ? `위 ${s.dz}` : "점";
      (s.type === "movej" ? J : L).push(`${sn} ${i + 1}번 (${h})`);
    });
  });
  const tip = [...J.map(t => "관절 " + t), ...L.map(t => "직선 " + t)].join("\n");
  const b = (txt, bg, fg = "#000") => `<span title="${esc(tip || "움직임 순서에서 안 씀")}" style="display:inline-block;padding:1px 7px;border-radius:9px;font-size:12px;font-weight:bold;background:${bg};color:${fg};white-space:nowrap">${txt}</span>`;
  if (J.length && L.length) return b(`관절+직선 혼합 (${J.length}/${L.length})`, "var(--warn)");
  if (J.length) return b(`관절 ${J.length}`, "var(--acc)");
  if (L.length) return b(`직선 ${L.length}`, "var(--ok)");
  if (REWORK_PTS[name]) {
    // 색 혼합 재작업(JOB 203)은 움직임 순서가 아니라 Studio 가 직접 순서를 만들어 씀 (k2_gateway _pull_cmds) → 여기서 따로 표시
    const on = Number(((cfg() || {}).k2 || {}).color_rework || 0) === 1;
    const t = `색 혼합 재작업(JOB 203): ${REWORK_PTS[name]}\n지금 ${on ? "켜짐" : "꺼짐"} · PLC 탭 → ② K2 JOB 설정 → 운전 방식 → 색 섞인 팩 빼고 다시 조립`;
    return `<span title="${esc(t)}" style="display:inline-block;padding:1px 7px;border-radius:9px;font-size:12px;font-weight:bold;white-space:nowrap;${on ? "background:var(--ok);color:#000" : "border:1px solid var(--warn);color:var(--warn)"}">색 혼합 재작업 ${on ? "켜짐" : "꺼짐"}</span>`;
  }
  return `<span class="dim small">안 씀</span>`;
}
const REWORK_PTS = { TANK_PULL: "섞인 팩을 흡착해 빼는 자리 (경유점이 '없음'이면 TANK_INSERT 의 경유점으로 드나듦)", NG_DROP: "뺀 팩을 버리는 자리" };
function renderPts() {
  if (!pjHas()) return;
  $("#ptRid").textContent = `${S.rid} ${cfg().name} (위 로봇 선택 바로 바꿈)`;
  const list = (PJ.d.points || {})[S.rid] || [];
  $("#ptTbl").innerHTML = list.length ? "<tr><th title='잡고 위아래로 끌어서 순서 바꾸기'></th><th>이름</th><th>설명</th><th>묶음</th><th title='이 점만 진입 높이 다르게 (빈칸 = 프로필 기본)'>진입</th><th title='켜면 이 점으로 들어가고 나올 때 안전 설정의 경유점을 거침 (예: Vision 거치대 피하기)'>경유</th><th>상태</th><th title='움직임 순서에서 이 점으로 가는 방법. 관절 = 교시 관절값(movej), 직선 = 작업좌표(movel). 둘 다 쓰면 혼합'>순서 이동</th><th>X Y Z U V W</th><th></th></tr>" + list.map((x, i) => `<tr data-ptrow="${i}">
    <td class="ptdrag" title="잡고 위아래로 끌어서 순서 바꾸기">≡</td>
    <td><b class="ptpick${S.ptSel === x.name ? " on" : ""}" data-pts="${esc(x.name)}" title="클릭 = 패드 Enter 로 교시할 점">${S.ptSel === x.name ? "▶ " : ""}${esc(x.name)}</b></td><td><input data-ptd="${i}" value="${esc(x.desc)}" style="width:100%;min-width:180px"></td>
    <td><input data-ptg="${i}" value="${esc(x.group || "")}" style="width:80px"></td>
    <td style="white-space:nowrap"><input data-pta="${i}" type="number" value="${x.approach ?? ""}" placeholder="${PJ.d.approach_mm ?? 30}" style="width:56px" title="이 점의 진입 높이 mm (빈칸 = 기본 ${PJ.d.approach_mm ?? 30})">
      <select data-ptad="${i}" title="진입 방향: 수직 위 = 베이스 Z 위쪽 / 툴 Z = 그리퍼가 향한 방향 뒤쪽으로 빠진 지점에서 툴 방향으로 직선 진입 (비스듬히 꽂는 점)"><option value="base_z">↑ 수직</option><option value="tool_z" ${x.approach_dir === "tool_z" ? "selected" : ""}>툴 Z</option></select>
      <label class="small" style="white-space:nowrap" title="놓는 위치 카메라 보정: 이 점으로 내려가기 직전(진입 지점)에 작업 자리 카메라로 부품이 홈에서 얼마나 밀렸나·돌아갔나를 재서 저속으로 맞춘 뒤 내려감. 비전 탭 → 작업 자리 카메라에서 기준 사진·네모·캘리브레이션을 먼저 하세요"><input type="checkbox" data-ptvg="${i}" ${x.vision_guide ? "checked" : ""}> 카메라 보정</label></td>
    <td><select data-ptv="${i}" title="이 점으로 들어가고 나올 때 거칠 경유점 (안전 설정 탭에서 등록)" style="max-width:130px">${viaOpts(x.via === true ? "@home" : (x.via || ""))}</select></td>
    <td class="small">${x.taught ? `<span style="color:var(--ok)">교시 ${esc(x.taught.slice(5, 16).replace("T", " "))}</span>` + (x.joint ? "" : " <span class='dim'>(관절값 없음)</span>") : "<span style='color:var(--warn)'>미교시</span>"}</td>
    <td>${ptUseBadge(x.name)}</td>
    <td class="small" title="${x.joint ? "관절값 J1~J6: " + x.joint.map(f2).join(" ") : "관절값 없음"}">${x.task ? x.task.map(f2).join(" ") : "-"}${x.joint ? `<div class="dim" style="font-size:11px">J ${x.joint.map(f2).join(" ")}</div>` : ""}</td>
    <td style="white-space:nowrap" class="ptbtns"><button class="btn run" data-ptt="${i}" title="지금 로봇 위치를 이 점으로 저장">교시</button>
      <button class="btn run" data-ptsafe="${i}" ${x.joint && x.task ? "" : "disabled"} title="안전 이동: 지금 위치에서 올라감 → (경유점) → 목표 진입 지점까지 관절 이동 → 진입 방향으로 내려감"><b>▶ 안전 이동</b></button>
      <select class="btn" data-ptgo="${i}" title="다른 이동 방법" style="width:92px">
        <option value="">이동 ▾</option>
        <option value="movej" ${x.joint ? "" : "disabled"}>관절 이동 (교시 관절값)</option>
        <option value="movel" ${x.task ? "" : "disabled"}>직선 이동 (교시점)</option>
        <option value="up" ${x.task ? "" : "disabled"}>${x.approach_dir === "tool_z" ? "툴 방향 " : ""}위 ${x.approach ?? PJ.d.approach_mm ?? 30} 직선</option>
        <option value="upj" ${x.joint && x.task ? "" : "disabled"}>${x.approach_dir === "tool_z" ? "툴 방향 " : ""}위 ${x.approach ?? PJ.d.approach_mm ?? 30} 관절 이동</option>
      </select>
      <select class="btn" data-ptmore="${i}" title="이름 바꾸기 · 삭제" style="width:44px">
        <option value="">⋯</option>
        <option value="undo" ${(x.history || []).length ? "" : "disabled"}>↶ 교시 되돌리기 (${(x.history || []).length})</option>
        <option value="redo" ${x.redo ? "" : "disabled"}>↷ 다시 실행</option>
        <option value="rename">이름 바꾸기</option><option value="delete">삭제</option>
      </select></td></tr>`).join("")
    : "<tr><td class='dim'>교시점이 없습니다. 아래에서 추가하세요.</td></tr>";
  $$("[data-pts]").forEach(el => el.onclick = () => { S.ptSel = el.dataset.pts; renderPts(); });
  ptDragInit(list);
  padHint();
  const save = async (i, patch) => {
    pjLoad(await call("point_save", S.rid, { name: list[i].name, ...patch }));
    if ("approach_dir" in patch || "via" in patch) await reloadSeqProgs();
  };
  $$("[data-ptd]").forEach(el => el.onchange = () => save(+el.dataset.ptd, { desc: el.value }));
  $$("[data-ptg]").forEach(el => el.onchange = () => save(+el.dataset.ptg, { group: el.value }));
  $$("[data-pta]").forEach(el => el.onchange = () => save(+el.dataset.pta, { approach: el.value === "" ? null : Number(el.value) }));
  $$("[data-ptv]").forEach(el => el.onchange = async () => {
    const v = el.value;
    await save(+el.dataset.ptv, { via: v });
    const n = (cfg().home_via || []).length;
    if (v === "@home" && !n) toast("HOME 경유점이 없습니다 - 안전 설정 → HOME 경유점에서 교시하세요", "err");
    else toast(v ? `경유: ${v === "@home" ? `HOME 경유점 ${n}개` : v} - 이 점으로 들어가고 나올 때 거침 (순서 파일 자동 갱신)` : "경유 없음");
  });
  $$("[data-ptvg]").forEach(el => el.onchange = async () => {
    if (el.checked && !confirm(`${list[+el.dataset.ptvg].name} 에 놓는 위치 카메라 보정을 켤까요?\n이 점으로 내려가기 직전에 카메라로 재고 로봇이 최대 상한(mm·°)만큼 저속으로 옮긴 뒤 내려갑니다.\n처음에는 사람이 지켜보며 저속으로 시험하세요.`)) { el.checked = false; return; }
    await save(+el.dataset.ptvg, { vision_guide: el.checked });
    toast(el.checked ? "카메라 보정 켬 - 이 점으로 내려가기 직전에 재고 맞춤" : "카메라 보정 끔");
  });
  $$("[data-ptad]").forEach(el => el.onchange = async () => { await save(+el.dataset.ptad, { approach_dir: el.value });
    toast(el.value === "tool_z" ? "툴 Z 진입: 위 N·관절 위·안전 이동·순서의 '위로' 단계가 툴 방향으로 바뀝니다 (순서 파일 자동 갱신)" : "수직 위 진입으로 바꿈"); });
  $$("[data-ptt]").forEach(b => b.onclick = async () => {
    const x = list[+b.dataset.ptt];
    if (x.taught && !confirm(`${x.name} 을(를) 지금 로봇 위치로 덮어쓸까요?`)) return;
    const r = await call("point_teach", S.rid, x.name); if (r.ok) { S.lastTaught = x.name; S.lastUndo = "teach"; } pjLoad(r);
    if (r.ok) await reloadSeqProgs();
  });
  $$("[data-ptsafe]").forEach(b => b.onclick = async () => {
    const x = list[+b.dataset.ptsafe], up = x.approach ?? PJ.d.approach_mm ?? 30;
    const via = x.via === true ? "@home" : (x.via || "");
    if (!confirm(`${x.name} 안전 이동: 올라감 →${via ? ` 경유점(${via === "@home" ? "HOME 경유점" : via}) →` : ""} ${x.approach_dir === "tool_z" ? "툴 방향 " : ""}${up} mm 진입 지점까지 관절 이동 → 내려감. 주변을 확인하세요.`)) return;
    act("point_move_safe", S.rid, x.name);
  });
  $$("[data-ptgo]").forEach(el => el.onchange = () => {
    const x = list[+el.dataset.ptgo], how = el.value; el.value = "";
    if (!how) return;
    const up = x.approach ?? PJ.d.approach_mm ?? 30, tz = x.approach_dir === "tool_z" ? "툴 방향 " : "";
    const txt = { movej: "교시 관절값으로 관절 이동 (경로 높이 보장 안 됨)", movel: "교시점으로 직선 이동", up: `${tz}위 ${up} mm 로 직선 이동`, upj: `${tz}위 ${up} mm 로 관절 이동 (도달 불가면 자동으로 낮춤)` }[how];
    if (!confirm(`${x.name}: ${txt}. 주변을 확인하세요.`)) return;
    if (how === "movej" || how === "movel") act("point_move", S.rid, x.name, how, 0);
    else if (how === "up") act("point_move_up", S.rid, x.name);
    else act("point_move_up_joint", S.rid, x.name);
  });
  $$("[data-ptmore]").forEach(el => el.onchange = async () => {
    const x = list[+el.dataset.ptmore], a = el.value; el.value = "";
    if (a === "undo" || a === "redo") return ptUndo(x, a === "redo");
    if (a === "rename") { const n = prompt("새 이름 (영문/숫자/_)", x.name); if (n && n !== x.name) pjLoad(await call("point_save", S.rid, { orig: x.name, name: n.trim() })); }
    if (a === "delete" && confirm(`${x.name} 삭제?`)) pjLoad(await call("point_delete", S.rid, x.name));
  });
}
function renderSeq() {
  if (!pjHas()) return;
  const seqs = PJ.d.sequences || {};
  const seqOrd = n => (/OLD/i.test(n) ? "~" : "") + n;            // 이름 순, 예전(OLD) 것은 맨 아래
  $("#seqSel").innerHTML = `<option value="">(순서 고르기)</option>` + Object.entries(seqs)
    .sort(([a], [b]) => seqOrd(a).localeCompare(seqOrd(b))).map(([n, s]) => {
      const what = (s.desc || "").split(/[:(]/)[0].trim();          // 설명 앞부분 = 무슨 동작인지
      return `<option value="${esc(n)}" ${PJ.seq && PJ.seq.orig === n ? "selected" : ""}>${what ? esc(what) + " · " : ""}${esc(n)} · ${s.rid} · ${s.steps.length}단계</option>`;
    }).join("");
  const q = PJ.seq;
  if (document.activeElement !== $("#apMm")) $("#apMm").value = PJ.d.approach_mm ?? 30;
  $("#seqName").value = q ? q.name : ""; $("#seqRid").value = q ? q.rid : S.rid; $("#seqDesc").value = q ? q.desc : "";
  ["seqSave", "seqOpen", "seqRun", "seqRunTop", "seqDel"].forEach(id => $("#" + id).disabled = !q || (id !== "seqSave" && !q.orig));
  if (!q) { $("#seqTbl").innerHTML = "<tr><td class='dim'>순서를 고르거나 [새 순서]를 누르세요.</td></tr>"; return; }
  const pts = ((PJ.d.points || {})[q.rid] || []).map(x => x.name), sigs = Object.keys(PJ.d.io_names || {});
  const opt = (arr, v) => `<option value=""></option>` + arr.map(a => `<option ${a === v ? "selected" : ""}>${esc(a)}</option>`).join("") + (v && !arr.includes(v) ? `<option selected>${esc(v)}</option>` : "");
  const inp = (k, v, w = 70, ph = "") => `<input data-sk="${k}" value="${esc(v ?? "")}" style="width:${w}px" placeholder="${ph}">`;
  const cell = s => {
    switch (s.type) {
      case "movej": return `교시점 <select data-sk="point">${opt(pts, s.point)}</select> 위로(mm) ${inp("dz", s.dz, 70, s.dz === null ? `기본 ${PJ.d.approach_mm}` : "0")} 속도% ${inp("vel", s.vel, 50, "기본")} <span class="dim small">관절로 이동 (HOME에서 첫 진입용)</span>`;
      case "movel": return `교시점 <select data-sk="point">${opt(pts, s.point)}</select> 위로(mm) ${inp("dz", s.dz, 70, `기본 ${PJ.d.approach_mm}`)} 속도% ${inp("vel", s.vel, 50, "기본")}`;
      case "speed": return `속도% ${inp("vel", s.vel, 50)} 가속% ${inp("acc", s.acc, 50)}`;
      case "vacuum": return `<select data-sk="action">${["on", "off", "blow"].map(a => `<option ${s.action === a ? "selected" : ""}>${a}</option>`).join("")}</select>`;
      case "gripper": return `<select data-sk="action">${["close", "open"].map(a => `<option ${s.action === a ? "selected" : ""}>${a}</option>`).join("")}</select>`;
      case "wait": return `${inp("sec", s.sec, 60)} 초`;
      case "wait_sig": return `신호 <select data-sk="signal">${opt(sigs, s.signal)}</select> = <select data-sk="value"><option ${s.value == 1 ? "selected" : ""}>1</option><option ${s.value == 0 ? "selected" : ""}>0</option></select> 될 때까지, 최대 ${inp("timeout", s.timeout, 50)} 초`;
      case "set_sig": return `신호 <select data-sk="signal">${opt(sigs, s.signal)}</select> ← <select data-sk="value"><option ${s.value == 1 ? "selected" : ""}>1</option><option ${s.value == 0 ? "selected" : ""}>0</option></select>`;
      case "comment": return inp("text", s.text, 420);
      default: return "";
    }
  };
  // [▶ 여기까지] 진행: 끝난 단계 버튼 = 초록 ✓, 다음 버튼은 그 다음 단계부터 이어서 실행
  const sp = seqProg(q), done = sp.done || 0, runR = sp.running || null;
  PJ.progKey = seqProgKey(q);
  const uptoBtn = i => {
    const n = i + 1;
    if (runR && n === runR[1]) return `<button class="btn" disabled style="background:var(--warn);color:#000">▶ 실행 중 ${runR[0]}~${n}</button>`;
    if (done && n === done) return `<button class="btn" data-supto="${i}" style="background:var(--ok);color:#000;font-weight:bold" title="여기까지 했음. 다시 누르면 처음부터 다시">✓ ${n}번까지 함</button>`;
    if (done && n < done) return `<button class="btn" data-supto="${i}" style="opacity:.55" title="이미 지난 단계. 누르면 처음부터 1~${n}단계 다시">✓ 지남</button>`;
    if (done && n > done) return `<button class="btn run" data-supto="${i}" title="지금 위치에서 ${done + 1}~${n}단계 이어서 실행하고 멈춤">▶ 이어서 ${done + 1}~${n}</button>`;
    return `<button class="btn run" data-supto="${i}" title="HOME부터 이 단계까지만 실행하고 멈춤. 흡착은 켜진 그대로라 부품을 든 채 조그·교시할 수 있음">▶ 여기까지</button>`;
  };
  $("#seqTbl").innerHTML = `<tr><th>#</th><th>단계</th><th>내용</th><th>${done ? `<span class="small" style="color:var(--ok)">${done}단계까지 진행</span> <button class="btn small" data-supreset title="진행 표시를 지우고 다음엔 처음부터">진행 지우기</button>` : ""}</th></tr>` + q.steps.map((s, i) => `<tr data-si="${i}" ${done && i < done ? 'style="opacity:.75"' : ""}>
    <td>${i + 1}</td><td style="white-space:nowrap${s.type === "movej" ? ";color:var(--acc);font-weight:bold" : s.type === "movel" ? ";color:var(--ok);font-weight:bold" : ""}">${STEP_NAMES[s.type] || s.type}${s.type === "movel" || s.type === "movej"
      ? ` <button class="btn small" data-swap="${i}" title="${s.type === "movel" ? "관절 이동(movej)으로 바꾸기: 공중 이동이 부드러워짐 (경로가 호를 그림)" : "직선 이동(movel)으로 바꾸기: 수직 진입·후퇴용"}">⇄ ${s.type === "movel" ? "관절" : "직선"}</button>` : ""}</td><td>${cell(s)}</td>
    <td style="white-space:nowrap">${uptoBtn(i)}<span style="display:inline-block;width:28px"></span><button class="btn" data-sm="${i}:-1">↑</button> <button class="btn" data-sm="${i}:1">↓</button>
      <button class="btn" data-sc="${i}" title="복제">⧉</button> <button class="btn" data-sx="${i}" title="이 단계 지우기 (저장 전까지는 순서를 다시 고르면 되돌아감)">✕</button></td></tr>`).join("");
  $$("#seqTbl [data-si]").forEach(tr => $$("[data-sk]", tr).forEach(el => el.onchange = () => {
    const s = q.steps[+tr.dataset.si], k = el.dataset.sk;
    seqSnap();
    s[k] = ["dz", "vel", "acc", "sec", "timeout", "value"].includes(k) ? (el.value === "" ? null : Number(el.value)) : el.value;
  }));
  $$("[data-sm]").forEach(b => b.onclick = () => { const [i, d] = b.dataset.sm.split(":").map(Number), j = i + d;
    if (j < 0 || j >= q.steps.length) return; seqSnap(); [q.steps[i], q.steps[j]] = [q.steps[j], q.steps[i]]; renderSeq(); });
  $$("[data-swap]").forEach(b => b.onclick = () => {
    seqSnap();
    const s = q.steps[+b.dataset.swap];
    s.type = s.type === "movel" ? "movej" : "movel";      // 교시점·위로·속도는 그대로 (같은 좌표, 경로만 바뀜)
    if (!("dz" in s)) s.dz = 0;
    renderSeq(); toast(`${+b.dataset.swap + 1}번 → ${STEP_NAMES[s.type]} (저장해야 반영)`);
  });
  $$("[data-sc]").forEach(b => b.onclick = () => { const i = +b.dataset.sc; seqSnap(); q.steps.splice(i + 1, 0, JSON.parse(JSON.stringify(q.steps[i]))); renderSeq(); });
  $$("[data-sx]").forEach(b => b.onclick = () => { seqSnap(); q.steps.splice(+b.dataset.sx, 1); renderSeq();
    toast(`${+b.dataset.sx + 1}번 단계 지움 - 되돌리려면 Ctrl+Z 또는 [↶ 되돌리기] (저장해야 반영)`); });
  $$("[data-supto]").forEach(b => b.onclick = async () => {
    const n = +b.dataset.supto + 1, saved = q.orig && PJ.d.sequences[q.orig];
    if (!saved || JSON.stringify(saved.steps) !== JSON.stringify(q.steps)) return toast("순서를 먼저 저장하세요 (저장된 순서로 실행합니다)", "err");
    const d0 = seqProg(q).done || 0, cont = d0 && n > d0;
    const msg = cont
      ? `${q.rid} '${q.orig}' ${d0 + 1}~${n}단계를 이어서 실행하고 멈춥니다 (사전검증 후).\n지금 로봇 위치에서 ${d0 + 1}번 단계로 바로 움직입니다 (HOME 안 거침). 흡착은 그대로입니다.\n주변을 확인하세요.`
      : `${q.rid} 에서 '${q.orig}' 1~${n}단계만 실행하고 멈춥니다 (사전검증 후, HOME부터).${d0 ? `\n(${d0}단계까지 한 진행은 지우고 처음부터)` : ""}\n흡착·그리퍼는 그 상태 그대로 남습니다. 주변을 확인하세요.`;
    if (!confirm(msg)) return;
    if (d0 && !cont) await call("seq_progress_reset", q.rid);
    const r = await act("seq_run", q.rid, q.orig, n, cont ? d0 + 1 : 1);
    if (r.ok) renderSeq();
  });
  $$("[data-supreset]").forEach(b => b.onclick = async () => { await act("seq_progress_reset", q.rid); renderSeq(); });
  $("#seqRid").onchange = () => { seqSnap(); q.rid = $("#seqRid").value; renderSeq(); };
  const ub = $("#seqUndo"), u = seqUndoBox(q);
  if (ub) { ub.disabled = !u.undo.length; ub.textContent = `↶ 되돌리기${u.undo.length ? ` (${u.undo.length})` : ""}`; }
  const rb = $("#seqRedo"); if (rb) { rb.disabled = !u.redo.length; }
}

function padKey(e) {
  if (e.ctrlKey || e.altKey || e.metaKey) return false;
  if (e.code === "Numpad0" || e.code === "Home") { $("#rbHome").click(); return true; }
  if (e.code === "Enter" || e.code === "NumpadEnter") {
    if (S.tab === "vision") return false;        // 비전 탭에서는 교시 안 함 (조그만)
    if (S.tab === "jog") captureTp(); else padTeach();
    return true;
  }
  const k = (e.key || "").toLowerCase();
  if (k === "s") { PAD.vac = !PAD.vac; act("tool", S.rid, "vacuum", PAD.vac ? "on" : "off"); return true; }
  if (k === "a") { PAD.vac = false; act("tool", S.rid, "vacuum", "blow"); return true; }
  if (k === "g") { PAD.grip = !PAD.grip; act("tool", S.rid, "gripper", PAD.grip ? "close" : "open"); return true; }
  return false;
}
async function padTeach() {
  if (!pjHas()) return toast("프로젝트 프로필을 먼저 고르세요", "err");
  const list = (PJ.d.points || {})[S.rid] || [];
  const x = list.find(p => p.name === S.ptSel);
  if (!x) return toast("교시할 점을 표에서 먼저 클릭해 고르세요", "err");
  if (x.taught && !confirm(`${x.name} 을(를) 지금 로봇 위치로 덮어쓸까요?`)) return;
  const r = await call("point_teach", S.rid, x.name);
  if (r.ok) { S.lastTaught = x.name; S.lastUndo = "teach"; }
  if (r.ok) {                                   // 다음 점 자동 선택 (순서대로 연속 교시)
    const i = list.indexOf(x);
    if (i >= 0 && i + 1 < list.length) S.ptSel = list[i + 1].name;
  }
  pjLoad(r);
}
function padHint() {
  const el = $("#padHint"); if (!el) return;
  el.innerHTML = `패드 티칭 (${$("#jogFine").checked ? "<b>미세</b>" : "일반"} · CapsLock 전환): 8/2 X · 4/6 Y · 9/3 Z · 7/1 U · / * V · + − W · ` +
    `<b>Enter</b> 선택한 점에 교시 → 다음 점 · <b>Esc 전체 정지</b> · 0 긴급 HOME · S 흡착 · A BLOW · G 그리퍼` +
    (S.ptSel ? ` · 선택: <b>${esc(S.ptSel)}</b>` : " · <span style='color:var(--warn)'>표에서 점 이름을 클릭해 고르세요</span>");
}

// ------------------------------------------------------------------ 공정 로그
const PLG = { since: 0, rows: [], cfg: null, layout: [], loaded: false, seq: -1 };
const PLG_STATE = ["꺼짐", "대기", "동작 중", "경고", "알람", "고장"];
const PLG_F = [["station", "스테이션", ["ST1", "ST2", "ST3"]], ["plc_diag", "ST PLC 진단 감시 (SM0/SD0 + 아래 목록)", "bool"],
  ["http_enabled", "읽기 전용 HTTP 공유", "bool"], ["http_port", "HTTP 포트", "int"]];
const PLG_HMI_F = [["hmi_enabled", "메인 컨트롤로 전달 사용", "bool"], ["hmi_ip", "메인 컨트롤 IP", "str"], ["hmi_port", "포트", "int"],
  ["hmi_plctype", "PLC 종류", ["Q", "L", "QnA", "iQ-R", "iQ-L"]], ["hmi_commtype", "통신코드", ["binary", "ascii"]],
  ["hmi_base", "시작 주소 (32워드)", "str"], ["hmi_period_ms", "쓰기 주기 (ms)", "int"]];
function selHtml(fields, obj) {
  return fields.map(([k, lab, t]) => Array.isArray(t)
    ? `<label>${lab}<select data-s="${k}" data-t="str">${t.map(o => `<option ${obj[k] === o ? "selected" : ""}>${o}</option>`).join("")}</select></label>`
    : formHtml([[k, lab, t]], obj)).join("");
}
function renderAlarmPill(r) {
  const b = r.plog || {}, el = $("#alarmPill"); if (!el) return;
  const lv = b.top ? b.top.level : "";
  el.className = "pill " + (lv === "FAULT" || lv === "ALARM" ? "fault" : lv === "WARNING" ? "warn" : b.count ? "" : "on");
  el.textContent = b.count ? `알람 ${b.count} · ${b.top.name}` : "알람 0";
  el.title = b.top ? `${b.top.code} ${b.top.name}: ${b.top.msg}` : "활성 알람 없음";
  if (S.tab === "log" && PLG.loaded && b.seq !== PLG.seq && !$("#plgDay").value) plgLoad(false);
}
async function plgLoad(full = true) {
  const day = $("#plgDay").value;
  if (full) { PLG.since = 0; PLG.rows = []; }
  const r = await call("proclog_get", day ? 0 : PLG.since, $("#plgLevel").value, day);
  if (!r.ok) return toast(r.msg, "err");
  PLG.loaded = true; PLG.seq = r.status.seq;
  if (day) PLG.rows = r.events.filter(e => ({ INFO: 0, WARNING: 1, ALARM: 2, FAULT: 3 })[e.level] >= ({ INFO: 0, WARNING: 1, ALARM: 2 })[$("#plgLevel").value]);
  else { PLG.rows = PLG.rows.concat(r.events).slice(-500); if (r.events.length) PLG.since = r.events[r.events.length - 1].seq; }
  if (full || !PLG.cfg) {
    PLG.cfg = r.cfg; PLG.layout = r.layout;
    const cur = $("#plgDay").value;
    $("#plgDay").innerHTML = `<option value="">오늘 (실시간)</option>` + r.days.slice(1).map(d => `<option ${d === cur ? "selected" : ""}>${d}</option>`).join("");
    plgForms(r);
  }
  plgStatus(r.status);
  $("#plgTbl").innerHTML = "<tr><th>시각</th><th>레벨</th><th>출처</th><th>공정</th><th>코드</th><th>이름</th><th>내용</th></tr>" +
    PLG.rows.slice().reverse().map(e => `<tr class="${e.clear ? "ev-clear" : ""}" title="${esc(e.snapshot ? "상태 스냅샷 있음 (CSV/JSONL)" : "")}">
      <td>${esc(e.ts.slice(11, 19))}</td><td><span class="lv lv-${e.level}">${e.clear ? "해제" : e.level}</span></td><td>${esc(e.source)}${e.rid ? " " + esc(e.rid) : ""}</td>
      <td title="${esc(e.step_name || "")}">${e.step ?? ""}</td><td>${e.code || ""}${e.reason ? `/${e.reason}` : ""}</td><td>${esc(e.name)}${e.repeat_count > 1 ? ` ×${e.repeat_count}` : ""}</td>
      <td>${esc(e.msg)}${e.job_code ? ` <span class="dim">[JOB ${e.job_code}${e.cycle_id ? " C" + e.cycle_id : ""}]</span>` : ""}</td></tr>`).join("");
  $("#plgFile").textContent = `파일: ${r.status.file} (한 줄 = 이벤트 1개, 알람·고장은 그 순간 로봇·PLC 상태 포함)`;
}
function plgStatus(st) {
  const lvCls = st.state >= 4 ? "bad" : st.state === 3 ? "warn" : st.state >= 1 ? "ok" : "";
  const el = $("#plgState"); el.className = "plc-state " + lvCls;
  el.innerHTML = `<span class="lamp"></span><div><b>${esc(st.station)} ${PLG_STATE[st.state]}</b><div class="sub">${st.top ? `${st.top.code} ${esc(st.top.name)} · ${esc(st.top.msg)}` : "활성 알람 없음"} · 이벤트 ${st.seq}</div></div>`;
  $("#plgActive").innerHTML = st.active.length ? "<tr><th>활성 알람</th><th>레벨</th><th>처음</th><th>반복</th><th></th></tr>" + st.active.map(a => `<tr>
      <td>${a.code} ${esc(a.name)}<div class="dim">${esc(a.msg)}</div></td><td><span class="lv lv-${a.level}">${a.level}</span></td>
      <td>${esc(a.first_ts.slice(11, 19))}</td><td>${a.repeat_count}</td>
      <td><button class="btn" data-plgclr="${a.code}|${esc(a.device)}" title="확인 후 목록에서 내림 (원인이 남아 있으면 다시 올라옴)">확인</button></td></tr>`).join("") : "";
  $$("[data-plgclr]").forEach(b => b.onclick = async () => { const [c, d] = b.dataset.plgclr.split("|"); await act("proclog_clear", +c, d); plgLoad(false); });
  const h = st.hmi;
  const sp = st.step || {};
  $("#plgStepNow").innerHTML = !sp.device ? "<span class='dim'>꺼짐</span>" : sp.valid === "ok"
    ? `현재 <b>${sp.value}</b> ${esc(sp.name)} · ${sp.duration_s}초째` : `<span class="lv lv-WARNING">못 읽음</span> 마지막 ${sp.value ?? "-"}`;
  $("#plgHmiState").innerHTML = !h.enabled ? "<span class='dim'>전달 꺼짐</span>" : h.connected
    ? `<b style="color:var(--ok)">● 전달 중</b> (${h.writes}회)` : `<b style="color:var(--err)">● 전달 안 됨</b> ${esc(h.error || "")}`;
}
function plgForms(r) {
  const c = PLG.cfg;
  $("#plgForm").innerHTML = selHtml(PLG_F, c);
  $("#plgHmiForm").innerHTML = selHtml(PLG_HMI_F, c);
  $("#plgRange").textContent = r.range;
  $("#plgLayout").innerHTML = "<tr><th>주소</th><th>이름</th><th>내용</th></tr>" + PLG.layout.map(x => `<tr><td>${esc(x.dev)}</td><td>${esc(x.name)}</td><td>${esc(x.desc)}</td></tr>`).join("");
  plgDrawDiag();
  $("#plgStepDev").value = c.step_device || "";
  $("#plgStepPlc").innerHTML = plcSel("", c.step_plc, " ").replace(/^<select >|<\/select>$/g, "");
  const hp = (c.hmi_plc || "").toUpperCase();
  $("#plgHmiPlc").innerHTML = `<option value="">직접 연결 (아래 IP/포트)</option>` + plcNames().map(n => `<option ${hp === n ? "selected" : ""}>${esc(n)}</option>`).join("") +
    (hp && !plcNames().includes(hp) ? `<option selected>${esc(hp)}</option>` : "");
  plgDrawStep();
}
function plgDrawStep() {
  const L = PLG.cfg.step_map;
  $("#plgStepMap").innerHTML = "<tr><th>번호</th><th>공정명</th><th></th></tr>" + L.map((x, i) => `<tr>
    <td><input data-sk="code" data-si="${i}" value="${x.code}" style="width:60px"></td>
    <td><input data-sk="name" data-si="${i}" value="${esc(x.name)}" style="width:220px"></td>
    <td><button class="btn" data-sx="${i}">✕</button></td></tr>`).join("");
  $$("#plgStepMap [data-sk]").forEach(el => el.onchange = () => { const x = L[+el.dataset.si]; x[el.dataset.sk] = el.dataset.sk === "code" ? Number(el.value || 0) : el.value.trim(); });
  $$("#plgStepMap [data-sx]").forEach(b => b.onclick = () => { L.splice(+b.dataset.sx, 1); plgDrawStep(); });
}
function plgDrawDiag() {
  const L = PLG.cfg.diag_devices;
  $("#plgDiag").innerHTML = "<tr><th>이름</th><th>PLC</th><th>디바이스</th><th>레벨</th><th>코드</th><th>설명</th><th></th></tr>" + L.map((x, i) => `<tr>
    <td><input data-dk="name" data-di="${i}" value="${esc(x.name)}" style="width:120px"></td>
    <td>${plcSel(`data-dk="plc" data-di="${i}"`, x.plc, " ")}</td>
    <td><input data-dk="device" data-di="${i}" value="${esc(x.device)}" style="width:70px" placeholder="M700"></td>
    <td><select data-dk="level" data-di="${i}">${["WARNING", "ALARM", "FAULT", "INFO"].map(o => `<option ${x.level === o ? "selected" : ""}>${o}</option>`).join("")}</select></td>
    <td><input data-dk="code" data-di="${i}" value="${x.code || ""}" style="width:60px" placeholder="0"></td>
    <td><input data-dk="desc" data-di="${i}" value="${esc(x.desc || "")}" style="width:160px"></td>
    <td><button class="btn" data-dx="${i}">✕</button></td></tr>`).join("");
  $$("#plgDiag [data-dk]").forEach(el => el.onchange = () => { const x = L[+el.dataset.di]; x[el.dataset.dk] = el.dataset.dk === "code" ? Number(el.value || 0) : el.value.trim(); });
  $$("#plgDiag [data-dx]").forEach(b => b.onclick = () => { L.splice(+b.dataset.dx, 1); plgDrawDiag(); });
}
function plgRead() {
  const c = JSON.parse(JSON.stringify(PLG.cfg)); formRead("#plgForm", c); formRead("#plgHmiForm", c);
  c.step_device = $("#plgStepDev").value.trim(); c.step_plc = $("#plgStepPlc").value; c.hmi_plc = $("#plgHmiPlc").value; return c;
}
function buildProcLog() {
  $("#alarmPill").onclick = () => showTab("log");
  $("#plgLevel").onchange = () => plgLoad(true);
  $("#plgDay").onchange = () => plgLoad(true);
  $("#plgExport").onclick = () => act("proclog_export", $("#plgDay").value);
  const note = async () => { const r = await act("proclog_note", $("#plgNote").value); if (r.ok) { $("#plgNote").value = ""; plgLoad(false); } };
  $("#plgNoteBtn").onclick = note;
  $("#plgNote").onkeydown = e => { if (e.key === "Enter") { e.stopPropagation(); note(); } };
  $("#plgStepAdd").onclick = () => { const L = PLG.cfg.step_map; L.push({ code: (L.length ? L[L.length - 1].code : 2000) + 10, name: "" }); plgDrawStep(); };
  $("#plgDiagAdd").onclick = () => { PLG.cfg.diag_devices.push({ name: "", device: "", level: "WARNING", code: 0, desc: "", when: "nonzero" }); plgDrawDiag(); };
  $("#plgHmiTest").onclick = async () => { const b = $("#plgHmiTest"); b.disabled = true; await act("proclog_hmi_test", plgRead()); b.disabled = false; };
  $("#plgSave").onclick = async () => {
    const c = plgRead();
    if (c.hmi_enabled && !PLG.cfg.hmi_enabled && !confirm(`메인 컨트롤 ${c.hmi_ip}:${c.hmi_port} 의 ${c.hmi_base}부터 32워드에 주기적으로 씁니다.\nMAIN 담당과 합의한 주소인지 확인했나요?`)) return;
    const r = await act("proclog_save", c);
    if (r.ok) { if (r.settings) S.settings = r.settings; plgLoad(true); }
  };
}
