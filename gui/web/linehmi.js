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
  if (b2) b2.onclick = async () => { const r = await call("line_hmi_browser"); if (!r.ok) $("#lhMsg").textContent = "⚠ " + r.msg; };
});
