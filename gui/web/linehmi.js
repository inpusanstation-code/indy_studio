// [통합 HMI] 탭 — line_hmi 서버(이 PC :8100)를 켜고 화면을 보여 준다. 다른 PC는 브라우저로 같은 주소.
let LH_URL = "";
// 다른 PC용 주소: 마우스로 긁을 수 있고(.addr) 옆 [복사] 버튼으로도 복사 (12/21)
async function copyText(t) {
  try { await navigator.clipboard.writeText(t); return true; } catch (e) { }
  const a = document.createElement("textarea");
  a.value = t; a.style.cssText = "position:fixed;opacity:0"; document.body.appendChild(a); a.select();
  let ok = false; try { ok = document.execCommand("copy"); } catch (e) { }
  a.remove(); return ok;
}
function showAddr(el, label, ...urls) {
  el.replaceChildren(label + " ", ...urls.flatMap((url, i) => {
    const s = document.createElement("span"), b = document.createElement("button");
    s.className = "addr"; s.textContent = url;
    b.className = "btn addrcopy"; b.textContent = "복사"; b.title = "주소 복사";
    b.onclick = async () => { b.textContent = await copyText(url) ? "복사됨" : "복사 실패"; setTimeout(() => { b.textContent = "복사"; }, 1500); };
    return [i ? " · 지금 IP: " : "", s, " ", b];
  }));
}
async function lhOpen(reload) {
  const f = $("#lhFrame");
  if (f.src && !reload) return;
  $("#lhMsg").textContent = "통합 HMI 켜는 중…";
  const r = await call("line_hmi_open");
  if (!r.ok) { $("#lhMsg").textContent = "⚠ " + r.msg; return; }
  $("#lhMsg").textContent = "";
  LH_URL = r.url;
  showAddr($("#lhUrl"), "다른 PC 브라우저:", "http://192.168.3.37:8102/studio.html?go=hmi", ...(r.lan || []).map(u => u + "/"));   // IP가 고정인 .36 이 지금 Studio 주소로 넘겨 줌
  f.src = r.url + "/?t=" + Date.now();
}
document.addEventListener("DOMContentLoaded", () => {
  const b1 = $("#lhReload"), b2 = $("#lhBrowser");
  if (b1) b1.onclick = () => lhOpen(true);
  const b3 = $("#lhRestart");
  if (b3) b3.onclick = async () => {
    if (!confirm("통합 HMI 서버를 끄고 다시 켭니다.\n돌고 있는 시나리오는 멈추고, PLC10 연결이 30초쯤 끊겼다가 다시 붙습니다.")) return;
    b3.disabled = true; $("#lhMsg").textContent = "서버 다시 켜는 중…";
    const r = await call("line_hmi_restart");
    b3.disabled = false;
    if (!r.ok) { $("#lhMsg").textContent = "⚠ " + r.msg; return; }
    $("#lhMsg").textContent = "다시 켬 (끈 것: " + r.killed + ")";
    $("#lhFrame").src = ""; lhOpen(true);
  };
  if (b2) b2.onclick = async () => { const r = await call("line_hmi_browser"); if (!r.ok) $("#lhMsg").textContent = "⚠ " + r.msg; };
});

// [비전 녹화] 탭 (12/21) — 통합 HMI 서버(:8100)의 /rec/ 녹화 목록·재생 화면
async function recOpen(reload) {
  const f = $("#recFrame");
  if (f.src && !reload) return;
  $("#recMsg").textContent = "통합 HMI 서버 확인 중…";
  const r = await call("line_hmi_open");
  if (!r.ok) { $("#recMsg").textContent = "⚠ " + r.msg; return; }
  showAddr($("#recMsg"), "다른 PC 브라우저:", "http://192.168.3.37:8102/rec.html", ...(r.lan || []).map(u => u + "/rec/"));   // IP가 고정인 .36 이 지금 Studio 주소로 넘겨 줌
  f.src = r.url + "/rec/?t=" + Date.now();
}
document.addEventListener("DOMContentLoaded", () => { const b = $("#recReload"); if (b) b.onclick = () => recOpen(true); });
