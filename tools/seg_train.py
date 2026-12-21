"""
넣기 보정 YOLO-seg 다시 학습 (Studio 비전 → AI 학습 탭 [넣기 보정 학습 시작] 이 yolo_venv 로 실행)
    D:\\HSJ\\Project\\yolo_venv\\Scripts\\python.exe tools/seg_train.py --vision vision_work --epochs 15
1. 학습 사진 = 기본 세트(vision_work/seg/base_ds: Dan 이 4점 찍은 정답 사진 + 옮긴 사진, 12/17)
             + [잘 들어감] 으로 표시한 넣기에서 잰 사진(guide_photos, 넣기 전 45초 안)을 지금 모델로 자동 라벨 (두 개 다 0.6 넘게 찾은 것만)
2. 지금 모델(insert_seg.pt)에서 이어 학습 (또는 고른 모델), 에폭마다 저장
3. 에폭마다 ONNX 로 바꿔 검증 세트(넣은 자리 정답 세트, 사람 라벨)에서 '팩-홈 차이' 오차(mm)를 재고, 가장 좋은 것을 고름
4. 지금 모델보다 좋을 때만 바꿔 넣음 (옛 모델은 seg/이전_시각/ 에 보관).
   바꾸면 높이별 '맞았을 때 값'을 정답 세트로 다시 내고, 버튼으로 배운 색 조합별 값은 두 모델 차이만큼 옮김
"""
import argparse
import glob
import json
import os
import shutil
import sys
import time
from datetime import datetime, timedelta

import cv2
import numpy as np

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from core import vision_seg as S          # noqa: E402

PXMM = (5.35, 4.425)
AUTO_CONF = 0.6
AUTO_MAX = 800


def say(*a):
    print(*a, flush=True)


def polys(p):
    hl, hr, pl, pr = p

    def rect(a, b, k):
        w = float(np.hypot(b[0] - a[0], b[1] - a[1]))
        return [a, b, [b[0], b[1] - k * w], [a[0], a[1] - k * w]]
    return rect(hl, hr, 0.75), rect(pl, pr, 0.55)


def write_label(path, pts, crop):
    x0, y0, cw, ch = crop
    with open(path, "w") as fp:
        for c, poly in enumerate(polys(pts)):
            fp.write(str(c) + " " + " ".join(f"{min(max((x - x0) / cw, 0), 1):.5f} {min(max((y - y0) / ch, 0), 1):.5f}" for x, y in poly) + "\n")


class Cand(S.SegModel):
    def __init__(self, vision_dir, onnx):
        super().__init__(vision_dir)
        self.path = onnx


def evaluate(model, base, meta, crop):
    """검증 세트: 사람 라벨 대비 팩-홈 차이 오차 (mm) → (중앙, 90%, 못찾음 수)"""
    x0, y0, cw, ch = crop
    errs, miss = [], 0
    for stem, v in meta.items():
        if v["split"] != "val":
            continue
        im = cv2.imread(os.path.join(base, "images", "val", stem + ".jpg"))
        if im is None:
            continue
        full = np.full((720, 1280, 3), 114, np.uint8)
        full[y0:y0 + ch, x0:x0 + cw] = im
        r = model.find(full)
        if "hole" not in r or "pack" not in r:
            miss += 1
            continue
        po = S.offsets(r)
        p = v["pts"]
        lo = S.offsets({"hole": {"corners": [p[0], p[1]]}, "pack": {"corners": [p[2], p[3]]}})
        errs.append(float(np.hypot((po[0] - lo[0]) / PXMM[0], (po[1] - lo[1]) / PXMM[1])))
    if not errs:
        return 99.0, 99.0, miss
    e = np.array(errs)
    # 모델마다 일정하게 밀리는 값은 '맞았을 때 값'이 빼 주므로, 퍼짐(치우침 뺀 오차)으로 비교
    return float(np.median(e)), float(np.percentile(e, 90)), miss


def auto_items(vd, model, out, crop):
    """[잘 들어감] 넣기의 재기 사진 → 지금 모델로 자동 라벨"""
    ic, gp = os.path.join(vd, "insert_check"), os.path.join(vd, "guide_photos")
    oks = []
    for j in glob.glob(os.path.join(ic, "*.json")):
        try:
            with open(j, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            continue
        if d.get("label") == "ok" and d.get("time") and not d.get("mixed"):      # 색 섞인 팩은 학습 제외 (12/21)
            oks.append(datetime.fromisoformat(d["time"][:19]))
    photos = []
    for f in os.listdir(gp) if os.path.isdir(gp) else []:
        if not f.endswith(".jpg") or "못찾음" in f:
            continue
        try:
            t = datetime.strptime(f[:15], "%Y%m%d_%H%M%S")
        except ValueError:
            continue
        if any(timedelta(0) <= ok - t <= timedelta(seconds=45) for ok in oks):
            photos.append(f)
    photos = sorted(set(photos))[-AUTO_MAX:]
    os.makedirs(os.path.join(out, "images", "train"), exist_ok=True)
    os.makedirs(os.path.join(out, "labels", "train"), exist_ok=True)
    x0, y0, cw, ch = crop
    n = 0
    for f in photos:
        im = cv2.imread(os.path.join(gp, f))
        if im is None:
            continue
        r = model.find(im)
        if "hole" not in r or "pack" not in r or min(r["hole"]["conf"], r["pack"]["conf"]) < AUTO_CONF:
            continue
        stem = "auto_" + f[:-4]
        cv2.imwrite(os.path.join(out, "images", "train", stem + ".jpg"), im[y0:y0 + ch, x0:x0 + cw], [cv2.IMWRITE_JPEG_QUALITY, 95])
        write_label(os.path.join(out, "labels", "train", stem + ".txt"), list(r["hole"]["corners"]) + list(r["pack"]["corners"]), crop)
        n += 1
    return len(oks), len(photos), n


def pack_color(img, pack_corners):
    (lx, ly), (rx, ry) = pack_corners
    x0, x1 = int(lx) + 20, int(rx) - 20
    y1 = int(min(ly, ry)) - 5
    y0 = y1 - 50
    if x1 - x0 < 10 or y0 < 0:
        return None
    hsv = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(float)
    if ((hsv[:, 0] > 95) & (hsv[:, 0] < 130) & (hsv[:, 1] > 120)).mean() > 0.25:
        return "blue"
    return "white" if np.median(hsv[:, 2]) > 150 else "black"


def gt_targets(vd, model):
    """넣은 자리 정답 세트(ref_h json, 넣은 Z<150)에서 높이별·팩 색별 '맞았을 때 값'"""
    vals = {}
    for j in glob.glob(os.path.join(vd, "ref_h", "*.json")):
        try:
            with open(j, encoding="utf-8") as f:
                z = json.load(f)
        except Exception:
            continue
        if not z.get("inserted") or z["inserted"][2] > 150:
            continue
        stem = os.path.basename(j)[:-5]
        for h in (50, 35, 20):
            p = os.path.join(vd, "ref_extra", stem + ".png") if h == 50 else os.path.join(vd, "ref_h", f"{stem}@{h}.png")
            im = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR) if os.path.exists(p) else None
            if im is None:
                continue
            r = model.find(im)
            if "hole" not in r or "pack" not in r:
                continue
            o = S.offsets(r)
            for k in ("all", pack_color(im, r["pack"]["corners"])):
                if k:
                    vals.setdefault((h, k), []).append(o)
    tg = {str(h): [round(float(np.median([v[i] for v in vals[(h, "all")]])), 2) for i in range(3)] for h in (50, 35, 20) if (h, "all") in vals}
    bp = {}
    for (h, k), v in vals.items():
        if k != "all" and len(v) >= 2:
            bp.setdefault(k, {})[str(h)] = [round(float(np.median([x[i] for x in v])), 2) for i in range(3)]
    return tg, bp, {f"{h}_{k}": len(v) for (h, k), v in vals.items()}


def pick_device(start, imgsz):
    """GPU 를 쓸지: CUDA 가 되고, 남은 GPU 메모리 1 GB 이상이고, 같은 계산(사진 4장 앞뒤 계산)이 CPU 보다 1.5배 넘게 빠를 때만"""
    try:
        import torch
    except Exception as e:
        return False, f"CPU (torch 없음: {e})"
    if not torch.cuda.is_available():
        return False, "CPU (쓸 수 있는 GPU 없음)"
    try:
        name = torch.cuda.get_device_name(0)
        free, total = torch.cuda.mem_get_info(0)
        if free < 1.0e9:
            return False, f"CPU ({name} 남은 메모리 {free / 1e9:.1f} GB 라 부족)"
        from ultralytics import YOLO

        def bench(dev, n=3):
            net = YOLO(start).model.to(dev).train()
            for p_ in net.parameters():
                p_.requires_grad_(True)
            x = torch.rand(4, 3, imgsz, imgsz, device=dev)
            ts = []
            for i in range(n + 1):
                if dev != "cpu":
                    torch.cuda.synchronize()
                t = time.time()
                out = net(x)
                loss = sum(o.float().mean() for o in (out if isinstance(out, (list, tuple)) else [out]) if hasattr(o, "mean"))
                loss.backward()
                if dev != "cpu":
                    torch.cuda.synchronize()
                if i:
                    ts.append(time.time() - t)
            del net, x
            return float(np.median(ts))
        tg = bench("cuda")
        torch.cuda.empty_cache()
        tc = bench("cpu", 2)
        k = tc / max(tg, 1e-6)
        if k >= 1.5:
            return True, f"GPU {name} (CPU 보다 {k:.1f}배 빠름: 4장 {tg:.2f}s / CPU {tc:.2f}s)"
        return False, f"CPU ({name} 가 {k:.1f}배라 득이 적음)"
    except Exception as e:
        return False, f"CPU (GPU 확인 실패: {str(e)[:120]})"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vision", default="vision_work")
    ap.add_argument("--epochs", type=int, default=15)
    ap.add_argument("--model", default="", help="비우면 지금 넣기 모델(insert_seg.pt)에서 이어 학습. 예: yolo26n-seg.pt / yolo26s-seg.pt / yolo11n-seg.pt")
    a = ap.parse_args()
    vd = os.path.abspath(a.vision)
    seg = os.path.join(vd, "seg")
    base = os.path.join(seg, "base_ds")
    info_p = os.path.join(seg, "insert_seg.json")
    with open(info_p, encoding="utf-8") as f:
        info = json.load(f)
    crop = info["crop"]
    imgsz = int(info["imgsz"])
    with open(os.path.join(base, "meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    st = time.strftime("%Y%m%d_%H%M%S")
    work = os.path.join(seg, "train", st)
    os.makedirs(work, exist_ok=True)

    old = S.SegModel(vd)
    if not old.ok():
        say("지금 모델을 못 읽음:", old.error)
        return 1
    say("1/4 학습 사진 모으기")
    n_ok, n_ph, n_auto = auto_items(vd, old, os.path.join(work, "auto"), crop)
    n_base = sum(1 for v in meta.values() if v["split"] == "train")
    say(f"   기본 세트 {n_base}장 + [잘 들어감] {n_ok}번의 재기 사진 {n_ph}장 중 자동 라벨 {n_auto}장 · 검증(정답 세트) {sum(1 for v in meta.values() if v['split'] == 'val')}장")
    yaml = os.path.join(work, "data.yaml")
    tr = [os.path.join(base, "images", "train").replace("\\", "/")]
    if n_auto:
        tr.append(os.path.join(work, "auto", "images", "train").replace("\\", "/"))
    with open(yaml, "w", encoding="utf-8") as f:
        f.write("train:\n" + "".join(f"  - {p}\n" for p in tr) + f"val: {os.path.join(base, 'images', 'val').replace(chr(92), '/')}\nnames:\n  0: hole\n  1: pack\n")

    from ultralytics import YOLO
    start = a.model or os.path.join(seg, "insert_seg.pt")
    kw = dict(data=yaml, epochs=a.epochs, imgsz=imgsz, workers=0, project=work, name="run", exist_ok=True,
              overlap_mask=False, hsv_h=0.3, hsv_s=0.7, hsv_v=0.5, fliplr=0.5, flipud=0.0, degrees=2, translate=0.08, scale=0.15,
              mosaic=0.3, close_mosaic=min(5, a.epochs), patience=max(5, a.epochs), plots=False, lr0=0.002 if not a.model else 0.005,
              save_period=1, verbose=False)
    use_gpu, why = pick_device(start, imgsz)        # 12/17 Dan: 득이 있을 때만 GPU
    say("   장치: " + why)
    done_ = False
    if use_gpu:
        say("2/4 학습 (GPU, 에폭마다 저장)")
        try:
            YOLO(start).train(device=0, batch=4, **kw)
            done_ = True
        except Exception as e:                      # GPU 메모리 부족 등 → CPU 로 처음부터
            say(f"   GPU 학습 실패({str(e)[:120]}) → CPU 로 다시")
            shutil.rmtree(os.path.join(work, "run"), ignore_errors=True)
    if not done_:
        say("2/4 학습 (CPU, 에폭마다 저장)")
        YOLO(start).train(device="cpu", batch=8, **kw)
    wdir = os.path.join(work, "run", "weights")
    cands = sorted(glob.glob(os.path.join(wdir, "epoch*.pt")), key=lambda p: int(os.path.basename(p)[5:-3])) + \
        [p for p in (os.path.join(wdir, "best.pt"), os.path.join(wdir, "last.pt")) if os.path.exists(p)]

    say("3/4 에폭마다 검증 (정답 세트, 사람 라벨 대비 팩-홈 차이 mm)")
    o_med, o_p90, o_miss = evaluate(old, base, meta, crop)
    say(f"   지금 모델: 중앙 {o_med:.2f} mm, 90% {o_p90:.2f} mm, 못찾음 {o_miss}")
    best = None
    for p in cands:
        try:
            onnx = YOLO(p).export(format="onnx", imgsz=imgsz, opset=17, simplify=True, verbose=False)
        except Exception as e:
            say("   내보내기 실패", os.path.basename(p), e)
            continue
        med, p90, miss = evaluate(Cand(vd, onnx), base, meta, crop)
        say(f"   {os.path.basename(p)}: 중앙 {med:.2f} mm, 90% {p90:.2f} mm, 못찾음 {miss}")
        score = (miss, p90 + med)
        if best is None or score < best[0]:
            best = (score, p, onnx, med, p90, miss)
    if best is None:
        say("결과: 쓸 만한 모델이 없어 그대로 둠")
        return 1
    _, bp_, bonnx, med, p90, miss = best
    better = miss <= o_miss and med + p90 < o_med + o_p90 - 0.02
    say(f"4/4 가장 좋은 것 {os.path.basename(bp_)}: 중앙 {med:.2f} / 90% {p90:.2f} mm (지금 {o_med:.2f} / {o_p90:.2f})")
    if not better:
        say("결과: 지금 모델보다 낫지 않아 그대로 둠 (사진이 더 쌓이면 다시)")
        return 0

    keep = os.path.join(seg, "이전_" + st)
    os.makedirs(keep, exist_ok=True)
    for n in ("insert_seg.onnx", "insert_seg.pt", "insert_seg.json", "target_log.jsonl"):
        if os.path.exists(os.path.join(seg, n)):
            shutil.copy2(os.path.join(seg, n), os.path.join(keep, n))
    new = Cand(vd, bonnx)
    new.ok()
    o_tg, o_bp, _ = info.get("targets") or {}, info.get("targets_by_pack") or {}, None
    tg, bpk, tn = gt_targets(vd, new)
    if not tg:
        say("결과: 새 모델로 정답 세트를 못 재서 그대로 둠")
        return 1
    # 버튼으로 배운 색 조합별 값: 같은 정답 세트에서 두 모델이 낸 값의 차이만큼 옮김
    def shift(pack, h):
        a_, b_ = (o_bp.get(pack) or {}).get(h) or o_tg.get(h), (bpk.get(pack) or {}).get(h) or tg.get(h)
        return (b_[0] - a_[0], b_[1] - a_[1]) if a_ and b_ else (0.0, 0.0)
    logp = os.path.join(seg, "target_log.jsonl")
    if os.path.exists(logp):
        rows = []
        with open(logp, encoding="utf-8") as f:
            for x in f:
                if x.strip():
                    r = json.loads(x)
                    d = shift(r.get("combo", "/").split("/")[0], str(r["h"]))
                    r["dx"], r["dy"] = round(r["dx"] + d[0], 2), round(r["dy"] + d[1], 2)
                    rows.append(r)
        with open(logp, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    info.update(model_ver=S.model_version(seg, info)[0] + 1, applied_at=time.strftime("%Y-%m-%dT%H:%M:%S"))      # 학습 표: v2, v3 … 와 새 모델 이후 개수
    info.update(targets=tg, targets_by_pack=bpk, targets_n=tn, model_from=st, model_eval={"median_mm": round(med, 2), "p90_mm": round(p90, 2), "miss": miss,
                "before": {"median_mm": round(o_med, 2), "p90_mm": round(o_p90, 2), "miss": o_miss}, "auto_labels": n_auto})
    shutil.copy2(bp_, os.path.join(seg, "insert_seg.pt"))
    tmp = os.path.join(seg, "insert_seg.onnx.tmp")
    shutil.copy2(bonnx, tmp)
    os.replace(tmp, os.path.join(seg, "insert_seg.onnx"))
    with open(info_p, "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    S.rebuild_targets(vd)
    say(f"결과: 새 모델로 바꿈 (옛 모델은 seg\\이전_{st}). 다음 재기부터 새 모델을 씁니다")
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
