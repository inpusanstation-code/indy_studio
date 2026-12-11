// [통합 HMI] 탭 — line_hmi 서버(이 PC :8100)를 켜고 화면을 보여 준다. 다른 PC는 브라우저로 같은 주소.
let LH_URL = "";
async function lhOpen(reload) {
  const f = $("#lhFrame");
  if (f.src && !reload) return;
  $("#lhMsg").textContent = "통합 HMI 켜는 중…";
  const r = await call("line_hmi_open");
  if (!r.ok) { $("#lhMsg").textContent = "⚠ " + r.msg; return; }
  $("#lhMsg").textContent = "";
  LH_URL = r.url;
  $("#lhUrl").textContent = "다른 PC 브라우저: " + ((r.lan || []).join("  ") || r.url);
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
