# INDY_STUDIO_FILE kind=program
# -*- coding: utf-8 -*-
# 프로젝트 탭 '움직임 순서'에서 자동 생성한 파일입니다. 직접 고치면 다음 저장 때 덮어씁니다.
# PT["이름"] = 프로젝트 교시점, IO["이름"] = 프로젝트 신호 주소 (실행할 때 채워짐)

PROGRAM = {"name": "SEQ_JOB201_TANK_INSERT", "kind": "program", "created": "2026-12-15T13:45:03", "project": "K2 ST2", "robot": "R2", "description": "탱크 투입 (새 JOB 201): 슬라이드 끝 파워팩 → 탱크, 카메라 보정"}


def build(p):
    p.comment("JOB 201 탱크 투입: 슬라이드 끝의 파워팩 집기 → 탱크 후방 개구부에 삽입 (TANK_INSERT 카메라 보정 포함) → HOME")
    p.home()
    p.speed(vel=60.0, acc=60.0)
    p.comment("사전조립(JOB 200)된 파워팩이 슬라이드 끝에 있어야 함 (없으면 3초 뒤 오류로 멈춤)")
    p.wait_di(IO["SLIDE_END"], True, timeout=3.0, label="SLIDE_END")
    p.movej(PT["SLIDE_END_PICK"], dz=100.0, label="SLIDE_END_PICK 진입100 (관절)")
    p.movel(PT["SLIDE_END_PICK"], label="SLIDE_END_PICK")
    p.vacuum("on")
    p.movel(p.approach(PT["SLIDE_END_PICK"], 100.0), label="SLIDE_END_PICK 진입100")
    p.comment("5) 탱크 후방 개구부로 수직 하강")
    p.movel(p.approach(PT["TANK_INSERT"], 100.0), label="TANK_INSERT 진입100")
    p.movel(PT["TANK_INSERT"], label="TANK_INSERT")
    p.vacuum("off")
    p.movel(p.approach(PT["TANK_INSERT"], 100.0), label="TANK_INSERT 진입100")
    p.comment("6) HOME 복귀 → PLC 역이동·Camera1 검사")
    p.home()
