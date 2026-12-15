# INDY_STUDIO_FILE kind=program
# -*- coding: utf-8 -*-
# 프로젝트 탭 '움직임 순서'에서 자동 생성한 파일입니다. 직접 고치면 다음 저장 때 덮어씁니다.
# PT["이름"] = 프로젝트 교시점, IO["이름"] = 프로젝트 신호 주소 (실행할 때 채워짐)

PROGRAM = {"name": "SEQ_JOB201_TANK_INSERT_WHITE", "kind": "program", "created": "2026-12-15T13:51:38", "project": "K2 ST2", "robot": "R2", "description": "탱크 투입 흰색 (새 JOB 201): 포켓 파워팩 → 슬라이드 → 탱크"}


def build(p):
    p.comment("JOB 201 탱크 투입 [흰색]: 쌓기 포켓의 파워팩 들기 → 슬라이드 → 슬라이드 끝 다시 집기 → 탱크 삽입 (TANK_INSERT 카메라 보정) → HOME")
    p.home()
    p.speed(vel=60.0, acc=60.0)
    p.comment("슬라이드 끝이 비어 있어야 함 (파워팩이 남아 있으면 3초 뒤 오류로 멈춤)")
    p.wait_di(IO["SLIDE_END"], False, timeout=3.0, label="SLIDE_END")
    p.comment("3) 쌓기 포켓의 파워팩 전체 → 노란 슬라이드")
    p.movej(PT["PACK_PICK_WHITE"], dz=100.0, label="PACK_PICK_WHITE 진입100 (관절)")
    p.movel(PT["PACK_PICK_WHITE"], label="PACK_PICK_WHITE")
    p.vacuum("on")
    p.wait(0.5)
    p.movel(p.approach(PT["PACK_PICK_WHITE"], 100.0), label="PACK_PICK_WHITE 진입100")
    p.movej(PT["SLIDE_PLACE_1"], dz=100.0, label="SLIDE_PLACE_1 진입100 (관절)")
    p.movel(PT["SLIDE_PLACE_1"], label="SLIDE_PLACE_1")
    p.vacuum("off")
    p.movej(PT["SLIDE_PLACE_1"], dz=100.0, label="SLIDE_PLACE_1 진입100 (관절)")
    p.comment("4) 끝 센서 도착 확인 → 다시 집기")
    p.wait_di(IO["SLIDE_END"], True, timeout=10.0, label="SLIDE_END")
    p.movej(PT["SLIDE_END_PICK"], dz=100.0, label="SLIDE_END_PICK 진입100 (관절)")
    p.movel(PT["SLIDE_END_PICK"], label="SLIDE_END_PICK")
    p.vacuum("on")
    p.wait(0.5)
    p.movel(p.approach(PT["SLIDE_END_PICK"], 100.0), label="SLIDE_END_PICK 진입100")
    p.comment("5) 탱크 후방 개구부로 수직 하강")
    p.movel(p.approach(PT["TANK_INSERT"], 100.0), label="TANK_INSERT 진입100")
    p.movel(PT["TANK_INSERT"], label="TANK_INSERT")
    p.vacuum("off")
    p.movel(p.approach(PT["TANK_INSERT"], 100.0), label="TANK_INSERT 진입100")
    p.comment("6) HOME 복귀 → ROBOT_CLEAR=1 → PLC 역이동·Camera1 검사")
    p.home()
