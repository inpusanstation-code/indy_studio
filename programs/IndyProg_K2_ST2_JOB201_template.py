# INDY_STUDIO_FILE kind=program
# -*- coding: utf-8 -*-
# Indy Studio 동작 프로그램 (Import 가능). build(p) 안의 명령이 순서대로 실행됩니다.
# movej 위치 = 관절각[deg] J1~J6 / movel 위치 = [X,Y,Z mm, U,V,W deg] (Base 기준)
# 사용 가능: p.movej p.movel p.home p.do p.gripper p.vacuum p.wait p.wait_di
#            p.plc_write p.wait_plc p.comment p.speed p.offset, for/if/range, math

PROGRAM = {'name': 'K2_ST2_JOB201_파워팩',
 'kind': 'program',
 'created': '2026-12-02T00:47:32',
 'robot_model': 'Indy7',
 'description': 'K2 ST2 JOB 201 POWERPACK_ASSEMBLY_AND_INSERT 템플릿. 교시 전: HOME만 실행.',
 'commands': 10}

P = {
}


def build(p):
    p.comment('[교시 전 템플릿] 아래 순서로 교시점을 넣고 이 comment들을 동작으로 바꾸세요')
    p.comment('ST2 공급·쌓기 판(2026-11-20, origin/main 241a79b): 엔진은 사람이 쌓기 포켓에 놓음, 툴=흡착 Ø15(p.vacuum)')
    p.comment('1) 변속기 공급 포켓 흡착 → 쌓기 포켓 엔진 오목 자리 위 약 2.3 mm에서 흡착 끄기')
    p.comment('2) 냉각팩 공급 포켓 흡착 → 변속기 오목 자리 위에서 흡착 끄기')
    p.comment('3) 냉각팩 흡착 자리(Ø19.6)로 파워팩 전체를 들어 노란 슬라이드 끝에서 약 100 mm 위에 놓기 (줄 끝+100 mm, 최대 3개)')
    p.comment('4) 슬라이드 끝 센서 도착 확인(p.wait_di 또는 p.wait_plc, 신호 TBD) → 툴 축을 슬라이드 바닥에 수직으로 기울여 다시 흡착')
    p.comment('5) 전차 방향으로 돌려 선체 후방 개구부로 수직 하강 → 트레이 바닥에 놓기')
    p.comment('6) SAFE_RETREAT: HOME 복귀 (ROBOT_CLEAR=1 이 되어야 PLC가 Camera1 역이동 시작)')
    p.comment('※ 1~3(미리 쌓기·줄 세우기)을 JOB 밖 대기 동작으로 뺄지는 팀 결정 대기(A/B안)')
    p.home()
