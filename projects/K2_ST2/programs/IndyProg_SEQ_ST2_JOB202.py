# INDY_STUDIO_FILE kind=program
# -*- coding: utf-8 -*-
# 프로젝트 탭 '움직임 순서'에서 자동 생성한 파일입니다. 직접 고치면 다음 저장 때 덮어씁니다.
# PT["이름"] = 프로젝트 교시점, IO["이름"] = 프로젝트 신호 주소 (실행할 때 채워짐)

PROGRAM = {"name": "SEQ_ST2_JOB202", "kind": "program", "created": "2026-12-04T14:08:59", "project": "K2 ST2", "robot": "R2", "description": "덮개 얹기"}


def build(p):
    p.comment("JOB 202 ENGINE_COVER_ASSEMBLY (Camera1 PASS 후 팔레트가 ST2로 돌아온 뒤)")
    p.home()
    p.speed(vel=30.0, acc=30.0)
    p.movej(PT["COVER_PICK"], dz=100.0, label="COVER_PICK 진입100 (관절)")
    p.movel(PT["COVER_PICK"], label="COVER_PICK")
    p.vacuum("on")
    p.movel(p.approach(PT["COVER_PICK"], 100.0), label="COVER_PICK 진입100")
    p.movel(p.approach(PT["COVER_PLACE"], 100.0), label="COVER_PLACE 진입100")
    p.movel(PT["COVER_PLACE"], label="COVER_PLACE")
    p.vacuum("off")
    p.movel(p.approach(PT["COVER_PLACE"], 100.0), label="COVER_PLACE 진입100")
    p.home()
