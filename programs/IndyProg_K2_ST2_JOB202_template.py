# INDY_STUDIO_FILE kind=program
# -*- coding: utf-8 -*-
# Indy Studio 동작 프로그램 (Import 가능). build(p) 안의 명령이 순서대로 실행됩니다.
# movej 위치 = 관절각[deg] J1~J6 / movel 위치 = [X,Y,Z mm, U,V,W deg] (Base 기준)
# 사용 가능: p.movej p.movel p.home p.do p.gripper p.vacuum p.wait p.wait_di
#            p.plc_write p.wait_plc p.comment p.speed p.offset, for/if/range, math

PROGRAM = {'name': 'K2_ST2_JOB202_덮개',
 'kind': 'program',
 'created': '2026-12-02T00:47:32',
 'robot_model': 'Indy7',
 'description': 'K2 ST2 JOB 202 ENGINE_COVER_ASSEMBLY 템플릿. 교시 전: HOME만 실행.',
 'commands': 5}

P = {
}


def build(p):
    p.comment('[교시 전 템플릿] Camera1 PASS와 ST2 작업 위치 복귀 뒤 PLC가 요청')
    p.comment('1) ST2 공급·쌓기 판의 덮개 포켓 접근 → 18×18 평면 흡착 (v14 덮개는 흡착 높이 0.1 mm 낮춤)')
    p.comment('2) 개구부 위 갑판 테두리에 얹기 → 흡착 끄기 (덮개 자석이 냉각팩 자석에 붙음)')
    p.comment('3) SAFE_RETREAT: HOME 복귀')
    p.home()
