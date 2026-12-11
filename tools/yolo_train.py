"""
YOLO 학습 (기본 YOLO26n, 없으면 YOLO11n) (Studio 비전 탭 [학습 시작] 이 별도 환경으로 실행)
    D:\\HSJ\\Project\\yolo_venv\\Scripts\\python.exe tools/yolo_train.py --data vision_data/dataset --out vision_data/yolo --classes '["1_ok",...]'
- 라벨(지금 부품 네모 수와 맞는 사진)만 골라 train/val(8:2)로 나눠 학습, CPU.
- 끝나면 best.pt 를 ONNX 로 내보내 out/model.onnx + model.json(클래스 목록·시각·결과) 로 바꿔 넣음.
  Studio 는 model.onnx 가 바뀐 것을 보고 다음 판정부터 새 모델을 씀.
"""
import argparse
import json
import os
import random
import shutil
import sys
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--classes", required=True)
    ap.add_argument("--epochs", type=int, default=60)
    ap.add_argument("--model", default="yolo26n.pt", help="yolo26n.pt / yolo11n.pt / yolov8n.pt")
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--reviewed", action="store_true", help="사람이 확인한 사진만")
    a = ap.parse_args()
    names = json.loads(a.classes)
    nparts = len(names) // 2
    meta_dir = os.path.join(a.data, "meta")
    items = []
    for n in sorted(os.listdir(meta_dir)):
        if not n.endswith(".json"):
            continue
        with open(os.path.join(meta_dir, n), encoding="utf-8") as f:
            m = json.load(f)
        s = n[:-5]
        if len(m.get("parts", [])) != nparts or not m["parts"] or (a.reviewed and not m.get("reviewed")):
            continue
        img, lbl = os.path.join(a.data, "images", s + ".jpg"), os.path.join(a.data, "labels", s + ".txt")
        if os.path.exists(img) and os.path.exists(lbl):
            items.append((img, lbl))
    print(f"학습에 쓸 사진 {len(items)}장, 클래스 {len(names)}개", flush=True)
    if len(items) < 10:
        print("사진이 10장보다 적어 학습하지 않습니다", flush=True)
        return 2
    work = os.path.join(a.out, "work")
    shutil.rmtree(work, ignore_errors=True)
    random.Random(0).shuffle(items)
    nval = max(2, len(items) // 5)
    for part, lst in (("val", items[:nval]), ("train", items[nval:])):
        for sub in ("images", "labels"):
            os.makedirs(os.path.join(work, sub, part), exist_ok=True)
        for img, lbl in lst:
            shutil.copy2(img, os.path.join(work, "images", part, os.path.basename(img)))
            shutil.copy2(lbl, os.path.join(work, "labels", part, os.path.basename(lbl)))
    yaml = os.path.join(work, "data.yaml")
    with open(yaml, "w", encoding="utf-8") as f:
        f.write(f"path: {work}\ntrain: images/train\nval: images/val\nnames:\n")
        for i, n in enumerate(names):
            f.write(f"  {i}: {n}\n")
    from ultralytics import YOLO
    t0 = time.time()
    used = a.model
    try:
        model = YOLO(used)
    except Exception as e:                 # 설치된 ultralytics 가 YOLO26 을 모르면
        print(f"{used} 를 못 씀 ({e}) → yolo11n.pt", flush=True)
        used = "yolo11n.pt"
        model = YOLO(used)
    print(f"모델: {used}", flush=True)
    # 위치 틀어짐을 배워야 하므로 좌우·상하 뒤집기·큰 이동 증강은 끔
    model.train(data=yaml, epochs=a.epochs, imgsz=a.imgsz, device="cpu", batch=8, workers=0, project=work, name="run",
                exist_ok=True, fliplr=0.0, flipud=0.0, translate=0.02, scale=0.1, mosaic=0.0, degrees=0.0,
                patience=20, plots=False, verbose=False)
    best = os.path.join(work, "run", "weights", "best.pt")
    m2 = YOLO(best)
    metrics = m2.val(data=yaml, imgsz=a.imgsz, device="cpu", plots=False, verbose=False)
    onnx = m2.export(format="onnx", imgsz=a.imgsz, opset=12, simplify=False, dynamic=False)
    tmp = os.path.join(a.out, "model.onnx.tmp")
    shutil.copy2(onnx, tmp)
    info = {"classes": names, "base": used, "trained": time.strftime("%Y-%m-%d %H:%M:%S"), "images": len(items),
            "epochs": a.epochs, "minutes": round((time.time() - t0) / 60, 1),
            "map50": round(float(metrics.box.map50), 3), "map50_95": round(float(metrics.box.map), 3)}
    with open(os.path.join(a.out, "model.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(a.out, "model.onnx"))
    shutil.copy2(best, os.path.join(a.out, "best.pt"))
    print(f"학습 끝: mAP50 {info['map50']} ({info['minutes']}분) → model.onnx", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
