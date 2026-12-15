# INDY_STUDIO_FILE kind=program
# -*- coding: utf-8 -*-
# 프로젝트 탭 '움직임 순서'에서 자동 생성한 파일입니다. 직접 고치면 다음 저장 때 덮어씁니다.
# PT["이름"] = 프로젝트 교시점, IO["이름"] = 프로젝트 신호 주소 (실행할 때 채워짐)

PROGRAM = {"name": "SEQ_JOB200_PACK_WHITE", "kind": "program", "created": "2026-12-15T13:45:03", "project": "K2 ST2", "robot": "R2", "description": "파워팩 사전조립 흰색 (JOB 200): 쌓기 포켓에 쌓아 두기"}


def build(p):
    p.comment("JOB 200 사전조립 [흰색]: 엔진 → 변속기 → 냉각팩을 쌓기 포켓에 쌓아 두고 HOME (파워팩은 포켓에서 대기, 탱크·슬라이드 안 씀)")
    p.home()
    p.speed(vel=60.0, acc=60.0)
    p.comment("0) 엔진 → 쌓기 포켓")
    p.movej(PT["ENGINE_PICK_WHITE"], dz=100.0, label="ENGINE_PICK_WHITE 진입100 (관절)")
    p.movel(PT["ENGINE_PICK_WHITE"], label="ENGINE_PICK_WHITE")
    p.vacuum("on")
    p.movel(p.approach(PT["ENGINE_PICK_WHITE"], 100.0), label="ENGINE_PICK_WHITE 진입100")
    p.movej(PT["ENGINE_PLACE_WHITE"], dz=100.0, label="ENGINE_PLACE_WHITE 진입100 (관절)")
    p.movel(PT["ENGINE_PLACE_WHITE"], label="ENGINE_PLACE_WHITE")
    p.vacuum("off")
    p.movel(p.approach(PT["ENGINE_PLACE_WHITE"], 100.0), label="ENGINE_PLACE_WHITE 진입100")
    p.comment("1) 변속기 → 엔진 위")
    p.movej(PT["TRANS_PICK_WHITE"], dz=100.0, label="TRANS_PICK_WHITE 진입100 (관절)")
    p.movel(PT["TRANS_PICK_WHITE"], label="TRANS_PICK_WHITE")
    p.vacuum("on")
    p.movel(p.approach(PT["TRANS_PICK_WHITE"], 100.0), label="TRANS_PICK_WHITE 진입100")
    p.movej(PT["TRANS_PLACE_WHITE"], dz=100.0, label="TRANS_PLACE_WHITE 진입100 (관절)")
    p.movel(PT["TRANS_PLACE_WHITE"], label="TRANS_PLACE_WHITE")
    p.vacuum("off")
    p.movel(p.approach(PT["TRANS_PLACE_WHITE"], 100.0), label="TRANS_PLACE_WHITE 진입100")
    p.comment("2) 냉각팩 → 변속기 위")
    p.movej(PT["COOL_PICK_WHITE"], dz=100.0, label="COOL_PICK_WHITE 진입100 (관절)")
    p.movel(PT["COOL_PICK_WHITE"], label="COOL_PICK_WHITE")
    p.vacuum("on")
    p.movel(p.approach(PT["COOL_PICK_WHITE"], 100.0), label="COOL_PICK_WHITE 진입100")
    p.movej(PT["COOL_PLACE_WHITE"], dz=100.0, label="COOL_PLACE_WHITE 진입100 (관절)")
    p.movel(PT["COOL_PLACE_WHITE"], label="COOL_PLACE_WHITE")
    p.vacuum("off")
    p.movel(p.approach(PT["COOL_PLACE_WHITE"], 100.0), label="COOL_PLACE_WHITE 진입100")
    p.comment("HOME 복귀 → DONE")
    p.home()
