/* 비전 탭: 카메라 화면 · 사진 저장 · 부품 네모 · 시험 판정 (app.js 의 call/act/toast/esc 사용) */
"use strict";
const VIS = { st: null, view: "live", rois: [], drag: null, loop: 0, refImg: "", judging: false, zoomPick: false };
const VIS_PROPS = [["exposure", "노출", -13, 0], ["focus", "초점", 0, 255], ["brightness", "밝기", 0, 255], ["contrast", "대비", 0, 255],
  ["saturation", "색 진하기", 0, 255], ["gain", "게인", 0, 255], ["sharpness", "선명도", 0, 255]];
const VIS_ADJ = [["adj_dark", "밝은 곳 어둡게", 0.3, 5, 0.1, 1], ["adj_bright", "전체 밝기", -100, 100, 1, 0], ["adj_contrast", "대비", 0.3, 3, 0.05, 1]];
const VIS_TOL = [["loose", "느슨"], ["mid", "보통"], ["strict", "엄격"]];
const VIS_LIM = [["max_diff_pct", "달라져도 되는 면적 (%)", 1], ["pixel_diff", "다르다고 볼 밝기·색 차이", 1], ["max_shift_px", "허용 위치 차이 (픽셀)", 1],
  ["search_px", "위치 찾는 범위 (픽셀)", 1], ["min_match", "모양 일치 최소값 (0.6~1)", 0.05], ["settle_s", "찍기 전 기다림 (초)", 0.1],
  ["still_s", "멈춘 걸로 볼 시간 (초)", 0.1], ["still_timeout_s", "멈춤 최대 기다림 (초, 0=확인 안 함)", 0.5], ["still_pct", "움직임으로 볼 화면 변화 (%)", 0.1]];

function buildVision() {
  $("#visStepCam").onclick = () => $("#visPower").click();
  const closeBig = () => { $("#visBig").hidden = true; $("#visBigImg").removeAttribute("src"); };
  $("#visBig").onclick = e => { if (e.target.id === "visBig") closeBig(); };
  $("#visBigX").onclick = closeBig;
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("#visBig").hidden) closeBig(); });
  $("#visPower").onclick = async () => {
    await act("vision_power", !(VIS.st && VIS.st.running));
    await visState(); visProps();
  };
  $$("#visView button").forEach(b => b.onclick = () => visSetView(b.dataset.v));
  $$("[data-cap]").forEach(b => b.onclick = async () => {
    const r = await act("vision_capture", b.dataset.cap);
    if (r.ok) visCounts(r.counts);
  });
  $("#visFolder").onclick = () => call("vision_folder");
  const pick = on => { VIS.zoomPick = on; $(".vis-stage").classList.toggle("zoompick", on); $("#visZoom").classList.toggle("on", on); };
  $("#visZoom").onclick = () => {
    pick(!VIS.zoomPick);
    if (VIS.zoomPick) toast("확대할 곳을 화면 위에서 마우스로 끄세요 (원본 해상도로 잘라서 보고 판정합니다)");
  };
  const setZoom = async zoom => {
    if (VIS.rois.length && !confirm("확대할 곳을 바꾸면 부품 네모를 다시 그려야 합니다. 바꿀까요?\n(기준 사진은 그대로 씁니다)")) return;
    const r = await act("vision_save", { zoom });
    if (r.ok) { VIS.st = r; VIS.rois = r.cfg.rois; VIS.refImg = ""; visRoiTable(); visSetView(VIS.view); visDraw(); visRefs(); }
  };
  VIS.setZoom = (rect) => {                      // 지금 보이는 곳 안에서 고른 비율 → 전체 화면 비율
    const z = (VIS.st && VIS.st.cfg.zoom) || [0, 0, 1, 1];
    pick(false);
    setZoom([z[0] + rect[0] * z[2], z[1] + rect[1] * z[3], rect[2] * z[2], rect[3] * z[3]]);
  };
  $("#visZoomOff").onclick = () => { pick(false); const z = VIS.st && VIS.st.cfg.zoom; if (z && z.join() !== "0,0,1,1") setZoom([0, 0, 1, 1]); };
  $("#visSetRef").onclick = async () => {
    if (VIS.st && VIS.st.has_ref && !confirm("지금 화면을 새 기준 사진으로 바꿀까요? (이전 사진은 폴더에 남습니다)")) return;
    const r = await act("vision_set_ref");
    if (r.ok) { VIS.st = r; VIS.refImg = ""; visSetView("ref"); visSteps(); visRefs(); }
  };
  $("#visAddRef").onclick = async () => {
    if (!confirm("지금 화면을 추가 기준 사진으로 저장할까요?\n(예: 색이 다른 정상 부품. 부품마다 기준 사진이나 추가 기준 사진 중 하나와 맞으면 정상)\n부품 네모는 기준 사진 것을 그대로 씁니다.")) return;
    const r = await act("vision_add_ref");
    if (r.ok) { VIS.st = r; visCounts(r.counts); visRefs(); }
  };
  $("#visPickRef").onclick = async () => {
    const r = await act("vision_pick_ref");
    if (r.ok) { VIS.st = r; VIS.refImg = ""; visSetView("ref"); visRefs(); }
  };
  const clear = async (kind, q) => {
    if (!confirm(q)) return;
    const r = await act("vision_clear", kind);
    if (!r.ok) { await visState(); return; }
    VIS.st = r; VIS.refImg = ""; visCounts(r.counts); visRefs();
    if (kind === "ref") visSetView(VIS.view);
  };
  $("#visClearRef").onclick = () => clear("ref", "기준 사진을 전부 지울까요? (지금 기준 + 이전 기준 + 추가 기준)\n새 기준 사진을 저장할 때까지 카메라 판정은 '판정 불가'가 됩니다.\n부품 네모는 남고, 지운 사진은 휴지통에서 되살릴 수 있습니다.");
  $("#visClearSamples").onclick = () => clear("samples", "저장된 정상 / NG / 판정불가 사진을 전부 지울까요?\n기준 사진은 그대로이고, 지운 사진은 휴지통에서 되살릴 수 있습니다.");
  $("#visJudge").onclick = async () => {
    if (VIS.judging) return;
    VIS.judging = true; $("#visJudge").disabled = true;
    try {
      const r = await call("vision_judge");
      if (r.ok) { visResult(r.result); visSetView("live"); } else toast(r.msg, "err");
      await visState();
    } finally { VIS.judging = false; $("#visJudge").disabled = false; }
  };
  const yloop = async () => { const r = await visYolo(); if (r && r.training && S.tab === "vision") setTimeout(yloop, 3000); };
  $("#visYoloRefresh").onclick = yloop;
  $("#visMethod").onchange = async () => { const r = await act("vision_save", { method: $("#visMethod").value }); if (r.ok) VIS.st = r; };
  $("#visBase").onchange = async () => { const r = await act("vision_save", { yolo_base: $("#visBase").value }); if (r.ok) VIS.st = r; };
  $("#visTrain").onclick = async () => {
    if (!confirm("학습을 시작할까요? CPU 를 많이 써서 몇십 분 걸릴 수 있습니다 (우선순위는 낮게 돌림).")) return;
    const r = await act("vision_train", Number($("#visEpochs").value), $("#visReviewed").checked);
    if (r.ok) yloop();
  };
  $("#visTrainStop").onclick = async () => { await act("vision_train_stop"); yloop(); };
  $("#visSave").onclick = async () => {
    const d = { autostart: $("#visAuto").checked, index: Number($("#visIndex").value) };
    [d.width, d.height] = $("#visRes").value.split("x").map(Number);
    VIS_LIM.forEach(([k]) => d[k] = Number($(`#visL_${k}`).value));
    const r = await act("vision_save", d);
    if (r.ok) { VIS.st = r; visFillForm(); }
  };
  const cv = $("#visCv");
  const clamp = v => Math.min(1, Math.max(0, v));
  const pos = e => { const b = cv.getBoundingClientRect(); return [clamp((e.clientX - b.left) / b.width), clamp((e.clientY - b.top) / b.height)]; };
  cv.onpointerdown = e => {
    if (!$("#visImg").getAttribute("src")) return;
    cv.setPointerCapture(e.pointerId);
    const p = pos(e); VIS.drag = { a: p, b: p };
  };
  cv.onpointermove = e => { if (VIS.drag) { VIS.drag.b = pos(e); visDraw(); } };
  cv.onpointercancel = () => { VIS.drag = null; visDraw(); };
  cv.onpointerup = () => {
    if (!VIS.drag) return;
    const { a, b } = VIS.drag; VIS.drag = null;
    const rect = [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1])];
    if (VIS.zoomPick) { if (rect[2] >= 0.05 && rect[3] >= 0.05) VIS.setZoom(rect); else { toast("너무 작습니다 - 더 크게 끄세요", "err"); visDraw(); } return; }
    if (rect[2] >= 0.01 && rect[3] >= 0.01) visSaveRois([...VIS.rois, { name: `부품${VIS.rois.length + 1}`, rect }]);
    else visDraw();
  };
  window.addEventListener("resize", () => { if (S.tab === "vision") visDraw(); });
  $("#visImg").onload = () => {                   // 세로로 긴 확대 화면이 너무 커지지 않게 폭을 줄임
    const im = $("#visImg"), k = im.naturalWidth / Math.max(1, im.naturalHeight);
    $(".vis-stage").style.maxWidth = Math.max(320, Math.round(window.innerHeight * 0.7 * k)) + "px";
    visDraw();
  };
}

async function visOpen() {
  const id = ++VIS.loop;                                   // 탭을 다시 열면 이전 반복은 멈춤
  VIS.resKey = "";
  VIS.refsKey = "";
  await visState(); visFillForm(); visAdj(); visRoiTable(); visProps(); visYolo();
  let n = 0;
  while (id === VIS.loop && S.tab === "vision") {
    if (VIS.view === "live") await visFrame();
    visSteps();
    if (++n % 10 === 0) await visState();                  // CHECK 1 자동 판정 결과도 여기서 갱신
    await new Promise(ok => setTimeout(ok, 120));
  }
}
async function visState() {
  const r = await call("vision_state");
  if (!r.ok) return;
  VIS.st = r;
  const editing = document.activeElement && document.activeElement.closest("#visRois");
  if (!VIS.drag && !editing && JSON.stringify(VIS.rois) !== JSON.stringify(r.cfg.rois)) { VIS.rois = r.cfg.rois; visRoiTable(); visDraw(); }
  $("#visPower").textContent = r.running ? "카메라 끄기" : "카메라 켜기";
  visCounts(r.counts);
  if (r.last) visResult(r.last);
  visSteps();
  if (VIS.refsKey !== `${r.has_ref}|${r.alt_refs}`) visRefs();
}
// 카메라 아래 기준 사진 줄 (기준 + 다른 색). 누르면 크게
async function visRefs() {
  const r = await call("vision_refs");
  if (!r.ok) return;
  VIS.refsKey = `${VIS.st && VIS.st.has_ref}|${VIS.st && VIS.st.alt_refs}`;
  $("#visRefs").innerHTML = r.refs.length ? r.refs.map(x => `<figure data-ref="${esc(x.id)}" title="${esc(x.label)} 크게 보기"><img src="data:image/jpeg;base64,${x.img}" alt=""><figcaption>${esc(x.label)}</figcaption></figure>`).join("")
    : `<span class="small dim">아직 없습니다 - 오른쪽 2번에서 기준 사진을 저장하세요</span>`;
  $$("#visRefs [data-ref]").forEach(f => f.onclick = async () => {
    const q = await call("vision_ref_view", f.dataset.ref);
    if (!q.ok || !q.img) { toast(q.msg || "사진이 없습니다", "err"); return; }
    $("#visBigT").textContent = f.querySelector("figcaption").textContent;
    $("#visBigImg").src = "data:image/jpeg;base64," + q.img;
    $("#visBig").hidden = false;
  });
}
// 검사 준비 단계: 다 된 것 ✓, 지금 할 단계만 강조, 맨 위에 '지금 할 일' 한 줄
function visSteps() {
  const st = VIS.st; if (!st) return;
  const last = st.last, rois = VIS.rois || [], alt = st.alt_refs || 0;
  const done = { cam: !!st.running, ref: !!st.has_ref, roi: rois.length > 0, alt: alt > 0, judge: !!(last && last.result === 1 && last.source === "시험") };
  const order = ["cam", "ref", "roi", "judge"];             // 4(다른 색)는 고를 때만
  const cur = order.find(k => !done[k]) || "";
  const now = {
    cam: "<b>지금 할 일:</b> [카메라 켜기]를 누르세요.",
    ref: "<b>지금 할 일:</b> 정상 제품을 판정 자리에 놓고 <b>[지금 화면을 기준 사진으로 저장]</b>을 누르세요.",
    roi: "<b>지금 할 일:</b> 왼쪽 화면 위를 마우스로 끌어 <b>부품마다 네모</b>를 그리세요.",
    judge: "<b>지금 할 일:</b> <b>[시험 판정]</b>을 눌러 PASS 가 나오는지 보세요." + (last && last.source === "시험" && last.result !== 1 ? ` 마지막 시험: ${esc(last.text)} - ${esc(last.msg)}` : ""),
    "": `<b>준비 끝.</b> 실제 검사 때 카메라가 판정합니다.${alt ? ` (다른 색 기준 ${alt}장)` : " 색이 다른 부품이 있으면 4번만 더 하세요."}`,
  }[cur];
  const state = {
    cam: done.cam ? "켜짐" : "꺼짐", ref: done.ref ? "저장됨" : "없음", roi: done.roi ? `${rois.length}개` : "없음",
    alt: alt ? `${alt}장` : "선택", judge: done.judge ? "PASS 확인" : last && last.source === "시험" ? esc(last.text) : "아직",
  };
  const key = JSON.stringify([cur, state, now]);
  if (VIS.stepKey === key) return;
  VIS.stepKey = key;
  $("#visNow").innerHTML = now;
  $("#visNow").classList.toggle("done", !cur);
  $$(".vis-step").forEach(el => {
    const k = el.dataset.step;
    el.classList.toggle("done", done[k]);
    el.classList.toggle("cur", k === cur);
    el.querySelector(".vs-state").innerHTML = k === cur ? "지금 할 차례" : state[k];
  });
  $("#visStepCam").textContent = st.running ? "카메라 끄기" : "카메라 켜기";
}
function visCounts(c) { const a = (VIS.st && VIS.st.alt_refs) || 0; $("#visCounts").textContent = `저장된 사진: 정상 ${c.normal} · NG ${c.ng} · 판정불가 ${c.undecidable}` + (a ? ` · 추가 기준 ${a}장` : ""); }

async function visFrame() {
  const r = await call("vision_frame");
  if (VIS.view !== "live" || !r.ok) return;
  const st = VIS.st || {};
  if (r.img) {
    $("#visImg").src = "data:image/jpeg;base64," + r.img;
    $("#visMsg").textContent = "";
    const zm = r.view && r.size && r.view[0] < r.size[0] ? ` · 확대 ${r.view.join("x")} (원본 그대로)` : "";
    $("#visInfo").textContent = `${r.size ? r.size.join("x") : ""}${zm} · 초당 ${r.fps}장 · 밝기 ${r.bright} · 하얗게 날아간 곳 ${r.sat_pct}% · 초점값 ${r.focus} (클수록 선명)`;
  } else {
    $("#visImg").removeAttribute("src");
    $("#visInfo").textContent = "";
    $("#visMsg").textContent = st.have_cv === false ? "opencv 가 없습니다 (pip install opencv-python)" : st.running ? (r.error || "카메라 켜는 중…") : "카메라가 꺼져 있습니다";
    visDraw();
  }
}
async function visSetView(v) {
  VIS.view = v;
  $$("#visView button").forEach(b => b.classList.toggle("on", b.dataset.v === v));
  if (v !== "ref") return;
  if (!VIS.refImg) VIS.refImg = (await call("vision_ref")).img || "";
  if (VIS.view !== "ref") return;
  $("#visInfo").textContent = "";
  if (VIS.refImg) { $("#visImg").src = "data:image/jpeg;base64," + VIS.refImg; $("#visMsg").textContent = ""; }
  else { $("#visImg").removeAttribute("src"); $("#visMsg").textContent = "기준 사진이 아직 없습니다"; visDraw(); }
}

function visDraw() {
  const cv = $("#visCv"), b = cv.getBoundingClientRect(), g = cv.getContext("2d");
  const w = Math.round(b.width), h = Math.round(b.height);
  if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
  g.clearRect(0, 0, w, h);
  if (!$("#visImg").getAttribute("src")) return;
  const last = (VIS.view === "live" && VIS.st && VIS.st.last && VIS.st.last.parts) || [];
  g.lineWidth = 2; g.font = "13px 'Malgun Gothic',sans-serif";
  VIS.rois.forEach((r, i) => {
    const p = last.find(x => x.name === r.name);
    const col = !p ? "#3fa7ff" : p.ok ? "#33c27a" : "#f0514a";
    const [x, y, rw, rh] = [r.rect[0] * w, r.rect[1] * h, r.rect[2] * w, r.rect[3] * h];
    g.strokeStyle = col; g.strokeRect(x, y, rw, rh);
    const t = `${i + 1} ${r.name}`;
    g.fillStyle = "rgba(0,0,0,.65)"; g.fillRect(x, y, g.measureText(t).width + 8, 18);
    g.fillStyle = col; g.fillText(t, x + 4, y + 14);
  });
  if (VIS.drag) {
    const { a, b: c } = VIS.drag;
    g.strokeStyle = VIS.zoomPick ? "#e040fb" : "#f0a020"; g.setLineDash([5, 4]);
    g.strokeRect(a[0] * w, a[1] * h, (c[0] - a[0]) * w, (c[1] - a[1]) * h);
    g.setLineDash([]);
  }
}
async function visSaveRois(rois) {
  const r = await call("vision_save", { rois });
  if (!r.ok) { toast(r.msg, "err"); visDraw(); return; }
  VIS.st = r; VIS.rois = r.cfg.rois; visRoiTable(); visDraw();
}
function visRoiTable() {
  $("#visRois").innerHTML = VIS.rois.length ? VIS.rois.map((r, i) =>
    `<tr><td>${i + 1}</td><td><input data-rn="${i}" value="${esc(r.name)}" maxlength="30"></td><td><select data-rt="${i}" title="이 부품을 얼마나 까다롭게 볼지">${VIS_TOL.map(([k, t]) => `<option value="${k}" ${k === (r.tol || "mid") ? "selected" : ""}>${t}</option>`).join("")}</select></td><td><button class="btn" data-rd="${i}">삭제</button></td></tr>`).join("")
    : `<tr><td class="dim">아직 네모가 없습니다</td></tr>`;
  visSteps();
  $$("#visRois [data-rn]").forEach(x => x.onchange = () => visSaveRois(VIS.rois.map((r, i) => i === Number(x.dataset.rn) ? { ...r, name: x.value } : r)));
  $$("#visRois [data-rt]").forEach(x => x.onchange = () => visSaveRois(VIS.rois.map((r, i) => i === Number(x.dataset.rt) ? { ...r, tol: x.value } : r)));
  $$("#visRois [data-rd]").forEach(x => x.onclick = () => visSaveRois(VIS.rois.filter((_, i) => i !== Number(x.dataset.rd))));
}
const VIS_LBL = [["ok", "정상"], ["missing", "빠짐"], ["shifted", "틀어짐"]];
function visResult(r) {
  const key = `${r.sample || ""}|${r.time}|${r.source}`;
  if (VIS.resKey === key) return;                       // 같은 결과면 다시 그리지 않음 (라벨 고르는 중 덮지 않게)
  VIS.resKey = key;
  const lab = r.labels || [];
  const rows = (r.parts || []).map((p, i) => `<tr><td>${esc(p.name)}</td><td style="color:var(--${p.ok ? "ok" : "err"})">${p.ok ? "정상" : esc(p.why)}</td><td>${p.diff_pct}${p.diff_pct === "-" ? "" : "%"}</td><td>${p.score ?? "-"}</td><td>${p.dx}, ${p.dy}</td>` +
    (r.sample ? `<td><select data-lb="${i}">${VIS_LBL.map(([k, t]) => `<option value="${k}" ${k === lab[i] ? "selected" : ""}>${t}</option>`).join("")}</select></td>` : "") + `</tr>`).join("");
  $("#visResult").innerHTML = `<div class="vis-res r${r.result}"><b>${esc(r.text)}</b> <span class="small dim">${esc(r.time)} · ${esc(r.source)}${r.opencv ? " · OpenCV " + esc(r.opencv) : ""}</span><div>${esc(r.msg)}</div>` +
    (rows ? `<table class="list"><tr><th>부품</th><th>결과</th><th>다른 면적</th><th>모양 일치</th><th>위치 차이</th>${r.sample ? "<th>학습 라벨</th>" : ""}</tr>${rows}</table>` : "") +
    (r.sample && rows ? `<div class="row small"><span class="dim" id="visLblMsg">${r.reviewed ? "라벨 확인함" : "라벨은 판정 결과로 미리 채움 - 틀리면 고르세요"}</span><div class="spacer"></div><button class="btn" id="visLblOk">라벨 맞음</button></div>` : "") + `</div>`;
  $$("#visResult [data-lb]").forEach(x => x.onchange = async () => {
    const q = await call("vision_label", r.sample, Number(x.dataset.lb), x.value);
    if (!q.ok) { toast(q.msg, "err"); return; }
    $("#visLblMsg").textContent = "라벨 고침 · 확인함";
  });
  const ok = $("#visLblOk");
  if (ok) ok.onclick = async () => { const q = await call("vision_label_ok", r.sample); if (q.ok) $("#visLblMsg").textContent = "라벨 확인함"; else toast(q.msg, "err"); };
}
async function visYolo() {
  const r = await call("vision_yolo_state");
  if (!r.ok) return;
  const c = VIS.st && VIS.st.cfg;
  if (c) {
    $("#visMethod").value = c.method;
    $("#visBase").innerHTML = r.bases.map(b => `<option ${b === c.yolo_base ? "selected" : ""}>${b}</option>`).join("");
  }
  const s = r.stats, ko = { ok: "정상", missing: "빠짐", shifted: "틀어짐" };
  const cls = Object.entries(s.classes).map(([k, n]) => { const [i, st] = k.split("_"); const nm = (c && c.rois[i - 1] || {}).name || i; return `${esc(nm)} ${ko[st]} <b>${n}</b>`; }).join(" · ");
  const m = r.model;
  $("#visYolo").innerHTML = `<p>모은 사진 ${s.total}장 · 학습에 쓸 수 있는 사진 ${s.usable}장 (확인 ${s.reviewed}장)</p><p>${cls || "부품 네모가 없습니다"}</p>` +
    `<p>${m ? `모델: ${esc(m.base || "")} · ${esc(m.trained)} 학습 · 사진 ${m.images}장 · mAP50 ${m.map50}` : esc(r.model_error)}</p>` +
    (r.env_ok ? "" : `<p class="dim">학습 환경이 없습니다 (${esc(r.env)})</p>`) + (r.training ? `<p><b>학습 중…</b></p>` : "");
  $("#visTrainLog").textContent = r.log || "";
  return r;
}
function visFillForm() {
  const c = VIS.st && VIS.st.cfg; if (!c) return;
  $("#visCam").innerHTML = `<label>해상도<select id="visRes">${VIS.st.resolutions.map(([w, h]) => `<option value="${w}x${h}" ${w === c.width ? "selected" : ""}>${w} x ${h}</option>`).join("")}</select></label>
    <label title="${esc(c.cam_name || "")}">카메라 번호<input type="number" id="visIndex" min="0" max="9" value="${c.index}"></label>
    <label class="chk"><input type="checkbox" id="visAuto" ${c.autostart ? "checked" : ""}>Studio 켤 때 카메라도 켜기</label>` +
    (c.cam_name ? `<p class="note">장치: ${esc(c.cam_name)} · PC를 다시 켜 번호가 바뀌어도 이 이름으로 찾아 엽니다</p>` : "");
  $("#visLim").innerHTML = VIS_LIM.map(([k, t, s]) => `<label>${t}<input type="number" id="visL_${k}" step="${s}" value="${c[k]}"></label>`).join("");
}
function visAdj() {
  const c = VIS.st && VIS.st.cfg; if (!c) return;
  $("#visAdj").innerHTML = VIS_ADJ.map(([k, t, lo, hi, s]) => `<div class="vis-prop"><span>${t}</span><input type="range" data-va="${k}" min="${lo}" max="${hi}" step="${s}" value="${c[k]}"><span class="mono">${c[k]}</span></div>`).join("") +
    `<button class="btn" id="visAdjReset">보정 없애기</button>`;
  const save = async d => {
    const r = await call("vision_save", d);
    if (!r.ok) { toast(r.msg, "err"); return; }
    VIS.st = r; VIS.refImg = "";
    if (VIS.view === "ref") visSetView("ref");
  };
  $$("#visAdj [data-va]").forEach(x => {
    x.oninput = () => x.nextElementSibling.textContent = x.value;
    x.onchange = () => save({ [x.dataset.va]: Number(x.value) });
  });
  $("#visAdjReset").onclick = async () => { await save(Object.fromEntries(VIS_ADJ.map(a => [a[0], a[5]]))); visAdj(); };
}
async function visProps() {
  const r = VIS.st && VIS.st.running ? await call("vision_props") : { ok: true, props: {} };
  const p = (r.ok && r.props) || {};
  if (!Object.keys(p).length) { $("#visProps").innerHTML = `<p class="note">카메라를 켜면 노출·초점 등을 조절할 수 있는지 보여 줍니다.</p>`; return; }
  $("#visProps").innerHTML = VIS_PROPS.filter(x => p[x[0]]).map(([k, t, lo, hi]) => `<div class="vis-prop ${p[k].ok ? "" : "off"}"><span>${t}</span>` +
    (p[k].ok ? `<input type="range" data-vp="${k}" min="${lo}" max="${hi}" value="${p[k].value}"><span class="mono">${p[k].value}</span>` : `<span>이 카메라는 조절 안 됨</span><span></span>`) + `</div>`).join("") +
    `<p class="note">지금 카메라는 노출·초점을 프로그램에서 바꿀 수 없고, 밝기·대비 등은 값을 받아도 화면이 변하지 않았습니다 (2026-12-09 확인). 초점은 렌즈를 돌려 초점값이 가장 커지게, 밝기는 조명으로 맞추세요.</p>`;
  $$("#visProps [data-vp]").forEach(x => x.onchange = async () => {
    const q = await call("vision_set_prop", x.dataset.vp, Number(x.value));
    if (q.ok) x.nextElementSibling.textContent = q.value; else toast(q.msg, "err");
  });
}
