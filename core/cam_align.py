"""
작업 자리 카메라를 손으로 맞출 때 보는 화면 (2026-12-21 Dan 요청). 보기만 함: 로봇·PLC·설정·정답 사진은 안 건드림
- 비전 화면 서버(vision_http)의 /vision/align → 통합 HMI(8100)가 중계하므로 HMI PC 들에서도 열림
- 카메라가 움직였다는 알림이 떠 있으면 작업 카메라 네모(boxes.json?cam=2)에도 화살표·남은 양을 넣음 (.36 현장 HMI 카메라 창)
- 보는 사람이 있을 때만 잼
"""
from __future__ import annotations

import json
import threading
import time

try:
    import cv2
    import numpy as np
except Exception:                 # pragma: no cover
    cv2 = np = None

from .cam_watch import shift

OK_MM, OK_DEG = 1.5, 0.3           # 초록: 넣기가 잘 되던 때(약 1.3 mm)와 같은 정도
NEAR_MM, NEAR_DEG = 3.0, 1.0       # 노랑


class Aligner:
    """source() → (지금 화면, 정답 사진, 홈·부품 네모, px_per_mm). 화면을 못 받으면 예외"""

    def __init__(self, source):
        self.source = source
        self.s = {"n": 0, "ok": False, "why": "시작하는 중"}
        self._page = self._box = 0.0             # 마지막으로 본 시각 (맞춤 화면 / 카메라 창)
        self._ref, self._ref_jpg, self._ref_n = None, b"", 0
        self._hist = []
        self._lock = threading.Lock()
        self._on = False

    def _wake(self):
        with self._lock:
            if not self._on:
                self._on = True
                threading.Thread(target=self._loop, daemon=True, name="cam_align").start()

    def _loop(self):
        self._hist = []
        while True:
            t = time.time()
            with self._lock:
                if t - max(self._page, self._box) > 6:       # 보는 사람이 없음 → 끝
                    self._on = False
                    return
            self.measure()
            every = 0.25 if t - self._page < 6 else 1.2       # 카메라 창(네모 1.5초마다)만 보면 천천히
            time.sleep(max(0.05, every - (time.time() - t)))

    def measure(self):
        try:
            f, ref, rois, ppm = self.source()
            if ref is not None and ref is not self._ref:
                self._ref_jpg = cv2.imencode(".jpg", cv2.resize(ref, (960, 540)))[1].tobytes()
                self._ref, self._ref_n, self._hist = ref, self._ref_n + 1, []
            m = shift(ref, f, rois, ppm)
            if m["ok"]:
                self._hist = (self._hist + [(m["dx"], m["dy"], m["rot"], m["scale"])])[-3:]
                dx, dy, rot, sc = (float(x) for x in np.median(np.array(self._hist), 0))
                mm = float(np.hypot(dx, dy)) / ppm
                r = {"ok": True, "x": round(dx / ppm, 1), "y": round(dy / ppm, 1), "mm": round(mm, 1), "rot": round(rot, 2),
                     "scale": round((sc - 1) * 100, 1), "good": mm <= OK_MM and abs(rot) <= OK_DEG}
            else:
                self._hist, r = [], {"ok": False, "why": m["why"]}
        except Exception:  # noqa: BLE001
            self._hist, r = [], {"ok": False, "off": True, "why": "작업 카메라 화면을 못 받음 (카메라가 켜져 있는지 확인)"}
        self.s = dict(r, n=self.s["n"] + 1, t=time.time(), ref=self._ref_n)

    def json(self) -> bytes:
        self._page = time.time()
        self._wake()
        return json.dumps(self.s, ensure_ascii=False).encode()

    def ref_jpg(self) -> bytes:
        return self._ref_jpg

    def boxes(self) -> list:
        """카메라 창에 그릴 안내 (좌표 0~1). 막 켜져서 아직 못 쟀으면 빈 목록"""
        self._box = time.time()
        self._wake()
        d = self.s
        if not d["ok"] or time.time() - d.get("t", 0) > 6:
            return []
        near = d["mm"] <= NEAR_MM and abs(d["rot"]) <= NEAR_DEG
        col = "#3ddc84" if d["good"] else "#ffc21f" if near else "#ff5a4d"
        ln = []
        if d["good"]:
            ln.append(f"맞음 (남은 차이 {d['mm']:.1f} mm)")
        else:
            ln.append(f"카메라 맞추기: 남은 차이 {d['mm']:.1f} mm")
            if abs(d["y"]) >= 0.5:
                ln.append(("↑ 뒤쪽 라인으로 " if d["y"] < 0 else "↓ 앞쪽으로 ") + f"{abs(d['y']):.1f} mm")
            if abs(d["x"]) >= 0.5:
                ln.append(("← 바닥 쪽으로 " if d["x"] < 0 else "→ 노란 스티커 쪽으로 ") + f"{abs(d['x']):.1f} mm")
            if abs(d["rot"]) >= 0.2:
                ln.append(("반시계로 " if d["rot"] < 0 else "시계로 ") + f"{abs(d['rot']):.1f}° 돌리기 (위에서 볼 때)")
        o = [{"pts": [[0.005, 0.01], [0.995, 0.01], [0.995, 0.99], [0.005, 0.99]], "col": col, "w": 5}]
        o += [{"pts": [[0.02, 0.04 + 0.075 * i], [0.021, 0.04 + 0.075 * i]], "col": col, "w": 1, "label": t} for i, t in enumerate(ln)]
        if d["mm"] > OK_MM:                      # 화살표 (화면 비율 16:9)
            L = float(np.hypot(d["x"], d["y"]))
            ux, uy, n = d["x"] / L, d["y"] / L, min(0.36, 0.08 + L * 0.018)
            p = [(0, -.012), (n - .06, -.012), (n - .06, -.04), (n, 0), (n - .06, .04), (n - .06, .012), (0, .012)]
            o.append({"pts": [[round(.5 + (a * ux - b * uy) * 9 / 16, 4), round(.5 + a * uy + b * ux, 4)] for a, b in p], "col": "#ffd23d", "w": 4})
        return o


PAGE = """<!doctype html><html lang=ko><meta charset=utf-8><meta name=viewport content="width=device-width"><title>작업 카메라 맞추기</title><style>
*{box-sizing:border-box}body{margin:0;background:#14171c;color:#eee;font:16px 'Malgun Gothic',sans-serif;height:100vh;display:flex;overflow:hidden}
#v{flex:1;position:relative;display:flex;align-items:center;justify-content:center;min-width:0}#b{position:relative;width:min(100%,calc(100vh*16/9));aspect-ratio:16/9}
#b img{position:absolute;inset:0;width:100%;height:100%}#b svg{position:absolute;inset:0;width:100%;height:100%}
#s{width:350px;padding:18px;background:#1d2128;display:flex;flex-direction:column;gap:12px;overflow:auto}
#st{border-radius:10px;padding:14px;text-align:center;font-size:30px;font-weight:700;background:#555}
.r{display:flex;justify-content:space-between;align-items:center;background:#272c35;border-radius:10px;padding:10px 14px}.r b{font-size:21px;text-align:right}.r span{color:#aeb6c2;white-space:nowrap}#b i{position:absolute;font-style:normal;font-weight:700;background:#000b;padding:4px 10px;border-radius:6px}
#mm{font-size:66px;font-weight:800;text-align:center;line-height:1}small{color:#aeb6c2;line-height:1.5}button{font:inherit;padding:9px;border:0;border-radius:8px;background:#38404d;color:#fff;cursor:pointer}button.on{background:#2f6fd6}input{width:100%}
@media(max-width:1100px){#s{width:290px;padding:10px;gap:8px}#mm{font-size:46px}#st{font-size:22px;padding:9px}.r{padding:7px 10px}.r b{font-size:17px}small{font-size:12px}#b i{font-size:13px}}</style><div id=v><div id=b><img id=live alt=""><img id=ref src=align_ref.jpg style="opacity:.45"><svg viewBox="0 0 1280 720"><defs><marker id=h viewBox="0 0 10 10" refX=7 refY=5 markerWidth=4 markerHeight=4 orient=auto-start-reverse><path d="M0 0L10 5L0 10z" fill="#ffd23d"/></marker></defs>
<rect x=4 y=4 width=1272 height=712 fill=none stroke-width=10 id=fr stroke="#555"/><line id=ar x1=640 y1=360 x2=640 y2=360 stroke="#ffd23d" stroke-width=14 marker-end="url(#h)" visibility=hidden /></svg><i style="top:2%;left:50%;transform:translateX(-50%)">↑ 뒤쪽 라인</i><i style="bottom:2%;left:50%;transform:translateX(-50%)">↓ 앞쪽</i><i style="left:1.5%;top:48%">← 바닥 쪽</i><i style="right:1.5%;top:48%">노란 스티커 쪽 →</i></div></div>
<div id=s><div id=st>준비 중</div><div id=mm>-</div>
<div style="font-weight:700">카메라를 이렇게 움직이세요</div>
<div class=r><span>앞뒤</span><b id=y>-</b></div><div class=r><span>좌우</span><b id=x>-</b></div><div class=r><span>돌리기</span><b id=rot>-</b></div>
<div class=r><span>높이</span><b id=sc>-</b></div>
<div><small>정답 사진 겹치기</small><input type=range id=op min=0 max=100 value=45></div><button id=bl>번갈아 보기 (흔들리면 안 맞은 것)</button>
<small>노란 화살표 = 카메라를 움직일 방향, 숫자 = 남은 양입니다. 돌리는 방향은 위에서 내려다본 방향입니다. 카메라가 기울어진 것이면 옮기지 말고 렌즈가 화살표 쪽을 보게 기울이세요. 1.5 mm·0.3° 안이면 초록이 됩니다. 고정 나사를 다 조인 뒤에 한 번 더 보세요.<br>가운데 부품은 달라도 됩니다. 바닥, 흰 프레임, 노란 스티커가 겹치면 맞은 것입니다.</small></div>
<script>
const $=i=>document.getElementById(i);let bl=0,k=0,lastN=-1,lastT=0,refN=0;
$('op').oninput=()=>{bl=0;$('bl').className='';$('ref').style.opacity=$('op').value/100};
$('bl').onclick=()=>{bl=!bl;$('bl').className=bl?'on':'';if(!bl)$('ref').style.opacity=$('op').value/100};
setInterval(()=>{if(bl){k=!k;$('ref').style.opacity=k?1:0}},500);
const mv=(v,a,b,u,z)=>Math.abs(v)<z?'맞음':(v<0?a:b)+' '+Math.abs(v).toFixed(1)+u;
function bad(t){$('st').textContent=t;$('st').style.background='#8a5a00';$('fr').setAttribute('stroke','#8a5a00');for(const i of['mm','x','y','rot','sc'])$(i).textContent='-';$('ar').setAttribute('visibility','hidden')}
async function go(){try{const d=await(await fetch('align.json',{cache:'no-store'})).json();
 if(d.n!==lastN){lastN=d.n;lastT=Date.now();$('live').src='live2.jpg?'+d.n;if(!$('ref').naturalWidth||d.ref!==refN){refN=d.ref;$('ref').src='align_ref.jpg?'+d.n}}
 if(Date.now()-lastT>3000)bad('화면이 멈춤');
 else if(!d.ok){bad(d.why);if(d.off)$('live').removeAttribute('src')}
 else{const c=d.good?'#1f9d55':d.mm<=3&&Math.abs(d.rot)<=1?'#b98500':'#c0392b';$('st').textContent=d.good?'맞음':d.mm<=3&&Math.abs(d.rot)<=1?'거의 맞음':'더 맞추세요';$('st').style.background=c;$('fr').setAttribute('stroke',c);
 $('mm').textContent=d.mm.toFixed(1)+' mm';$('x').textContent=mv(d.x,'← 바닥 쪽으로','→ 노란 스티커 쪽으로',' mm',.5);$('y').textContent=mv(d.y,'↑ 뒤쪽 라인으로','↓ 앞쪽으로',' mm',.5);
 $('rot').textContent=mv(d.rot,'↺ 반시계로','↻ 시계로','°',.2);$('sc').textContent=Math.abs(d.scale)<1?'맞음':d.scale>0?'조금 올리기 ('+d.scale+' % 커 보임)':'조금 내리기 ('+-d.scale+' % 작아 보임)';
 const L=Math.hypot(d.x,d.y),z=Math.min(300,60+L*14)/(L||1),a=$('ar');a.setAttribute('visibility',L>1.5?'visible':'hidden');a.setAttribute('x2',640+d.x*z);a.setAttribute('y2',360+d.y*z)}
}catch(e){bad('Studio 연결 안 됨')}setTimeout(go,150)}go()</script></html>"""
