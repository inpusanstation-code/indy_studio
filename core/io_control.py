"""
툴 IO (공압 그리퍼 / 진공 흡착)
- 실제 DO 번호와 지연시간은 RobotConfig.tool 에서 설정
- DCP3 시그니처: set_do([(address, bool), ...])  ← 기존 코드의 set_do(idx, val) 버그 수정
"""
import time

from .log import LOG


def gripper(robot, action: str):
    t = robot.cfg.tool
    if action == "close":
        if t.double_solenoid:
            robot.set_do(t.gripper_open_do, False)
            time.sleep(0.05)
        robot.set_do(t.gripper_close_do, True)
        time.sleep(t.gripper_close_delay)
    elif action == "open":
        robot.set_do(t.gripper_close_do, False)
        if t.double_solenoid:
            time.sleep(0.05)
            robot.set_do(t.gripper_open_do, True)
        time.sleep(t.gripper_open_delay)
    else:
        raise ValueError(f"gripper action: {action}")
    LOG.info(robot.rid, f"그리퍼 {action}")


def vacuum(robot, action: str):
    t = robot.cfg.tool
    if action == "on":
        if t.use_blow:
            robot.set_do(t.blow_do, False)
            time.sleep(0.05)
        robot.set_do(t.vacuum_do, True)
        time.sleep(t.vacuum_delay)
    elif action == "off":
        robot.set_do(t.vacuum_do, False)
        if t.use_blow:
            robot.set_do(t.blow_do, False)
        time.sleep(t.vacuum_delay)
    elif action == "blow":
        robot.set_do(t.vacuum_do, False)
        if t.use_blow:
            time.sleep(0.05)
            robot.set_do(t.blow_do, True)
            time.sleep(t.blow_time)
            robot.set_do(t.blow_do, False)
    else:
        raise ValueError(f"vacuum action: {action}")
    LOG.info(robot.rid, f"진공 {action}")
