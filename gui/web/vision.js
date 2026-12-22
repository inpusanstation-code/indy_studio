/* 비전 탭: 카메라 화면 · 사진 저장 · 부품 네모 · 시험 판정 (app.js 의 call/act/toast/esc 사용) */
"use strict";
const VIS = { st: null, view: "live", rois: [], drag: null, loop: 0, refImg: "", judging: false, zoomPick: false };
const VIS_PROPS = [["exposure", "노출", -13, 0], ["focus", "초점", 0, 255], ["brightness", "밝기", 0, 255], ["contrast", "대비", 0, 255],
  ["saturation", "색 진하기", 0, 255], ["gain", "게인", 0, 255], ["sharpness", "선명도", 0, 255]];
const VIS_ADJ = [["adj_dark", "밝은 곳 어둡게", 0.3, 5, 0.1, 1], ["adj_bright", "전체 밝기", -100, 100, 1, 0], ["adj_contrast", "대비", 0.3, 3, 0.05, 1]];
const VIS_TOL = [["loose", "느슨"], ["mid", "보통"], ["strict", "엄격"]];
const VIS_LIM = [["max_diff_pct", "달라져도 되는 면적 (%)", 1], ["pixel_diff", "다르다고 볼 밝기·색 차이", 1], ["max_shift_px", "허용 위치 차이 (픽셀)", 1],
  ["search_px", "위치 찾는 범위 (픽셀)", 1], ["min_match", "모양 일치 최소값 (0.6~1)", 0.05], ["settle_s", "찍기 전 기다림 (초)", 0.1],
  ["still_s", "멈춘 걸로 볼 시간 (초)", 0.1], ["still_timeout_s", "멈춤 최대 기다림 (초, 0=확인 안 함)", 0.5], ["still_pct", "움직임으로 볼 화면 변화 (%)", 0.1],
  ["align_max_px", "카메라가 이보다 많이 움직이면 판정 불가 (픽셀)", 5], ["anchor_px", "탱크(기준 부품) 찾는 범위 (픽셀)", 5]];

const VG_NUM = ["guide_max_mm", "guide_max_deg", "guide_tol_mm", "guide_tol_deg", "guide_iters", "guide_vel", "guide_search_px", "guide_rot_deg", "guide_settle_s", "guide_meas_mm", "guide_down_vel"];
function visGuideFill() {
  const st = VIS.st || {}, c = st.cfg || {}, work = st.cam === "work";
  $("#visGuide").hidden = !work;
  $("#visGpBox").hidden = !work;
  if (VIS.camShown !== st.cam) { VIS.camShown = st.cam; visTab(work ? "guide" : (VIS.tab === "guide" ? "insp" : VIS.tab || "insp")); }
  $("#visGuide").parentElement.classList.toggle("vis-work", work);     // 작업 자리 카메라: 검사·학습 단계는 숨김
  if (!work) return;
  const rois = c.rois || [], rr = n => (rois.find(r => r.name === n) || {}).rect;
  const pr = rr(c.guide_part), hr = rr(c.guide_hole);
  const inside = !!(pr && hr);     // 진입 높이에서는 부품이 홈과 떨어져 보이므로 (비스듬한 카메라) 감쌀 필요 없음
  const big = inside && hr[2] * hr[3] >= 0.8 * pr[2] * pr[3];
  const gl = st.guide_last, pts = (typeof PJ !== "undefined" && PJ.d && (PJ.d.points || {})[S.rid]) || [];
  const onPts = pts.filter(p => p.vision_guide).map(p => p.name);
  const done = { pose: !!st.has_ref, ref: !!st.has_ref, part: !!pr, hole: !!(hr && inside),
    meas: !!(gl && gl.ok && Math.abs(gl.ex) < 4 && Math.abs(gl.ey) < 4 && Math.abs(gl.eth) < 2), cal: !!c.guide_cal, on: onPts.length > 0 };
  let now = null;
  $$("#visGuide [data-vg]").forEach(el => { const k = el.dataset.vg; el.classList.toggle("done", done[k]); if (!done[k] && !now) now = k; });
  $$("#visGuide [data-vg]").forEach(el => el.classList.toggle("now", el.dataset.vg === now));
  $("#vgRefSt").innerHTML = st.has_ref ? `<span class='dim'>정답 사진 <b>${1 + (st.alt_refs || 0)}장</b> · 왼쪽 '정답(기준) 사진'에서 보고 뺌</span>` : "";
  $("#vgPartSt").innerHTML = pr ? "<span class='dim'>그려짐 (다시 누르면 새로 그림)</span>" : "";
  $("#vgHoleSt").innerHTML = !hr ? "" : !inside ? "<span style='color:var(--err)'>홈 네모가 부품 네모를 다 감싸야 합니다 - 더 크게 다시 그리세요</span>"
    : big ? "<span class='dim'>그려짐</span>" : "<span style='color:var(--warn)'>조금 작습니다 - 홈 테두리가 넉넉히 들어가게 더 크게 그리면 더 잘 찾습니다</span>";
  if (VIS.vgPick) $(VIS.vgPick === "part" ? "#vgPartSt" : "#vgHoleSt").innerHTML = "<b style='color:var(--acc)'>← 왼쪽 화면에서 끌어서 그리세요</b>";
  const sel = $("#vgPt");
  if (document.activeElement !== sel) {
    const cur = sel.value || onPts[0] || (pts.find(p => p.name === "TANK_INSERT") || {}).name || "";
    sel.innerHTML = pts.map(p => `<option ${p.name === cur ? "selected" : ""}>${esc(p.name)}</option>`).join("");
  }
  if (document.activeElement !== $("#vgAlign")) $("#vgAlign").checked = !!c.align;
  $("#vgAlignPick").classList.toggle("on", !!VIS.alignPick);
  if (!$("#vgAlignMsg").dataset.keep) { const n = (c.align_rects || []).length;
    $("#vgAlignMsg").innerHTML = !c.align ? "<span class='dim'>꺼짐 (카메라가 움직이면 다시 찍어야 함)</span>"
      : n ? `<span class='dim'>컨베이어 기준 ${n}곳으로 맞춤</span>` + (gl && gl.align ? ` · 마지막 재기: ${gl.align.ok ? `카메라 ${gl.align.dx >= 0 ? "+" : ""}${gl.align.dx}, ${gl.align.dy >= 0 ? "+" : ""}${gl.align.dy}픽셀 ${gl.align.deg}° 맞춤` : "<span style='color:var(--warn)'>못 맞춤 (그대로 잼)</span>"}` : "")
      : "<span style='color:var(--warn)'>컨베이어 기준 없음 → 배경 전체로 맞춤 (로봇·케이블이 섞이면 덜 정확) - [컨베이어 기준 그리기]</span>"; }
  $("#vgPtSt").innerHTML = onPts.length ? `켜짐: <b>${onPts.map(esc).join(", ")}</b>` : "<span class='dim'>켜진 점 없음 (보정 안 함)</span>";
  const names = (c.rois || []).map(r => r.name);
  const opts = v => `<option value="">고르기</option>` + names.map(n => `<option ${n === v ? "selected" : ""}>${esc(n)}</option>`).join("");
  if (document.activeElement !== $("#vgPart")) $("#vgPart").innerHTML = opts(c.guide_part);
  if (document.activeElement !== $("#vgHole")) $("#vgHole").innerHTML = opts(c.guide_hole);
  VG_NUM.forEach(k => { const el = $(`#vg_${k}`); if (el && document.activeElement !== el) el.value = c[k]; });
  $("#vg_guide_rot_on").checked = c.guide_rot_on !== false;
  $("#vg_guide_rot3").checked = c.guide_rot3 !== false;
  if ($("#vg_guide_method") && document.activeElement !== $("#vg_guide_method")) $("#vg_guide_method").value = c.guide_method || "tpl";
  const cal = c.guide_cal;
  $("#vgCalMsg").innerHTML = cal ? `됨: <b>${cal.px_per_mm || "?"} 픽셀/mm</b>, 회전 비 ${cal.kth} · ${esc((cal.at || "").replace("T", " "))} ${esc(cal.rid || "")}`
    : `<span class="dim">아직 안 함</span>`;
}
function visGuideMsg(m) {
  if (!m) return;
  $("#vgMsg").innerHTML = !m.ok ? `<span style="color:var(--err)">${esc(m.time || "")} 못 잼: ${esc(m.why || "")}</span><br><span class="dim">왼쪽 화면에 로봇이 든 부품과 홈이 정답 사진처럼 같이 보이는지 확인하세요 (로봇이 1번 자리에 없으면 못 찾습니다)</span>` :
    `${esc(m.time || "")} 화면 차이 <b>${m.ex > 0 ? "+" : ""}${m.ex}, ${m.ey > 0 ? "+" : ""}${m.ey} 픽셀, ${m.eth > 0 ? "+" : ""}${m.eth}°</b>` +
    ` (일치 부품 ${m.part.score} · 홈 ${m.hole.score}${m.ref ? ` · ${esc(m.ref)}와 비교` : ""})` +
    (m.dx_mm !== undefined ? `<br>→ 로봇 보정: <b>X ${m.dx_mm > 0 ? "+" : ""}${m.dx_mm}, Y ${m.dy_mm > 0 ? "+" : ""}${m.dy_mm} mm, 회전 ${m.dth_deg > 0 ? "+" : ""}${m.dth_deg}°</b>` : "<br><span class='dim'>캘리브레이션 뒤에 mm·° 로 나옵니다</span>");
}
// 오른쪽 탭: 놓는 위치 보정(작업 자리 카메라만) | 검사 | AI 학습 | 카메라 설정
const VT_OF = { cam: "insp", ref: "insp", roi: "insp", alt: "insp", judge: "insp", collect: "train", train: "train", yolo: "train" };
function visTabMark() {
  const pn = $("#visGuide").parentElement;
  [...pn.children].forEach(el => {
    if (el.dataset.vtab) return;
    if (el.id === "visGuide") el.dataset.vtab = "guide";
    else if (el.id === "visTabs") return;
    else if (el.classList.contains("vis-step")) el.dataset.vtab = VT_OF[el.dataset.step] || "insp";
    else if (el.classList.contains("vis-stage-h")) el.dataset.vtab = /B\./.test(el.textContent) ? "train" : "insp";
    else el.dataset.vtab = "insp";
  });
}
function visTab(t) {
  const work = VIS.st && VIS.st.cam === "work";
  if (t === "guide" && !work) t = "insp";
  VIS.tab = t;
  $("#visTabs [data-vt=guide]").hidden = !work;
  $$("#visTabs [data-vt]").forEach(b => b.classList.toggle("on", b.dataset.vt === t));
  $$("[data-vtab]").forEach(el => el.classList.toggle("vt-off", el.dataset.vtab !== t));
}
function buildVision() {
  visTabMark();
  $$("#visTabs [data-vt]").forEach(b => b.onclick = () => visTab(b.dataset.vt));
  const vgDel = async k => {
    const c = VIS.st.cfg || {}, nm = k === "part" ? c.guide_part : c.guide_hole;
    if (!nm || !confirm(`보정용 ${k === "part" ? "부품" : "홈"} 네모 '${nm}' 를 지울까요?`)) return;
    await visSaveRois((VIS.rois || []).filter(r => r.name !== nm));
    await visState();
  };
  $("#vgDelPart").onclick = () => vgDel("part");
  $("#vgDelHole").onclick = () => vgDel("hole");
  $("#vgGoPt").onclick = () => {                     // 교시점 표의 [▶ 안전 이동]과 같은 경로 (경유점·속도 그대로), 마지막 하강만 뺌
    const pts = (PJ.d && (PJ.d.points || {})[S.rid]) || [], n = $("#vgPt").value || "TANK_INSERT", x = pts.find(p => p.name === n);
    if (!x) return toast(`${S.rid} 에 ${n} 교시점이 없습니다`, "err");
    const up = x.approach ?? PJ.d.approach_mm ?? 30, via = x.via === true ? "@home" : (x.via || "");
    const gp = $("#vgGoPick").checked;
    if (gp && !confirm(`${S.rid}: SLIDE_END_PICK 으로 안전 이동 → 슬라이드 파워팩 흡착 → ${n} 진입 지점 (속도 60%) → 재는 높이까지 내려가 멈춤 (넣지 않음).\n\n슬라이드 끝에 파워팩이 있는지, 주변을 확인하세요.`)) return;
    if (!gp && !confirm(`${S.rid} ${x.name} 안전 이동 (재는 자리까지만): 올라감 →${via ? ` 경유점(${via === "@home" ? "HOME 경유점" : via}) →` : ""} ${x.approach_dir === "tool_z" ? "툴 방향 " : ""}${up} mm 진입 지점까지 관절 이동 → 멈춤 (내려가지 않음).\n부품을 흡착한 채인지, 주변을 확인하세요.`)) return;
    vgRunAuto(n, $("#vgGoPick").checked, false, false, true);
  };
  $("#vgAuto").onclick = async () => {
    const n = $("#vgPt").value || "TANK_INSERT";
    if (!VIS.st.has_ref) return toast("정답 사진이 없습니다. 먼저 2번으로 정답 사진을 찍으세요", "err");
    const pick = $("#vgAutoPick").checked, put = $("#vgAutoPut").checked, aref = $("#vgAutoRef").checked;
    if (!confirm(`${S.rid} 자동 설정:\n1) ` + (pick ? `SLIDE_END_PICK 으로 안전 이동 → 슬라이드 파워팩 흡착 → ${n} 진입 지점 (속도 60%) → 홈 위 재는 높이까지 천천히` : `${n} 진입 지점으로 안전 이동 (내려가지 않음)`) + `\n2) 재기` + (aref ? " (정답 사진이 안 맞으면 지금 자리로 새로 잡음)" : "") + `\n3) 캘리브레이션 (X·Y 몇 mm 느리게 움직였다 제자리)\n4) 다시 재기` + (pick && put ? `\n5) 다시 재서 맞춘 뒤 탱크에 넣고 (넣는 마지막 직선은 30%) 진입 지점으로 올라옴` : "") +
      `\n\n` + (pick ? "슬라이드 끝에 파워팩이 있는지" : "부품을 흡착한 채인지") + `, 주변에 부딪힐 것이 없는지 확인하고 지켜보세요. 진행할까요?`)) return;
    vgRunAuto(n, pick, put, aref, false);
  };
  async function vgRunAuto(n, pick, put, aref, only) {
    const r = await act("vision_guide_auto", S.rid, n, pick, put, aref, only);
    if (!r.ok) return;
    $("#vgAutoStop").hidden = false; $("#vgAuto").disabled = true; $("#vgAutoLog").hidden = false;
    let st;
    do {
      await new Promise(ok => setTimeout(ok, 500));
      st = await call("vision_guide_auto_state");
      $("#vgAutoLog").textContent = (st.lines || []).map(x => /^\s|✕/.test(x) ? x : "· " + x).join("\n");
    } while (st && st.running);
    $("#vgAutoStop").hidden = true; $("#vgAuto").disabled = false;
    await visState(); visGuideFill(); visDraw();
    if (st.ok) toast(only ? "재는 자리에 도착" : "자동 설정 끝", "ok");
    else if (st.why) toast("자동 설정 멈춤: " + st.why, "err");
    if (!st.ok && st.held && !st.need_ref) {
      if (confirm(`자동 설정이 멈췄습니다.\n${st.why || ""}\n\n로봇이 부품을 흡착한 채 멈춰 있습니다.\n[확인] 부품을 슬라이드 끝(SLIDE_END_PICK)에 다시 내려놓기 (위로 → 경유점 → 슬라이드, 내려놓는 직선은 30%)\n[취소] 그 자리에 그대로 두기 (네모를 고치고 다시 하려면)\n\n슬라이드 끝이 비어 있는지 확인하세요.`))
        act("vision_guide_return", S.rid, n);
      return;
    }
    else if (st.need_ref && confirm("정답 사진과 잘 안 맞습니다.\n로봇이 지금 제대로 된 자리(홈에 딱 맞게 들어갈 자리)에 있고 부품을 바로 물고 있다면,\n지금 화면을 이 색의 정답 사진으로 추가할까요?\n(추가한 뒤 [자동 설정]을 다시 누르세요)")) {
      const a = await act("vision_add_ref"); if (a.ok) { VIS.st = { ...VIS.st, ...a }; visRefs(); visGuideFill(); }
    }
  };
  $("#vgAutoStop").onclick = () => act("vision_guide_auto_stop", S.rid);
  $("#vgAlign").onchange = async () => { const r = await act("vision_save", { align: $("#vgAlign").checked }); if (r.ok) { VIS.st = { ...r, cam: "work" }; visGuideFill(); } };
  $("#vgAlignPick").onclick = () => { $("#visAlignPick").click(); $("#vgAlignPick").classList.toggle("on", !!VIS.alignPick); };
  $("#vgAlignClear").onclick = () => { if (confirm("컨베이어 기준 네모를 지울까요?")) $("#visAlignClear").click(); };
  $("#vgDrift").onclick = async () => { await $("#visDrift").onclick(); const e = $("#vgAlignMsg"); e.innerHTML = $("#visDriftMsg").innerHTML; e.dataset.keep = 1; setTimeout(() => delete e.dataset.keep, 20000); };
  $("#vgRef").onclick = () => {                      // 이미 정답 사진이 있으면 덮어쓰지 않고 다른 색으로 추가
    if (VIS.st.has_ref) return $("#vgRefAlt").click();
    $("#visSetRef").click();
  };
  $("#vgTeach").onclick = async () => {
    const h = Number((VIS.st.cfg || {}).guide_meas_mm) || 100, n = ($("#vgPt") && $("#vgPt").value) || "TANK_INSERT";
    if (!confirm(`${S.rid}: 부품이 ${n} 홈에 제대로 들어간 상태(흡착 켠 채)인가요?\n\n` +
      `로봇이 지금 자리에서 툴 방향으로 ${h} mm 천천히 들어 올린 뒤, 그 화면을 정답 사진으로 잡습니다 (예전 것은 '이전 기준'으로).\n` +
      `이후 카메라 보정은 이 '실제로 들어간 자리'를 따라갑니다.`)) return;
    const r = await act("vision_guide_teach", S.rid, n);
    if (r.ok) { VIS.st = { ...VIS.st, ...r }; visRefs(); visGuideFill(); }
  };
  $("#vgRefAlt").onclick = async () => {
    if (!VIS.st.has_ref) return toast("먼저 [지금 화면을 정답 사진으로 저장]으로 첫 색을 찍으세요", "err");
    if (!confirm("지금 화면을 다른 색 정답 사진으로 추가할까요?\n그 색 파워팩을 든 채 진입 지점에서, 홈에 딱 맞게 들어갈 자리여야 합니다.")) return;
    const r = await act("vision_add_ref");
    if (r.ok) { VIS.st = { ...VIS.st, ...r }; visRefs(); visGuideFill(); }
  };
  const vgOff = () => {                         // 다른 그리기 상태(컨베이어 기준·확대)는 끔 - 한 번에 하나만
    if (VIS.alignPick) { VIS.alignPick = false; $("#visAlignPick").classList.remove("on"); $("#vgAlignPick").classList.remove("on"); }
    if (VIS.zoomPick) $("#visZoom").click();
  };
  $("#vgDrawPart").onclick = () => { vgOff(); VIS.vgPick = "part"; visGuideFill(); visDraw(); };
  $("#vgDrawHole").onclick = () => { vgOff(); VIS.vgPick = "hole"; visGuideFill(); visDraw(); };
  VIS.vgRect = async rect => {                       // 3·4번: 끌어서 그린 네모를 부품/홈 네모로 (같은 이름 네모는 바꿈)
    const k = VIS.vgPick; VIS.vgPick = null;
    const c = VIS.st.cfg || {}, nm = k === "part" ? (c.guide_part || "부품") : (c.guide_hole || "홈");
    const rois = (VIS.rois || []).filter(r => r.name !== nm).concat([{ name: nm, rect, tol: "mid" }]);
    await visSaveRois(rois);
    await vgSave(k === "part" ? { guide_part: nm } : { guide_hole: nm });
    await visState();
  };
  $("#vgOn").onclick = async () => {
    const n = $("#vgPt").value; if (!n) return;
    if (!confirm(`${n} 에 카메라 보정을 켤까요?\nJOB 에서 이 점으로 내려가기 직전에 재고, 로봇이 최대 상한만큼 저속으로 옮긴 뒤 내려갑니다.\n첫 번째는 꼭 지켜보세요.`)) return;
    pjLoad(await call("point_save", S.rid, { name: n, vision_guide: true })); setTimeout(visGuideFill, 300);
  };
  $("#vgOff").onclick = async () => { const n = $("#vgPt").value; if (n) { pjLoad(await call("point_save", S.rid, { name: n, vision_guide: false })); setTimeout(visGuideFill, 300); } };
  const vgSave = async d => { const r = await act("vision_guide_save", d); if (r.ok) { VIS.st = { ...r, cam: "work" }; visGuideFill(); } };
  $("#vgPart").onchange = () => vgSave({ guide_part: $("#vgPart").value });
  $("#vgHole").onchange = () => vgSave({ guide_hole: $("#vgHole").value });
  $("#vgSave").onclick = () => { const d = {}; VG_NUM.forEach(k => d[k] = Number($(`#vg_${k}`).value)); d.guide_rot_on = $("#vg_guide_rot_on").checked; vgSave(d); };
  $("#vg_guide_rot_on").onchange = () => vgSave({ guide_rot_on: $("#vg_guide_rot_on").checked });
  $("#vg_guide_rot3").onchange = () => vgSave({ guide_rot3: $("#vg_guide_rot3").checked });
  $("#vg_guide_method").onchange = () => vgSave({ guide_method: $("#vg_guide_method").value });
  $("#vgInsOk").onclick = () => visInsertMark(true);
  $("#segTrain").onclick = async () => { const r = await act("vision_seg_train", Number($("#segEpochs").value) || 15, $("#segBase").value); if (r.ok) setTimeout(segTrainState, 1500); };
  $("#segTrainStop").onclick = async () => { await act("vision_seg_train_stop"); segTrainState(); };
  document.querySelectorAll('#visTabs button[data-vt="train"]').forEach(b => b.addEventListener("click", () => setTimeout(segTrainState, 100)));
  $("#vgInsNg").onclick = () => visInsertMark(false);
  $("#vgMeasure").onclick = async () => { const r = await call("vision_guide_measure"); if (!r.ok) return toast(r.msg, "err"); VIS.st.guide_last = r.m; visGuideMsg(r.m); visGuideFill(); visDraw(); if ($("#visGpBox").open) visGuidePhotos(); };
  $("#vgCal").onclick = async () => {
    if (!confirm(`${S.rid} 로봇이 지금 자리에서 X·Y 로 몇 mm, 툴을 몇 ° 를 느리게(속도 ${$("#vg_guide_vel").value}%) 움직였다가 제자리로 돌아옵니다.\n` +
      "부품이 홈 바로 위(진입 지점)에 있고, 주변에 부딪힐 것이 없는지 확인하세요. 진행할까요?")) return;
    toast("캘리브레이션 중... (로봇 움직임)");
    const r = await act("vision_guide_cal", S.rid);
    if (r.ok) { await visState(); visGuideFill(); }
  };
  $("#vgCalClear").onclick = async () => { if (!confirm("캘리브레이션을 지울까요? 지우면 보정이 동작하지 않습니다.")) return; const r = await act("vision_guide_cal_clear"); if (r.ok) { VIS.st = { ...r, cam: "work" }; visGuideFill(); } };
  $$("#visCamSel [data-vc]").forEach(b => b.onclick = async () => {
    const r = await act("vision_select", b.dataset.vc);
    if (!r.ok) return;
    VIS.camSel = r.cam;
    $$("#visCamSel [data-vc]").forEach(x => x.classList.toggle("on", x === b));
    $("#visTitleSub").textContent = r.cam === "work" ? "작업 자리 카메라 · 두 번째 USB 카메라 (기준 사진·네모 따로, 검사 판정·PLC 에는 안 씀)" : "ST2 Camera 1 · 부품 빠짐 / 위치 틀어짐 검사";
    VIS.rois = []; VIS.st = null; visLiveSrc(""); VIS.lastKey = ""; VIS.recentKey = "";
    // 카메라를 바꾸면 그리기 모드(보정 기준·부품/홈·확대)는 모두 끔: 켜진 채 넘어오면 네모를 끌어도 옮겨지지 않고 새로 그려짐
    VIS.vgPick = null; VIS.edit = null; VIS.drag = null;
    if (VIS.alignPick) apick(false);
    if (VIS.zoomPick) $("#visZoom").click();
    visOpen();
  });
  $("#visStepCam").onclick = () => $("#visPower").click();
  $("#visAlign").onchange = async () => { const r = await act("vision_save", { align: $("#visAlign").checked }); if (r.ok) VIS.st = r; };
  const apick = on => { VIS.alignPick = on; $("#visAlignPick").classList.toggle("on", on); };
  $("#visAlignPick").onclick = () => {
    if (VIS.zoomPick) $("#visZoom").click();
    VIS.vgPick = null;
    apick(!VIS.alignPick);
    if (typeof visGuideFill === "function") visGuideFill();
    if (VIS.alignPick) toast("컨베이어 양쪽 프레임·레일을 화면 위에서 네모로 끄세요 (여러 개 가능). 다 그렸으면 버튼을 다시 누르세요");
    visDraw();
  };
  $("#visAlignClear").onclick = async () => { const r = await act("vision_save", { align_rects: [] }); if (r.ok) { VIS.st = r; apick(false); visAlignMsg(); visDraw(); } };
  VIS.addAlignRect = async rect => {
    const r = await call("vision_save", { align_rects: [...(VIS.st.cfg.align_rects || []), rect] });
    if (!r.ok) return toast(r.msg, "err");
    VIS.st = r; visAlignMsg(); visDraw();
  };
  $("#visDrift").onclick = async () => {
    const q = await call("vision_drift");
    if (!q.ok) { $("#visDriftMsg").textContent = q.msg; return; }
    const r = q.drift;
    $("#visDriftMsg").innerHTML = !r.ok ? `맞추지 못함: ${esc(r.why || "")}` :
      `<span style="color:var(--${r.move > r.limit ? "err" : r.move > 5 ? "warn" : "ok"})">가로 ${r.dx > 0 ? "+" : ""}${r.dx}, 세로 ${r.dy > 0 ? "+" : ""}${r.dy}픽셀, 회전 ${r.deg}°</span> ${r.move > r.limit ? "- 너무 많이 움직임: 카메라 고정 후 기준 사진 다시" : "- 판정 때 자동으로 맞춤"}` +
      `<br>기준: ${esc(r.base || "배경")}${r.kinds ? ` · 바뀐 것: ${r.kinds.length ? esc(r.kinds.join(", ")) : "없음"}` : ""}` +
      `${r.scale_pct !== undefined ? ` · 거리(크기) ${r.scale_pct > 0 ? "+" : ""}${r.scale_pct}% · 기울기 좌우 ${r.tilt_x}% 앞뒤 ${r.tilt_y}%` : ""}` +
      `${r.bg_gap > 5 ? ` · <span style="color:var(--warn)">배경과 ${r.bg_gap}픽셀 다름 (케이블·물건이 움직였을 수 있음)</span>` : ""}` +
      `${r.conv_fail ? ` · <span style="color:var(--warn)">컨베이어로 못 맞춰서 배경으로 맞춤</span>` : ""}`;
  };
  document.body.appendChild($("#visBig"));      // 크게 보기 창을 맨 위 층으로 (패널 안에 있으면 옆 패널 버튼이 창 위로 비쳐 보였음)
  const closeBig = () => { $("#visBig").hidden = true; $("#visBigImg").removeAttribute("src"); $("#visBigTools").innerHTML = ""; };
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
    if (r.ok) { visCounts(r.counts); visYolo(); if ($("#visSmpBox").open) visSamples(); if ($("#visDsBox").open) visDataset(); }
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
    if (r.ok) { VIS.st = r; VIS.refImg = ""; visSetView("ref"); visSteps(); visRefs(); toast("앞의 기준 사진은 아래 '이전 기준'으로 남았습니다"); }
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
      if (r.ok) { visResult(r.result); visSetView("live"); VIS.recentKey = ""; visRecent(); } else toast(r.msg, "err");
      await visState();
    } finally { VIS.judging = false; $("#visJudge").disabled = false; }
  };
  const yloop = async () => { const r = await visYolo(); if (r && r.training && S.tab === "vision") setTimeout(yloop, 3000); };
  VIS.yloop = yloop;
  $("#visYoloRefresh").onclick = yloop;
  $("#visJudge2").onclick = () => $("#visJudge").click();
  $("#visSmpBox").ontoggle = () => { if ($("#visSmpBox").open) visSamples(); };
  $("#visGpBox").ontoggle = () => { if ($("#visGpBox").open) visGuidePhotos(); };
  $("#visGpRe").onclick = () => visGuidePhotos();
  $("#visGpFolder").onclick = () => act("vision_guide_photo_folder");
  $("#visDsBox").ontoggle = () => { if ($("#visDsBox").open) visDataset(); };
  $("#visDsNoLabel").onclick = async () => {
    const r = await call("vision_dataset"); if (!r.ok) return toast(r.msg, "err");
    const s = r.items.filter(x => !x.usable).map(x => x.stamp);
    if (!s.length) return toast("라벨 없는 사진이 없습니다");
    if (!confirm(`라벨이 없거나 지금 네모와 맞지 않는 사진 ${s.length}장을 학습에서 뺄까요?\n(지우지 않고 dataset_예전 폴더로 옮깁니다)`)) return;
    const q = await act("vision_dataset_remove", s);
    if (q.ok) { visDataset(); visYolo(); }
  };
  $("#visMethod").onchange = async () => { const r = await act("vision_save", { method: $("#visMethod").value }); if (r.ok) { VIS.st = r; visSteps(); } };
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
  // 그려 둔 네모 끌어서 옮기기 (안쪽) · 모서리 끌어서 크기 바꾸기. 그리기 버튼이 켜져 있거나 Shift 를 누르면 새로 그림
  const boxes = () => [...VIS.rois.map((r, i) => ({ kind: "roi", i, rect: r.rect })),
    ...((VIS.st && VIS.st.cfg && VIS.st.cfg.align_rects) || []).map((r, i) => ({ kind: "align", i, rect: r }))];
  const hitBox = p => {
    if (VIS.alignPick || VIS.vgPick || VIS.zoomPick) return null;
    const b = cv.getBoundingClientRect(), tx = 9 / b.width, ty = 9 / b.height;
    let best = null;
    boxes().forEach(o => {
      const [x, y, w, h] = o.rect;
      const cs = [[x, y], [x + w, y], [x, y + h], [x + w, y + h]];
      const corner = cs.findIndex(q => Math.abs(p[0] - q[0]) <= tx && Math.abs(p[1] - q[1]) <= ty);
      const inside = p[0] >= x && p[0] <= x + w && p[1] >= y && p[1] <= y + h;
      if (corner < 0 && !inside) return;
      const sc = corner >= 0 ? -1 : w * h;                 // 모서리가 먼저, 그다음 작은 네모 (겹치면 안쪽 것)
      if (!best || sc < best.sc) best = { ...o, rect: [...o.rect], corner, sc };
    });
    return best;
  };
  const editRect = (ed, p) => {
    const [x, y, w, h] = ed.rect, dx = p[0] - ed.a[0], dy = p[1] - ed.a[1];
    if (ed.corner < 0) return [Math.min(1 - w, Math.max(0, x + dx)), Math.min(1 - h, Math.max(0, y + dy)), w, h];
    const fx = ed.corner % 2 ? x : x + w, fy = ed.corner < 2 ? y + h : y;          // 반대쪽 모서리는 그대로
    const mx = clamp((ed.corner % 2 ? x + w : x) + dx), my = clamp((ed.corner < 2 ? y : y + h) + dy);
    return [Math.min(fx, mx), Math.min(fy, my), Math.max(0.01, Math.abs(mx - fx)), Math.max(0.01, Math.abs(my - fy))];
  };
  const r5 = a => a.map(v => Math.round(v * 1e5) / 1e5);
  const editApply = (ed, rect) => {
    if (ed.kind === "roi") VIS.rois = VIS.rois.map((r, i) => i === ed.i ? { ...r, rect } : r);
    else VIS.st.cfg.align_rects = VIS.st.cfg.align_rects.map((r, i) => i === ed.i ? rect : r);
  };
  cv.onpointerdown = e => {
    if (!$("#visImg").getAttribute("src")) return;
    cv.setPointerCapture(e.pointerId);
    const p = pos(e);
    const hb = e.shiftKey ? null : hitBox(p);
    if (hb) { VIS.edit = { ...hb, a: p, moved: false, rois0: VIS.rois, al0: [...((VIS.st.cfg || {}).align_rects || [])] }; return; }
    VIS.drag = { a: p, b: p };
  };
  cv.onpointermove = e => {
    const p = pos(e);
    if (VIS.edit) {
      const ed = VIS.edit;
      if (Math.abs(p[0] - ed.a[0]) + Math.abs(p[1] - ed.a[1]) > 0.003) ed.moved = true;
      if (ed.moved) { editApply(ed, editRect(ed, p)); visDraw(); }
      return;
    }
    if (VIS.drag) { VIS.drag.b = p; visDraw(); return; }
    const hb = !e.shiftKey && $("#visImg").getAttribute("src") ? hitBox(p) : null;
    cv.style.cursor = !hb ? "" : hb.corner < 0 ? "move" : (hb.corner === 0 || hb.corner === 3) ? "nwse-resize" : "nesw-resize";
  };
  cv.onpointercancel = () => {
    if (VIS.edit) { VIS.rois = VIS.edit.rois0; if (VIS.st && VIS.st.cfg) VIS.st.cfg.align_rects = VIS.edit.al0; VIS.edit = null; }
    VIS.drag = null; visDraw();
  };
  cv.onpointerup = async e => {
    if (VIS.edit) {
      const ed = VIS.edit; VIS.edit = null;
      if (!ed.moved) return visDraw();
      const rect = r5(editRect(ed, pos(e)));
      if (ed.kind === "roi") return visSaveRois(ed.rois0.map((r, i) => i === ed.i ? { ...r, rect } : r));
      const r = await call("vision_save", { align_rects: ed.al0.map((x, i) => i === ed.i ? rect : x) });
      if (!r.ok) { VIS.st.cfg.align_rects = ed.al0; toast(r.msg, "err"); return visDraw(); }
      VIS.st = { ...r, cam: VIS.st.cam }; visAlignMsg(); visDraw();
      return;
    }
    if (!VIS.drag) return;
    const { a, b } = VIS.drag; VIS.drag = null;
    const rect = [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1])];
    if (VIS.alignPick) { if (rect[2] >= 0.01 && rect[3] >= 0.01) VIS.addAlignRect(rect); else visDraw(); return; }
    if (VIS.vgPick) { if (rect[2] >= 0.01 && rect[3] >= 0.01) VIS.vgRect(rect); else visDraw(); return; }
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
async function visInsert(r) {                     // 12/17 방금 넣기 결과 [잘 들어감]/[안 들어감]
  const box = $("#vgIns"); if (!box) return;
  const il = r.cam === "work" && r.insert_last;
  box.hidden = !il;
  if (!il) return;
  const lab = il.label === "ok" ? "✓ 잘 들어감" : il.label === "ng" ? "✗ 안 들어감" : "결과를 눌러 주세요";
  $("#vgInsInfo").textContent = `${il.time} · ${il.tag || ""} · ${il.combo || "색 모름"} · ${il.mixed ? `색 혼합 NG · 학습 제외 (${il.mixed})` : `YOLO 기록 ${il.n}개`} · ${lab}`;
  $("#vgInsInfo").style.color = il.mixed ? "#ff6b6b" : "";
  $("#vgInsOk").disabled = il.label === "ok"; $("#vgInsNg").disabled = il.label === "ng";
  if (il.stamp !== VIS.insKey) {
    VIS.insKey = il.stamp; $("#vgInsMsg").textContent = "";
    const q = await call("vision_insert_img", il.stamp); if (q.ok && q.img) $("#vgInsImg").src = q.img;
  }
}
async function visInsertMark(ok) {
  const il = VIS.st && VIS.st.insert_last; if (!il) return;
  const r = await act("vision_insert_mark", il.stamp, ok);
  if (r.ok) { VIS.st.insert_last = r.insert_last; $("#vgInsMsg").textContent = r.msg; visInsert(VIS.st); }
}
function segCountTable(c, r) {                    // 팩 색 × 탱크 색 표
  // 12/21 Dan: 새 모델로 바뀌면 막대를 0부터 다시 채움 (새 모델로 넣은 것만). 파랑 = 새 모델 직후, 노랑 = 절반, 초록 = 다시 학습할 때
  const COL = [["white", "흰"], ["black", "검정"], ["blue", "파랑"]], OK_GOAL = 20, NG_GOAL = 10;
  const ver = (r && r.model_ver) || 1, at = (r && r.applied_at) || "", nw = ver > 1 && !!at, e = r && r.model_eval;
  const ST = { ready: ["#14301c", "#3fb950", "✔ 학습할 때 됨"], half: ["#2e2810", "#d29922", nw ? "새로 절반 넘음" : "절반 넘음"], low: ["#161b22", "#6e7681", "모으는 중"],
    some: ["#10284a", "#4c9dff", "새로 모으는 중"], zero: ["#0d1b30", "#2f6fc4", "새 모델 · 아직 0개"] };
  const bar = (n, goal, col) => `<div style="height:6px;background:#2a3440;border-radius:3px;margin:2px 0 4px"><div style="height:6px;width:${Math.min(100, n / goal * 100)}%;background:${col};border-radius:3px"></div></div>`;
  let ready = 0, sok = 0, sng = 0, h = `<table style="border-collapse:collapse;margin:6px 0;font-size:13px"><tr><th style="padding:4px 8px;text-align:left" class="dim">팩 ＼ 탱크</th>` +
    COL.map(([, t]) => `<th style="padding:4px 10px;min-width:120px">${t} 탱크</th>`).join("") + "</tr>";
  for (const [pk, pt] of COL) {
    h += `<tr><th style="padding:4px 8px;text-align:left">${pt} 팩</th>`;
    for (const [tk] of COL) {
      const v = c[`${pk}/${tk}`] || { ok: 0, ng: 0 }, ok = nw ? v.new_ok || 0 : v.ok, ng = nw ? v.new_ng || 0 : v.ng;
      const k = ok >= OK_GOAL ? "ready" : ok >= OK_GOAL / 2 ? "half" : !nw ? "low" : ok + ng ? "some" : "zero", [bg, fg, label] = ST[k];
      ready += k === "ready"; sok += ok; sng += ng;
      h += `<td style="padding:6px 10px;border:2px solid ${fg};background:${bg}">` +
        `<div style="color:${fg};font-weight:bold;font-size:12px">${label}</div>` +
        `<b style="font-size:15px">${nw ? "새로 " : ""}잘 ${ok}</b><span class="dim">/${OK_GOAL}</span>${bar(ok, OK_GOAL, fg)}` +
        `<span>${nw ? "새로 " : ""}안 ${ng}</span><span class="dim">/${NG_GOAL}</span>${bar(ng, NG_GOAL, nw && ng ? "#f85149" : fg)}` +
        (nw ? `<div class="dim" style="font-size:11px">전체 잘 ${v.ok} · 안 ${v.ng}</div>` : "") + `</td>`;
    }
    h += "</tr>";
  }
  h += "</table>";
  const unk = c["색 모름"], chip = (col, t) => `<span style="display:inline-block;width:11px;height:11px;border-radius:2px;background:${col};vertical-align:-1px"></span> ${t}`;
  const better = e && e.before ? ` · 오차 ${e.before.median_mm} → <b>${e.median_mm} mm</b>` + (e.before.miss !== e.miss ? ` · 못 찾음 ${e.before.miss} → ${e.miss}장` : "") : "";
  const badge = nw ? `<div style="padding:7px 10px;margin-bottom:6px;border-radius:6px;background:#10284a;border:1px solid #4c9dff;color:#cfe3ff"><span style="background:#2f81f7;color:#fff;font-weight:bold;border-radius:10px;padding:2px 10px;margin-right:6px">새 모델 v${ver}</span>` +
    `${+at.slice(5, 7)}/${+at.slice(8, 10)} ${at.slice(11, 16)} 적용${better}<div style="margin-top:3px">이 모델로 새로 모은 기록: <b>잘 ${sok}개 · 안 ${sng}개</b>${sok + sng ? ` (성공 ${Math.round(sok / (sok + sng) * 100)} %)` : ""}</div></div>` : "";
  const head = ready ? `<div style="padding:6px 10px;border-radius:6px;background:#14301c;color:#3fb950;font-weight:bold">✔ ${ready}개 조합이 ${nw ? "다시 " : ""}학습할 때가 됐습니다 · 라인을 안 돌릴 때 [넣기 보정 학습 시작]</div>`
    : `<div style="padding:6px 10px;border-radius:6px;background:#161b22;color:#8b949e">${nw ? "지금은 다시 학습하지 않아도 됩니다" : "아직 학습할 때가 된 조합이 없습니다"} (칸이 초록이 되면 학습)</div>`;
  $("#segTrain") && $("#segTrain").classList.toggle("run", !!ready);
  const leg = nw ? [chip("#2f6fc4", "새 모델 직후"), chip("#4c9dff", "새로 모으는 중"), chip("#d29922", "새로 잘 10개"), chip("#3fb950", `새로 잘 ${OK_GOAL}개, 다시 학습할 때`)]
    : [chip("#6e7681", "모으는 중"), chip("#d29922", "잘 10개"), chip("#3fb950", `잘 ${OK_GOAL}개, 학습할 때`)];
  return badge + head + h + `<div class="small dim">${leg.join(" · ")}<br>안 들어감은 성공 판정용이라 학습 조건이 아닙니다${unk ? ` · 색 모름 잘 ${unk.ok}·안 ${unk.ng} (예전 기록, 학습에는 씀)` : ""}</div>`;
}
async function segTrainState() {                  // 12/17 넣기 보정(YOLO-seg) 학습
  const box = $("#segTrainBox"); if (!box || box.offsetParent === null) return;
  const r = await call("vision_seg_train_state"); if (!r.ok) return;
  const sel = $("#segBase");
  if (!sel.options.length) r.models.forEach(([v, t]) => sel.add(new Option(t, v)));
  const c = r.counts || {}, ks = Object.keys(c).sort();
  $("#segCounts").innerHTML = segCountTable(c, r);
  const e = r.model_eval;
  $("#segModel").textContent = `지금 모델: ${r.model_ver > 1 ? "v" + r.model_ver + " · " : ""}${r.model_from}` + (e ? ` · 정답 세트 오차 중앙 ${e.median_mm} mm / 90% ${e.p90_mm} mm (바꾸기 전 ${e.before.median_mm} / ${e.before.p90_mm})` : "");
  $("#segTrainLog").textContent = r.log || "";
  const pg = r.progress || {};                     // 학습 진행 게이지
  $("#segProg").hidden = pg.pct === undefined;
  if (pg.pct !== undefined) {
    const fin = pg.pct >= 100, good = fin && /바꿈/.test(pg.result || "");
    $("#segProgBar").style.width = pg.pct + "%";
    $("#segProgBar").style.background = fin ? (good ? "#3fb950" : "#8b949e") : "#2f81f7";
    $("#segProgPct").textContent = pg.pct + "%";
    $("#segProgStage").textContent = fin ? pg.result : (r.running ? "학습 중 · " : "멈춤 · ") + pg.stage;
    $("#segProgEta").textContent = !fin && pg.eta_min !== undefined ? `남은 시간 약 ${pg.eta_min}분` : "";
  }
  $("#segTrain").disabled = r.running; $("#segTrainStop").disabled = !r.running;
  if (r.running) setTimeout(segTrainState, 5000);
}
// 12/22 Dan: 색 섞인 파워팩을 NG 로 보낼지 PASS 로 보낼지 (K2 설정 color_ng, 누르면 바로 저장·적용). PASS 여도 섞였다는 기록은 남김
function visColorNg() {
  const box = $("#visColorNg");
  if (!box || !S.settings) return;
  const rb = (S.settings.robots || []).find(x => x.k2 && x.k2.check_enabled);
  if (!rb) { box.innerHTML = ""; return; }
  const on = Number(rb.k2.color_ng ?? 1) !== 0;
  const key = `${rb.rid}|${on}`;
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.innerHTML = `<b>색 섞인 파워팩</b> (${esc(rb.rid)} 조립 후 검사): ` +
    `<button class="btn small ${on ? "on run" : ""}" data-cng="1">NG로 보냄</button> ` +
    `<button class="btn small ${on ? "" : "on run"}" data-cng="0">PASS로 보냄</button> ` +
    `<span style="color:var(--${on ? "ok" : "warn"})">지금: ${on ? "NG로 보냄" : "PASS로 보냄 (섞였다는 기록만 남김)"}</span>`;
  $$("#visColorNg [data-cng]").forEach(b => b.onclick = async () => {
    const v = Number(b.dataset.cng);
    const c = JSON.parse(JSON.stringify(rb)); c.k2 = { ...c.k2, color_ng: v };
    const r = await saveRobot(rb.rid, c, true);
    box.dataset.key = "";
    if (r.ok) toast(`색 섞인 파워팩: ${v ? "NG로 보냄" : "PASS로 보냄"} (바로 적용)`, "ok");
    visColorNg();
  });
}

async function visState() {
  const r = await call("vision_state");
  if (!r.ok) return;
  VIS.st = r; VIS.camSel = r.cam || "main";
  $$("#visCamSel [data-vc]").forEach(x => x.classList.toggle("on", x.dataset.vc === (r.cam || "main")));
  visGuideFill();
  if (r.cam === "work" && r.guide_last && r.guide_last.time !== VIS.vgKey) { VIS.vgKey = r.guide_last.time; visGuideMsg(r.guide_last); }
  visInsert(r);
  visColorNg();
  const editing = document.activeElement && document.activeElement.closest("#visRois");
  if (!VIS.drag && !VIS.edit && !editing && JSON.stringify(VIS.rois) !== JSON.stringify(r.cfg.rois)) { VIS.rois = r.cfg.rois; visRoiTable(); visDraw(); }
  $("#visPower").textContent = r.running ? "카메라 끄기" : "카메라 켜기";
  visCounts(r.counts);
  if (r.last) visResult(r.last);
  const lk = r.last ? `${r.last.time}|${r.last.source}|${r.last.sample || ""}` : "";
  if (lk !== VIS.lastKey) { VIS.lastKey = lk; visYolo(); visRecent(); }          // 판정할 때마다 모인 사진 수 다시 셈
  visSteps();
  if (VIS.refsKey !== `${r.has_ref}|${r.alt_refs}`) visRefs();
}
// 카메라 아래 기준 사진 줄 (기준 + 다른 색). 누르면 크게
// 색 조합(파워팩 × 탱크)마다 정답 사진이 있나: 없는 칸은 빨강 + [채우기]
async function visCombo() {
  const r = await call("vision_ref_combos");
  if (!r.ok) return;
  VIS.combo = r;
  const ko = r.ko, cols = r.colors, work = r.kind === "work";
  const miss = r.grid.filter(g => !g.ids.length);
  $("#visComboSub").innerHTML = (work ? "놓는 위치 보정(TANK_INSERT) · 파워팩을 홈에 넣은 모습" : "검사 판정 · 파워팩을 넣은 정상 제품") +
    ` · <b style="color:var(--${miss.length ? "err" : "ok"})">${miss.length ? `${miss.length}개 조합 없음` : "9개 조합 모두 있음"}</b>` +
    (!work && r.asm_grid && r.asm_grid.some(g => !g.ids.length) ? ` · <b style="color:var(--err)">조립불량 사진 빠진 색 있음</b>` : "") + ` · 사진 색은 자동 판별`;
  if (VIS.comboKind !== r.kind) { VIS.comboKind = r.kind; $("#visComboBox").open = miss.length > 0; }
  const cell = g => {
    const n = g.ids.length, nm = `${ko[g.pack]} 팩 + ${ko[g.tank]} 탱크`;
    const h3 = work ? (r.items || []).filter(i => g.ids.includes(i.id) && i.h3).length : 1;
    if (n && !h3) return `<td class="cb-ok" data-cv="${esc(g.ids[0])}" style="background:rgba(255,170,0,.18);color:var(--warn)" title="${nm}: ${n}장 있지만 모두 [넣은 자리에서 정답 잡기] 전 옛 사진 - 높이 기록이 없어 잘못 맞출 수 있음. 이 조합을 넣은 자리에서 다시 잡으세요">옛 사진 ${n}장<br><button class="btn small" data-cf="${g.pack}|${g.tank}">다시 잡기</button></td>`;
    return n ? `<td class="cb-ok" data-cv="${esc(g.ids[0])}" title="${nm}: ${n}장${work ? ` (세 높이 ${h3}장)` : ""} · 누르면 크게">✓ ${n}장</td>`
      : `<td class="cb-miss" title="${nm}: 정답 사진 없음 - 이 조합이 오면 ${work ? "보정이 멈춤" : "판정이 틀릴 수 있음"}">없음<br><button class="btn small" data-cf="${g.pack}|${g.tank}">채우기</button></td>`;
  };
  $("#visCombo").innerHTML = `<table class="vis-combo"><tr><th>탱크 \ 파워팩</th>${cols.map(c => `<th>${ko[c]} 팩</th>`).join("")}</tr>` +
    cols.map(t => `<tr><th>${ko[t]} 탱크</th>${cols.map(p => cell(r.grid.find(g => g.pack === p && g.tank === t))).join("")}</tr>`).join("") + `</table>` +
    (work ? "" : `<div class="row small" style="margin-top:8px"><b>조립불량 NG 사진</b> <span class="dim">ST1 조립이 틀린 제품 (도착·검사 때 조립불량으로 가르는 데 씀) · 탱크 색별</span></div>` +
      `<table class="vis-combo"><tr>${cols.map(t => `<th>${ko[t]} 탱크</th>`).join("")}</tr><tr>` +
      cols.map(t => {
        const g = r.asm_grid.find(x => x.tank === t), n = g.ids.length;
        return n ? `<td class="cb-ok" data-av="${esc(g.ids[0])}" title="${ko[t]} 탱크 조립불량 ${n}장 · 누르면 크게">✓ ${n}장</td>`
          : `<td class="cb-miss" title="${ko[t]} 탱크 조립불량 사진 없음 - 이 색은 조립불량을 정상과 가르기 어려움">없음<br><button class="btn small" data-af="${t}">채우기</button></td>`;
      }).join("") + `</tr></table>`) +
    (r.unknown.length ? `<div class="small" style="color:var(--warn)">색을 못 정한 사진 ${r.unknown.length}장: ${r.unknown.map(u => esc(u.label)).join(", ")} (조명·네모 자리 확인)</div>` : "");
  $$("#visCombo [data-cv]").forEach(td => td.onclick = async () => {
    const q = await call("vision_ref_view", td.dataset.cv);
    if (!q.ok || !q.img) return;
    $("#visBigT").textContent = td.title; $("#visBigTools").innerHTML = "";
    $("#visBigImg").src = "data:image/jpeg;base64," + q.img; $("#visBig").hidden = false;
  });
  $$("#visCombo [data-av]").forEach(td => td.onclick = async () => {
    const q = await call("vision_sample_img", td.dataset.av, true);
    if (!q.ok || !q.img) return;
    $("#visBigT").textContent = td.title; $("#visBigTools").innerHTML = "";
    $("#visBigImg").src = "data:image/jpeg;base64," + q.img; $("#visBig").hidden = false;
  });
  $$("#visCombo [data-af]").forEach(b => b.onclick = async e => {
    e.stopPropagation();
    const t = b.dataset.af;
    if (!confirm(`[${ko[t]} 탱크 조립불량] 사진 채우기\n\n지금 검사 카메라 화면에 ST1 조립이 틀린 ${ko[t]} 탱크가 판정 자리에 있나요?\n누르면 지금 화면을 '조립불량NG' 사진으로 저장합니다.`)) return;
    const q = await act("vision_capture", "asm_ng");
    if (!q.ok) return;
    visCounts(q.counts); await visCombo();
    const g = (VIS.combo.asm_grid || []).find(x => x.tank === t);
    if (g && !g.ids.length) toast(`저장은 했지만 탱크 색이 ${ko[t]} 으로 판별되지 않았습니다 - 화면을 확인하세요`, "err");
  });
  $$("#visCombo [data-cf]").forEach(b => b.onclick = async e => {
    e.stopPropagation();
    const [p, t] = b.dataset.cf.split("|"), nm = `${ko[p]} 파워팩 + ${ko[t]} 탱크`;
    let q;
    if (work) {
      const h = Number((VIS.st.cfg || {}).guide_meas_mm) || 100, n = ($("#vgPt") && $("#vgPt").value) || "TANK_INSERT";
      if (!confirm(`[${nm}] 정답 사진 채우기\n\n${S.rid} 가 ${nm} 을(를) ${n} 홈에 제대로 넣은 상태(흡착 켠 채)인가요?\n` +
        `누르면 로봇이 툴 방향으로 ${h} mm 천천히 들어 올린 뒤 그 화면을 이 조합의 정답 사진으로 저장합니다.\n\n` +
        `아직이면 [취소] → 조그로 넣은 뒤 다시 누르세요.`)) return;
      q = await act("vision_guide_teach", S.rid, n);
    } else {
      if (!confirm(`[${nm}] 정답 사진 채우기\n\n지금 검사 카메라 화면에 ${nm} 정상 제품(파워팩 제대로 들어간 것)이 판정 자리에 있나요?\n누르면 지금 화면을 이 조합의 기준 사진으로 추가합니다.`)) return;
      q = await act("vision_add_ref");
    }
    if (!q.ok) return;
    VIS.st = { ...VIS.st, ...q }; VIS.refImg = "";
    await visRefs(); await visCombo(); if (typeof visGuideFill === "function") visGuideFill();
    const g = (VIS.combo.grid || []).find(x => x.pack === p && x.tank === t);
    if (g && !g.ids.length) toast(`저장은 했지만 사진 색이 ${nm} 으로 판별되지 않았습니다 - 조명·네모 자리를 확인하세요`, "err");
  });
}
async function visRefs() {
  const r = await call("vision_refs");
  if (!r.ok) return;
  await visCombo();
  VIS.refsKey = `${VIS.st && VIS.st.has_ref}|${VIS.st && VIS.st.alt_refs}`;
  // 색 조합 + 찍은 때로 이름 붙임 (색은 네모 안 평균 색으로 자동 판별)
  const cmb = {}; ((VIS.combo || {}).items || []).forEach(i => cmb[i.id] = i);
  const ko = (VIS.combo || {}).ko || { white: "흰", black: "검정", blue: "파랑", "?": "?" };
  const tm = s => s && s.length >= 15 ? `${s.slice(4, 6)}/${s.slice(6, 8)} ${s.slice(9, 11)}:${s.slice(11, 13)}` : "";
  const fig = x => {
    const c = cmb[x.id], main = x.id === "main", prev = x.id.startsWith("prev:");
    const name = c ? `${ko[c.pack]} 팩 · ${ko[c.tank]} 탱크` : prev ? "이전 기준" : esc(x.label);
    const when = c ? tm(c.stamp) : prev ? esc(x.label.replace(/^이전 기준 /, "")) : "";
    return `<figure data-ref="${esc(x.id)}" class="${main ? "using" : ""}" title="${name} ${when} · 누르면 크게"><img src="data:image/jpeg;base64,${x.img}" alt="">` +
      `<figcaption><b>${name}</b>${main ? ' <span class="ref-using">사용 중</span>' : ""}<br><span class="dim">${when}${c && c.src === "auto" ? " · 색 자동" : ""}</span></figcaption></figure>`;
  };
  const cur = r.refs.filter(x => !x.id.startsWith("prev:")), prevs = r.refs.filter(x => x.id.startsWith("prev:"));
  const order = [...cur.filter(x => x.id === "main"), ...cur.filter(x => x.id !== "main").reverse()];   // 사용 중 → 새것 순
  $("#visRefN").textContent = cur.length ? `${cur.length}장 · 새것이 앞` : "";
  $("#visRefMain").innerHTML = order.length ? order.map(fig).join("") : `<span class="small dim">아직 없습니다 - 오른쪽에서 정답(기준) 사진을 저장하세요</span>`;
  $("#visRefMoreN").textContent = `(${prevs.length}장)`;
  $("#visRefs").innerHTML = prevs.length ? prevs.map(fig).join("") : `<span class="small dim">없습니다</span>`;
  // 방금 새로 생긴 사진은 초록 테두리
  // 12/21 카메라마다 따로 기억함: 한 목록으로 비교해서 검사 ↔ 놓는 위치 보정 탭을 바꿀 때마다 "추가됨" 이 떴음
  const ids = r.refs.map(x => x.id), seen = VIS.refIdsSeen = VIS.refIdsSeen || {}, cam = r.cam || "main", old = seen[cam];
  seen[cam] = ids;
  const fresh = old ? ids.filter(i => !old.includes(i) && !i.startsWith("prev:")) : [];
  if (fresh.length) {
    $$("#visRefMain [data-ref]").forEach(f => f.classList.toggle("new", fresh.includes(f.dataset.ref)));
    $("#visRefMain").scrollTop = 0;
    toast(`정답 사진 ${fresh.length}장 추가됨 - 왼쪽 초록 테두리`);
  }
  const colorFix = {
    label: ids => `색 조합 고치기 (${ids.length}장)`,
    run: (ids, m) => {
      const C = ["white", "black", "blue"];
      m.innerHTML = `<div class="small dim" style="padding:4px 6px">파워팩 × 탱크 색 고르기</div><div class="ctx-grid">` +
        C.map(t => C.map(p => `<button data-p="${p}" data-t="${t}">${ko[p]} 팩<br>${ko[t]} 탱크</button>`).join("")).join("") + `</div>`;
      $$("#visCtx [data-p]").forEach(b => b.onclick = async ev => {
        ev.stopPropagation(); m.hidden = true;
        const q = await act("vision_ref_set_combo", ids.filter(i => !i.startsWith("prev:")), b.dataset.p, b.dataset.t);
        if (q.ok) visRefs();
      });
    },
  };
  visMultiSel("#visRefMain, #visRefs", "ref", async sel => {
    const ids2 = [...new Set(sel)];
    if (ids2.includes("main") && ids2.length === 1) return toast("지금 쓰는 기준 사진은 뺄 수 없습니다 - 다른 사진을 기준으로 바꾼 뒤 빼세요", "err");
    const na = ids2.filter(i => i !== "main" && !i.startsWith("prev:")).length, np = ids2.filter(i => i.startsWith("prev:")).length;
    if (!confirm(`고른 사진 ${ids2.length}장을 뺄까요?\n\n` + (na ? `· 다른 색 정답 ${na}장 → '이전 기준'으로 옮김 (다시 살릴 수 있음)\n` : "") +
      (np ? `· 이전 기준 ${np}장 → reference_뺀것 폴더로 옮김 (지우지 않음)\n` : "") + (ids2.includes("main") ? "· 지금 쓰는 기준 사진은 빼지 않습니다\n" : "") +
      `\n보정에 바로 반영됩니다.`)) return;
    const q = await act("vision_refs_remove", ids2);
    if (q.ok) { VIS.st = { ...VIS.st, ...q }; VIS.refImg = ""; await visRefs(); visSteps(); if (typeof visGuideFill === "function") visGuideFill(); }
  }, colorFix);
  $$("#visRefMain [data-ref], #visRefs [data-ref]").forEach(f => f.onclick = async e => {
    if (e.ctrlKey || e.shiftKey || e.metaKey) return;
    const q = await call("vision_ref_view", f.dataset.ref);
    if (!q.ok || !q.img) { toast(q.msg || "사진이 없습니다", "err"); return; }
    $("#visBigT").textContent = f.title.replace(" · 누르면 크게", "");
    const prev = f.dataset.ref.startsWith("prev:"), alt = f.dataset.ref !== "main" && !prev;
    $("#visBigTools").innerHTML = prev ? `<span class="dim">새 기준을 저장할 때 남겨 둔 사진입니다. 네모는 그대로 둡니다.</span><div class="spacer"></div><button class="btn small run" id="visRefAddAlt">다른 색 기준으로 추가</button><button class="btn small" id="visRefBack">이 사진으로 바꾸기 (첫 기준)</button>`
      : alt ? `<span class="dim">다른 색 기준 사진입니다.</span><div class="spacer"></div><button class="btn small" id="visAltDel">이 사진 빼기 (이전 기준으로 옮김)</button>` : "";
    const after = r => { if (r.ok) { VIS.st = { ...VIS.st, ...r }; VIS.refImg = ""; $("#visBig").hidden = true; visRefs(); visSteps(); visGuideFill(); } };
    if (prev) $("#visRefAddAlt").onclick = async () => after(await act("vision_ref_prev_to_alt", f.dataset.ref));
    if (alt) $("#visAltDel").onclick = async () => after(await act("vision_alt_remove", f.dataset.ref));
    if (prev) $("#visRefBack").onclick = async () => {
      const r = await act("vision_ref_restore", f.dataset.ref);
      if (r.ok) { VIS.st = { ...VIS.st, ...r }; VIS.refImg = ""; $("#visBig").hidden = true; visRefs(); visSteps(); if (VIS.view === "ref") visSetView("ref"); }
    };
    $("#visBigImg").src = "data:image/jpeg;base64," + q.img;
    $("#visBig").hidden = false;
  });
}
// 모은 학습 사진: 작은 사진 + 라벨. 누르면 크게 보고 라벨 고치기·빼기
const DS_KO = { ok: "정상", missing: "빠짐", shifted: "틀어짐" };
async function visRecent() {                      // 최근 판정 사진 (항상 보임, 판정할 때마다 갱신)
  const r = await call("vision_dataset");
  if (!r.ok) return;
  const it = (r.items || []).slice(0, 8);
  const key = it.map(x => x.stamp + (x.reviewed ? "r" : "") + (x.states || []).join()).join("|");
  if (key === VIS.recentKey) return;
  VIS.recentKey = key;
  $("#visRecent").innerHTML = it.length ? it.map(x => `<figure data-rc="${esc(x.stamp)}" class="${x.usable ? "" : "nolabel"}" title="${esc(x.msg)}"><img alt="">
    <figcaption>${esc(x.stamp.slice(9, 11))}:${esc(x.stamp.slice(11, 13))}:${esc(x.stamp.slice(13, 15))} · ${esc(x.source)}<br>
    ${x.usable ? x.states.map((s, i) => `${esc(x.names[i])} <b style="color:var(--${s === "ok" ? "ok" : "err"})">${DS_KO[s]}</b>`).join(" · ") : `<span class="dim">라벨 없음</span>`}</figcaption></figure>`).join("")
    : `<span class="dim">아직 판정 사진이 없습니다 - [시험 판정]을 누르면 여기 나옵니다</span>`;
  $$("#visRecent [data-rc]").forEach(async f => {
    f.onclick = () => visDsOpen(f.dataset.rc);
    const t = await call("vision_dataset_thumb", f.dataset.rc);
    if (t.ok && t.img) f.querySelector("img").src = "data:image/jpeg;base64," + t.img;
  });
}
async function visDataset() {
  const r = await call("vision_dataset");
  if (!r.ok) return;
  VIS.ds = r.items;
  $("#visDs").innerHTML = r.items.length ? r.items.map(x => `<figure data-ds="${esc(x.stamp)}" class="${x.usable ? "" : "nolabel"}" title="${esc(x.msg)}"><img alt="">
    <figcaption>${esc(x.stamp.slice(4, 6))}/${esc(x.stamp.slice(6, 8))} ${esc(x.stamp.slice(9, 11))}:${esc(x.stamp.slice(11, 13))}:${esc(x.stamp.slice(13, 15))} · ${esc(x.source)}<br>
    ${x.usable ? x.states.map((s, i) => `${esc(x.names[i])} <b style="color:var(--${s === "ok" ? "ok" : "err"})">${DS_KO[s]}</b>`).join(" · ") : `<span class="dim">라벨 없음 (학습에 안 씀)</span>`}${x.reviewed ? " ✓" : ""}</figcaption></figure>`).join("")
    : `<span class="dim">아직 모은 사진이 없습니다</span>`;
  visRecent();
  $$("#visDs [data-ds]").forEach(async f => {
    f.onclick = () => visDsOpen(f.dataset.ds);
    const t = await call("vision_dataset_thumb", f.dataset.ds);
    if (t.ok && t.img) f.querySelector("img").src = "data:image/jpeg;base64," + t.img;
  });
}
async function visDsOpen(stamp) {
  const r = await call("vision_dataset_view", stamp);
  if (!r.ok) return toast(r.msg, "err");
  const m = r.meta, parts = m.parts || [];
  $("#visBigT").textContent = `학습 사진 ${stamp} · ${m.source || ""}`;
  $("#visBigTools").innerHTML = (parts.length ? parts.map((p, i) => `<label>${esc(p.name)} <select data-dl="${i}">${VIS_LBL.map(([k, t]) => `<option value="${k}" ${k === p.state ? "selected" : ""}>${t}</option>`).join("")}</select></label>`).join("") +
      `<button class="btn small" id="visDsOk">라벨 맞음</button>` : `<span class="dim">라벨 없음 - 기준 사진·네모가 없을 때 찍힌 사진이라 학습에 안 씁니다</span>`) +
    `<div class="spacer"></div><span class="dim" id="visDsMsg">${m.reviewed ? "확인함" : ""}</span><button class="btn small" id="visDsDel">이 사진 학습에서 빼기</button>`;
  $$("#visBigTools [data-dl]").forEach(x => x.onchange = async () => {
    const q = await call("vision_label", stamp, Number(x.dataset.dl), x.value);
    if (!q.ok) return toast(q.msg, "err");
    $("#visDsMsg").textContent = "라벨 고침 · 확인함"; visDataset(); visYolo();
  });
  const ok = $("#visDsOk");
  if (ok) ok.onclick = async () => { const q = await call("vision_label_ok", stamp); if (q.ok) { $("#visDsMsg").textContent = "확인함"; visDataset(); } };
  $("#visDsDel").onclick = async () => {
    if (!confirm("이 사진을 학습에서 뺄까요? (지우지 않고 dataset_예전 폴더로 옮깁니다)")) return;
    const q = await act("vision_dataset_remove", [stamp]);
    if (q.ok) { $("#visBig").hidden = true; visDataset(); visYolo(); }
  };
  $("#visBigImg").src = "data:image/jpeg;base64," + r.img;
  $("#visBig").hidden = false;
}
// 여러 장 고르기: Ctrl/Shift+클릭으로 고르고(Shift는 사이 전부), 우클릭 → [고른 N장 빼기]
function visMultiSel(boxes, key, onDel, extra) {
  const figs = () => $$(boxes.split(",").map(b => `${b.trim()} [data-${key}]`).join(", "));
  const sel = () => figs().filter(f => f.classList.contains("sel"));
  let last = null;
  figs().forEach(f => {
    f.addEventListener("click", e => {
      if (!(e.ctrlKey || e.shiftKey || e.metaKey)) return;
      e.preventDefault(); e.stopPropagation();
      const box = f.parentElement, list = [...box.querySelectorAll(`[data-${key}]`)];
      if (e.shiftKey && last && last.parentElement === box) {
        const a = list.indexOf(last), b = list.indexOf(f);
        list.slice(Math.min(a, b), Math.max(a, b) + 1).forEach(x => x.classList.add("sel"));
      } else f.classList.toggle("sel");
      last = f;
    }, true);
    f.addEventListener("contextmenu", e => {
      e.preventDefault();
      if (!f.classList.contains("sel")) { figs().forEach(x => x.classList.remove("sel")); f.classList.add("sel"); }
      const ids = sel().map(x => x.dataset[key]);
      let m = $("#visCtx");
      if (!m) { m = document.createElement("div"); m.id = "visCtx"; m.className = "vis-ctx"; document.body.appendChild(m); }
      m.innerHTML = (extra ? `<button data-c="ex">${extra.label(ids)}</button>` : "") + `<button data-c="del">고른 ${ids.length}장 빼기</button><button data-c="none">고르기 풀기</button>`;
      m.style.left = Math.min(e.clientX, innerWidth - 260) + "px"; m.style.top = Math.min(e.clientY, innerHeight - 200) + "px"; m.hidden = false;
      if (extra) m.querySelector('[data-c="ex"]').onclick = ev => { ev.stopPropagation(); extra.run(ids, m); };
      m.querySelector('[data-c="del"]').onclick = () => { m.hidden = true; onDel(ids); };
      m.querySelector('[data-c="none"]').onclick = () => { m.hidden = true; figs().forEach(x => x.classList.remove("sel")); };
    });
  });
  if (!VIS.ctxBound) {
    VIS.ctxBound = true;
    document.addEventListener("click", e => { const m = $("#visCtx"); if (m && !m.contains(e.target)) m.hidden = true; });
    document.addEventListener("keydown", e => { if (e.key === "Escape") { const m = $("#visCtx"); if (m) m.hidden = true; $$(".vis-refs .sel, .vis-ds .sel").forEach(x => x.classList.remove("sel")); } });
  }
}
// 작업 자리 카메라: 재기·보정 때 남긴 박스 사진
async function visGuidePhotos() {
  const r = await call("vision_guide_photos");
  if (!r.ok) return;
  const t = s => `${s.slice(4, 6)}/${s.slice(6, 8)} ${s.slice(9, 11)}:${s.slice(11, 13)}:${s.slice(13, 15)}`;
  $("#visGpN").textContent = r.items.length ? `최근 ${r.items.length}장` : "";
  $("#visGp").innerHTML = r.items.length ? r.items.map(x => `<figure data-gp="${esc(x.id)}"><img alt=""><figcaption>${esc(t(x.stamp))}${x.ok ? "" : ' · <b style="color:var(--err)">못 찾음</b>'}</figcaption></figure>`).join("")
    : `<span class="dim">아직 없습니다. 보정 탭의 [재기]나 [자동 설정]을 하면 생깁니다</span>`;
  visMultiSel("#visGp", "gp", async sel => {
    if (!confirm(`고른 재기·보정 사진 ${sel.length}장을 뺄까요?\n지우지 않고 vision_work\\guide_photos_뺀것 폴더로 옮깁니다.`)) return;
    const q = await act("vision_guide_photo_remove", sel);
    if (q.ok) visGuidePhotos();
  });
  $$("#visGp [data-gp]").forEach(async f => {
    f.onclick = async e => {
      if (e.ctrlKey || e.shiftKey || e.metaKey) return;
      const q = await call("vision_guide_photo_img", f.dataset.gp, true);
      if (!q.ok || !q.img) return toast("사진을 못 읽었습니다", "err");
      $("#visBigT").textContent = "재기·보정 사진 " + f.querySelector("figcaption").textContent;
      $("#visBigTools").innerHTML = "";
      $("#visBigImg").src = "data:image/jpeg;base64," + q.img;
      $("#visBig").hidden = false;
    };
    const q = await call("vision_guide_photo_img", f.dataset.gp);
    if (q.ok && q.img) f.querySelector("img").src = "data:image/jpeg;base64," + q.img;
  });
}
// [사진 저장]으로 찍은 사진: 작은 사진, 누르면 크게 + 빼기
async function visSamples() {
  const r = await call("vision_samples");
  if (!r.ok) return;
  const t = s => `${s.slice(4, 6)}/${s.slice(6, 8)} ${s.slice(9, 11)}:${s.slice(11, 13)}:${s.slice(13, 15)}`;
  $("#visSmp").innerHTML = r.items.length ? r.items.map(x => `<figure data-smp="${esc(x.id)}"><img alt=""><figcaption>${esc(t(x.stamp))} · <b>${esc(x.label)}</b></figcaption></figure>`).join("")
    : `<span class="dim">저장한 사진이 없습니다</span>`;
  $$("#visSmp [data-smp]").forEach(async f => {
    f.onclick = () => visSmpOpen(f.dataset.smp, f.querySelector("figcaption").textContent);
    const q = await call("vision_sample_img", f.dataset.smp);
    if (q.ok && q.img) f.querySelector("img").src = "data:image/jpeg;base64," + q.img;
  });
}
async function visSmpOpen(id, title) {
  const r = await call("vision_sample_img", id, true);
  if (!r.ok) return toast(r.msg, "err");
  $("#visBigT").textContent = "저장한 사진 " + title;
  const kind = String(id).split("/")[0];
  const KINDS = [["normal", "정상"], ["ng", "NG"], ["asm_ng", "조립불량NG"], ["undecidable", "판정불가"]];
  $("#visBigTools").innerHTML = `<span class="small">사진 종류</span>` + KINDS.map(([k, t]) => `<button class="btn small${k === kind ? " run" : ""}" data-smk="${k}">${t}</button>`).join("") +
    `<span class="dim">학습 라벨(부품별)은 ⑥ '모은 사진 보기'에서 고칩니다</span><div class="spacer"></div><button class="btn small" id="visSmpDel">이 사진 빼기</button>`;
  $$("#visBigTools [data-smk]").forEach(b => b.onclick = async () => {
    if (b.dataset.smk === kind) return;
    const q = await act("vision_sample_relabel", id, b.dataset.smk);
    if (q.ok) { visCounts(q.counts); visSamples(); visSmpOpen(q.id, title.replace(/·.*$/, "· " + b.textContent)); }
  });
  $("#visSmpDel").onclick = async () => {
    if (!confirm("이 사진을 뺄까요? 같이 들어간 학습 사진도 빠집니다.\n(지우지 않고 samples_예전 / dataset_예전 폴더로 옮깁니다)")) return;
    const q = await act("vision_sample_remove", [id]);
    if (q.ok) { $("#visBig").hidden = true; visCounts(q.counts); visSamples(); visYolo(); if ($("#visDsBox").open) visDataset(); }
  };
  $("#visBigImg").src = "data:image/jpeg;base64," + r.img;
  $("#visBig").hidden = false;
}
const YOLO_GOAL = { ok: 100, missing: 50 };               // 부품마다 모을 사진 수 (안내용)
// 검사 준비 단계: 다 된 것 ✓, 지금 할 단계만 강조, 맨 위에 '지금 할 일' 한 줄. A 기본 판정 → B AI 학습(선택)
function visSteps() {
  const st = VIS.st; if (!st) return;
  const last = st.last, rois = VIS.rois || [], alt = st.alt_refs || 0, y = VIS.y;
  const done = { cam: !!st.running, ref: !!st.has_ref, roi: rois.length > 0, alt: alt > 0, judge: !!(last && last.result === 1 && last.source === "시험") };
  // B: 사진 목표 채움 / 지금 네모에 맞는 모델 있음 / 판정 방식 yolo
  let low = null;
  if (y && rois.length) {
    const left = [];
    // 빠짐은 실제로 빠지는 부품만 (본체처럼 안 빠지는 부품은 0장이어도 됨). 다만 빠짐 사진이 하나도 없으면 모두에 안내
    const anyMiss = rois.some((_, i) => (y.stats.classes[`${i + 1}_missing`] || 0) > 0);
    rois.forEach((x, i) => [["ok", "정상"], ["missing", "빠짐"]].forEach(([k, t]) => {
      const n = y.stats.classes[`${i + 1}_${k}`] || 0;
      if (k === "missing" && anyMiss && n === 0) return;
      if (n < YOLO_GOAL[k]) left.push([YOLO_GOAL[k] - n, `${x.name} ${t}`]);
    }));
    left.sort((a, b) => b[0] - a[0]);
    low = left[0] || null;
    done.collect = !left.length;
  } else done.collect = false;
  done.train = !!(y && y.model_ok);
  done.yolo = done.train && st.cfg.method === "yolo";
  const basic = ["cam", "ref", "roi", "judge"];             // 4(다른 색)는 고를 때만
  let cur = basic.find(k => !done[k]) || "";
  const basicDone = !cur;
  if (basicDone) cur = done.train ? (done.yolo ? "" : "yolo") : (y && y.training ? "train" : done.collect || (y && y.stats.usable >= 30 && !low) ? "train" : "collect");
  const now = {
    cam: "<b>지금 할 일:</b> [카메라 켜기]를 누르세요.",
    ref: "<b>지금 할 일:</b> 정상 제품을 판정 자리에 놓고 <b>[지금 화면을 기준 사진으로 저장]</b>을 누르세요.",
    roi: "<b>지금 할 일:</b> 왼쪽 화면 위를 마우스로 끌어 <b>부품마다 네모</b>를 그리세요.",
    judge: "<b>지금 할 일:</b> <b>[시험 판정]</b>을 눌러 PASS 가 나오는지 보세요." + (last && last.source === "시험" && last.result !== 1 ? ` 마지막 시험: ${esc(last.text)} - ${esc(last.msg)}` : ""),
    collect: `<b>기본 판정 준비 끝.</b> 더 정확하게 하려면(선택): 6번에서 사진을 모으세요.${low ? ` 가장 모자란 것: <b>${esc(low[1])}</b> ${low[0]}장 더.` : ""}`,
    train: y && y.training ? "<b>학습 중입니다.</b> 끝나면 8번에서 판정 방식을 YOLO 로 바꾸세요." : "<b>지금 할 일:</b> 사진이 모였습니다. 라인을 멈춘 때 7번 <b>[학습 시작]</b>을 누르세요.",
    yolo: "<b>지금 할 일:</b> 학습 끝. 8번에서 판정 방식을 <b>YOLO</b> 로 바꾸고 [시험 판정]으로 비교해 보세요.",
    "": `<b>준비 끝.</b> 실제 검사 때 ${done.yolo ? "YOLO 가" : "카메라가"} 판정합니다.${alt ? ` (다른 색 기준 ${alt}장)` : ""}`,
  }[cur];
  const state = {
    cam: done.cam ? "켜짐" : "꺼짐", ref: done.ref ? "저장됨" : "없음", roi: done.roi ? `${rois.length}개` : "없음",
    alt: alt ? `${alt}장` : "선택", judge: done.judge ? "PASS 확인" : last && last.source === "시험" ? esc(last.text) : "아직",
    collect: done.collect ? "목표 채움" : y ? `${y.stats.usable}장` : "",
    train: y && y.training ? "학습 중" : done.train ? `모델 있음 (${y.model.map50})` : y && y.model ? "다시 학습 필요" : "아직",
    yolo: st.cfg.method === "yolo" ? (done.train ? "YOLO 사용 중" : "YOLO (모델 없어 OpenCV)") : "OpenCV 사용 중",
  };
  const key = JSON.stringify([cur, state, now]);
  if (VIS.stepKey === key) return;
  VIS.stepKey = key;
  $("#visStageA").textContent = basicDone ? "✓ 끝" : "";
  $("#visStageA").classList.toggle("ok", basicDone);
  $("#visStageB").textContent = done.yolo ? "✓ YOLO 사용 중" : basicDone ? "" : "A 를 먼저";
  $("#visStageB").classList.toggle("ok", done.yolo);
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
function visCounts(c) {
  if (c && VIS.asmN !== undefined && VIS.asmN !== (c.asm_ng || 0)) visCombo();   // 조립불량 사진이 늘거나 줄면 색 조합표 다시
  if (c) VIS.asmN = c.asm_ng || 0;
  const a = (VIS.st && VIS.st.alt_refs) || 0; $("#visCounts").textContent = `저장된 사진: 정상 ${c.normal} · NG ${c.ng} · 조립불량NG ${c.asm_ng || 0} · 판정불가 ${c.undecidable}` + (a ? ` · 추가 기준 ${a}장` : ""); }

// 실시간 화면 (12/22): data URL 을 img.src 에 계속 넣으면 WebView2 가 지난 사진 문자열을 안 버려 몇 시간에 8GB 까지 쌓임
// → 짧은 blob 주소로 넣고, 다음 장을 넣거나 화면을 비울 때 앞 장을 바로 버림
// 사진은 pywebview 다리(call)로 받아도 쌓이므로 비전 화면 서버(:8103)에서 바로 받음. 안 되면 예전처럼 call
// 실시간 사진은 <img> 가 주소로 바로 받음. blob 으로 받으면 WebView2 가 놓지 않아 2GB 한도에 걸려 화면이 검어짐 (12/22)
async function visGetFrame() {
  const im = $("#visImg"), cam = VIS.camSel, q = cam === "work" ? "?cam=2" : "?cam=1", B = "http://127.0.0.1:8103/vision/";
  const url = B + "frame.jpg" + q + "&t=" + Date.now(), ld = new Image();
  let shown = false, tm;
  ld.src = url;                                   // 다 받아 풀어 둔 뒤 화면 <img> 에 같은 주소를 줘서 깜빡이지 않게
  try { await Promise.race([ld.decode(), new Promise((_, no) => { tm = setTimeout(no, 3000); })]); shown = true; } catch (e) { ld.src = ""; }
  clearTimeout(tm);
  if (VIS.view !== "live" || cam !== VIS.camSel) return { ok: false };     // 받는 사이 카메라·보기를 바꿈
  if (shown) { const old = VIS.blobUrl; VIS.blobUrl = ""; im.src = url; if (old) URL.revokeObjectURL(old); }
  try {
    const m = await fetch(B + "frame.json" + q, { cache: "no-store", signal: AbortSignal.timeout(3000) });
    if (m.ok) { const r = await m.json(); r.shown = shown; if (shown || !r.has_img) return r; }
  } catch (e) { }
  return call("vision_frame");
}
function visLiveSrc(b64) {
  const im = $("#visImg"), old = VIS.blobUrl;
  VIS.blobUrl = "";
  if (b64) {
    const s = atob(b64), u = new Uint8Array(s.length);
    for (let i = 0; i < s.length; i++) u[i] = s.charCodeAt(i);
    im.src = VIS.blobUrl = URL.createObjectURL(new Blob([u], { type: "image/jpeg" }));
  } else im.removeAttribute("src");
  if (old) URL.revokeObjectURL(old);
}
async function visFrame() {
  const cam = VIS.camSel, r = await visGetFrame();
  if (VIS.view !== "live" || cam !== VIS.camSel || !r.ok) return;     // 받는 사이 카메라를 바꿨으면 버림
  const st = VIS.st || {};
  if (r.img || r.shown) {
    if (r.img) visLiveSrc(r.img);
    $("#visMsg").textContent = "";
    const zm = r.view && r.size && r.view[0] < r.size[0] ? ` · 확대 ${r.view.join("x")} (원본 그대로)` : "";
    $("#visInfo").textContent = `${r.size ? r.size.join("x") : ""}${zm} · 초당 ${r.fps}장 · 밝기 ${r.bright} · 하얗게 날아간 곳 ${r.sat_pct}% · 초점값 ${r.focus} (클수록 선명)`;
  } else {
    visLiveSrc("");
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
  if (VIS.refImg) { visLiveSrc(VIS.refImg); $("#visMsg").textContent = ""; }
  else { visLiveSrc(""); $("#visMsg").textContent = "기준 사진이 아직 없습니다"; visDraw(); }
}

function visAlignMsg() {
  const n = ((VIS.st && VIS.st.cfg && VIS.st.cfg.align_rects) || []).length;
  $("#visAlignMsg").textContent = n ? `컨베이어 ${n}곳 우선 + 배경으로 확인` : "컨베이어 기준 없음 → 배경으로 맞춤";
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
    const cf = (VIS.st && VIS.st.cam === "work" && VIS.st.cfg) || {};
    const gk = r.name === cf.guide_part ? "part" : r.name === cf.guide_hole ? "hole" : "";   // 놓는 위치 보정용 네모는 색·글자 따로
    const col = gk === "part" ? "#22d3ee" : gk === "hole" ? "#facc15" : !p ? "#3fa7ff" : p.ok ? "#33c27a" : "#f0514a";
    const [x, y, rw, rh] = [r.rect[0] * w, r.rect[1] * h, r.rect[2] * w, r.rect[3] * h];
    g.strokeStyle = col; g.lineWidth = gk ? 2.5 : 2; g.strokeRect(x, y, rw, rh); g.lineWidth = 2;
    const t = gk === "part" ? `보정: 부품 (${r.name})` : gk === "hole" ? `보정: 홈 (${r.name})` : `${i + 1} ${r.name}`;
    const ty = gk === "hole" ? y + rh - 18 : y;                 // 홈 글자는 아래쪽 (부품 글자와 안 겹치게)
    g.fillStyle = "rgba(0,0,0,.7)"; g.fillRect(x, ty, g.measureText(t).width + 8, 18);
    g.fillStyle = col; g.fillText(t, x + 4, ty + 14);
  });
  ((VIS.st && VIS.st.cfg && VIS.st.cfg.align_rects) || []).forEach(rc => {
    g.strokeStyle = "#22d3ee"; g.setLineDash([2, 3]); g.strokeRect(rc[0] * w, rc[1] * h, rc[2] * w, rc[3] * h); g.setLineDash([]);
    g.fillStyle = "rgba(0,0,0,.65)"; g.fillRect(rc[0] * w, rc[1] * h, 54, 16);
    g.fillStyle = "#22d3ee"; g.fillText("보정 기준", rc[0] * w + 3, rc[1] * h + 12);
  });
  const gl = VIS.st && VIS.st.cam === "work" && VIS.st.guide_last;          // 놓는 위치 보정: 찾은 부품·홈 (돌아간 네모)
  if (gl && gl.ok && VIS.view === "live") {                       // 못 찾았을 때 엉뚱한 자리는 안 그림
    const z = (VIS.st.cfg && VIS.st.cfg.zoom) || [0, 0, 1, 1];
    [["part", "#22d3ee"], ["hole", "#facc15"]].forEach(([k, col]) => {
      const b = gl[k] && gl[k].box; if (!b) return;
      const cx = (b[0] - z[0]) / z[2] * w, cy = (b[1] - z[1]) / z[3] * h, bw = b[2] / z[2] * w, bh = b[3] / z[3] * h;
      g.save(); g.translate(cx, cy); g.rotate(-b[4] * Math.PI / 180);
      g.strokeStyle = col; g.setLineDash([6, 3]); g.strokeRect(-bw / 2, -bh / 2, bw, bh); g.setLineDash([]);
      g.beginPath(); g.moveTo(-6, 0); g.lineTo(6, 0); g.moveTo(0, -6); g.lineTo(0, 6); g.stroke(); g.restore();
    });
  }
  if (VIS.drag) {
    const { a, b: c } = VIS.drag;
    g.strokeStyle = VIS.alignPick ? "#22d3ee" : VIS.zoomPick ? "#e040fb" : "#f0a020"; g.setLineDash([5, 4]);
    g.strokeRect(a[0] * w, a[1] * h, (c[0] - a[0]) * w, (c[1] - a[1]) * h);
    g.setLineDash([]);
  }
}
async function visSaveRois(rois, anchor) {
  const r = await call("vision_save", anchor === undefined ? { rois } : { rois, anchor });
  if (!r.ok) { toast(r.msg, "err"); visDraw(); return; }
  VIS.st = r; VIS.rois = r.cfg.rois; visRoiTable(); visDraw();
}
function visRoiTable() {
  const anc = (VIS.st && VIS.st.cfg && VIS.st.cfg.anchor) || "";
  const gc = (VIS.st && VIS.st.cam === "work" && VIS.st.cfg) || {}, gn = [gc.guide_part, gc.guide_hole].filter(Boolean);
  const shown = VIS.rois.filter(r => !gn.includes(r.name));           // 놓는 위치 보정용 네모는 '놓는 위치 보정' 탭에서만
  $("#visRois").innerHTML = shown.length ? `<tr><th></th><th>이름</th><th>까다롭기</th><th title="탱크처럼 다른 부품이 붙어 있는 큰 부품. 이것을 먼저 찾고 다른 부품은 여기에 붙여 찾음">기준(탱크)</th><th title="ST1에서 조립된 부위. 이 네모가 틀리면 NG 대신 조립불량 NG(PLC 4)로 보냄">ST1 조립</th><th></th></tr>` + VIS.rois.map((r, i) => gn.includes(r.name) ? "" :
    `<tr><td>${i + 1}</td><td><input data-rn="${i}" value="${esc(r.name)}" maxlength="30"></td><td><select data-rt="${i}" title="이 부품을 얼마나 까다롭게 볼지">${VIS_TOL.map(([k, t]) => `<option value="${k}" ${k === (r.tol || "mid") ? "selected" : ""}>${t}</option>`).join("")}</select></td><td style="text-align:center"><input type="checkbox" data-ra="${i}" ${r.name === anc ? "checked" : ""}></td><td style="text-align:center"><input type="checkbox" data-rs="${i}" ${r.asm ? "checked" : ""}></td><td><button class="btn" data-rd="${i}">삭제</button></td></tr>`).join("")
    : `<tr><td class="dim">아직 검사 네모가 없습니다${gn.length ? " (놓는 위치 보정 네모는 '놓는 위치 보정' 탭에)" : ""}</td></tr>`;
  visSteps();
  $$("#visRois [data-rn]").forEach(x => x.onchange = () => { const old = VIS.rois[Number(x.dataset.rn)].name;
    visSaveRois(VIS.rois.map((r, i) => i === Number(x.dataset.rn) ? { ...r, name: x.value } : r), old === anc ? x.value : undefined); });
  $$("#visRois [data-ra]").forEach(x => x.onchange = async () => {
    const r = await act("vision_save", { anchor: x.checked ? VIS.rois[Number(x.dataset.ra)].name : "" });
    if (r.ok) VIS.st = r;
    visRoiTable();
  });
  $$("#visRois [data-rt]").forEach(x => x.onchange = () => visSaveRois(VIS.rois.map((r, i) => i === Number(x.dataset.rt) ? { ...r, tol: x.value } : r)));
  $$("#visRois [data-rs]").forEach(x => x.onchange = () => visSaveRois(VIS.rois.map((r, i) => i === Number(x.dataset.rs) ? { ...r, asm: x.checked } : r)));
  $$("#visRois [data-rd]").forEach(x => x.onclick = () => visSaveRois(VIS.rois.filter((_, i) => i !== Number(x.dataset.rd))));
}
const VIS_LBL = [["ok", "정상"], ["missing", "빠짐"], ["shifted", "틀어짐"]];
function visResult(r) {
  const key = `${r.sample || ""}|${r.time}|${r.source}`;
  if (VIS.resKey === key) return;                       // 같은 결과면 다시 그리지 않음 (라벨 고르는 중 덮지 않게)
  VIS.resKey = key;
  if (r.sample) visRecent();                           // 방금 판정 사진을 '최근 판정 사진' 맨 앞에
  const lab = r.labels || [];
  const rows = (r.parts || []).map((p, i) => `<tr><td>${esc(p.name)}</td><td style="color:var(--${p.ok ? "ok" : "err"})">${p.ok ? "정상" : esc(p.why)}</td><td>${p.diff_pct}${p.diff_pct === "-" ? "" : "%"}</td><td>${p.score ?? "-"}</td><td>${p.dx}, ${p.dy}</td>` +
    (r.sample ? `<td><select data-lb="${i}">${VIS_LBL.map(([k, t]) => `<option value="${k}" ${k === lab[i] ? "selected" : ""}>${t}</option>`).join("")}</select></td>` : "") + `</tr>`).join("");
  $("#visResult").innerHTML = `<div class="vis-res r${r.result}"><b>${esc(r.text)}</b> <span class="small dim">${esc(r.time)} · ${esc(r.source)}${r.opencv ? " · OpenCV " + esc(r.opencv) : ""}</span><div>${esc(r.msg)}</div>` +
    (rows ? `<table class="list"><tr><th>부품</th><th>결과</th><th>다른 면적</th><th>모양 일치</th><th>위치 차이</th>${r.sample ? "<th>학습 라벨</th>" : ""}</tr>${rows}</table>` : "") +
    (r.sample && rows ? `<div class="row small"><span class="dim" id="visLblMsg">${r.reviewed ? "라벨 확인함" : "라벨은 판정 결과로 미리 채움 - 틀리면 고르세요"}</span><div class="spacer"></div><button class="btn" id="visLblShow" title="이 판정 사진은 'AI 학습' 탭의 [모은 사진 보기]에 들어감 (정상/NG 버튼 사진과 따로)">이 사진 보기</button><button class="btn" id="visLblOk">라벨 맞음</button></div>` : "") + `</div>`;
  $$("#visResult [data-lb]").forEach(x => x.onchange = async () => {
    const q = await call("vision_label", r.sample, Number(x.dataset.lb), x.value);
    if (!q.ok) { toast(q.msg, "err"); return; }
    $("#visLblMsg").textContent = "라벨 고침 · 확인함";
    visYolo();
  });
  const sh = $("#visLblShow");
  if (sh) sh.onclick = async () => {                 // 시험 판정 사진 → AI 학습 탭 '모은 사진'
    visTab("train"); $("#visDsBox").open = true; await visDataset();
    const fg = $(`#visDs [data-ds="${r.sample}"]`);
    if (fg) { fg.scrollIntoView({ block: "center" }); fg.classList.add("hl"); setTimeout(() => fg.classList.remove("hl"), 2500); }
  };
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
  const s = r.stats, rois = (c && c.rois) || [];
  const bar = (n, goal) => `<div class="vis-bar"><i class="${n >= goal ? "full" : ""}" style="width:${Math.min(100, 100 * n / goal)}%"></i></div><span>${n}/${goal}</span>`;
  $("#visYolo").innerHTML = rois.length
    ? `<div class="vis-bars">${rois.map((x, i) => {
        const g = k => s.classes[`${i + 1}_${k}`] || 0;
        return `<b>${esc(x.name)}</b><span>정상</span>${bar(g("ok"), YOLO_GOAL.ok)}<span></span><span>빠짐</span>${bar(g("missing"), YOLO_GOAL.missing)}<span></span><span class="dim">틀어짐</span><span class="dim">${g("shifted")}장 (많이 없어도 됨)</span><span></span>`;
      }).join("")}</div><p class="dim">모은 사진 ${s.total}장 · 학습에 쓸 수 있는 ${s.usable}장 · 라벨 확인 ${s.reviewed}장. 빠질 일이 없는 부품(본체 등)은 빠짐 0장이어도 됩니다.</p>`
    : `<p class="dim">먼저 3번에서 부품 네모를 그리세요</p>`;
  const m = r.model;
  r.model_ok = !!(m && JSON.stringify(m.classes) === JSON.stringify(r.classes));
  $("#visModel").innerHTML = (m ? `<p>지금 모델: ${esc(m.base || "")} · ${esc(m.trained)} · 사진 ${m.images}장 · 맞힌 정도(mAP50) <b>${m.map50}</b> <span class="dim">(1에 가까울수록 좋음)</span></p>` +
      (r.model_ok ? "" : `<p style="color:var(--warn)">부품 네모가 모델과 달라 다시 학습해야 합니다</p>`) : `<p class="dim">${esc(r.model_error)}</p>`) +
    (r.env_ok ? "" : `<p style="color:var(--err)">학습 환경이 없습니다 (${esc(r.env)})</p>`) + (r.training ? `<p><b>학습 중…</b> 아래 기록이 3초마다 바뀝니다</p>` : "");
  $("#visTrainLog").textContent = r.log || "";
  VIS.y = r;
  visSteps();
  return r;
}
function visFillForm() {
  const c = VIS.st && VIS.st.cfg; if (!c) return;
  $("#visCam").innerHTML = `<label>해상도<select id="visRes">${VIS.st.resolutions.map(([w, h]) => `<option value="${w}x${h}" ${w === c.width ? "selected" : ""}>${w} x ${h}</option>`).join("")}</select></label>
    <label title="${esc(c.cam_name || "")}">카메라 번호<input type="number" id="visIndex" min="0" max="9" value="${c.index}"></label>
    <label class="chk"><input type="checkbox" id="visAuto" ${c.autostart ? "checked" : ""}>Studio 켤 때 카메라도 켜기</label>` +
    (c.cam_name ? `<p class="note">장치: ${esc(c.cam_name)} · PC를 다시 켜 번호가 바뀌어도 이 이름으로 찾아 엽니다</p>` : "");
  $("#visAlign").checked = !!c.align;
  visAlignMsg();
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
