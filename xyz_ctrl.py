import time
import msvcrt
import random
from lygion_devs_py.lydevs_sdk import *

portHandler = PortHandler('COM38') #ex) Windows: "COM1"   Linux: "/dev/ttyUSB0" Mac: "/dev/tty.usbserial-*"

packetHandler = TTLSDClass(portHandler)
nodeHandler = NodeClass(portHandler)
groupSyncRead = GroupSyncRead(packetHandler, LY_TTLSD_PRESENT_POSITION_L, 4)

# Open port
if portHandler.openPort():
    print("Succeeded to open the port")
else:
    print("Failed to open the port")
    quit()

# Set port baudrate 1000000
if portHandler.setBaudRate(1000000):
    print("Succeeded to change the baudrate")
else:
    print("Failed to change the baudrate")
    quit()

X_ID = 11
Y_ID = 13
Z_ID = 14

MM_2_STEPS = 1600 / 10

NODE_ID = 21


'''
=== 机器参数 ===
用来存储十字光标对准模具A基准点的位置
[2]位置用于存储触点接触PCB后，Z轴抬起1000步之后的位置
'''
init_position = [2848, 11430, 11100]
move_to_position = [2848, 11430, 11100]

'''
=== 机器参数 ===
用于存储工具正对第一个PCB的位置
'''
tool_init_position = [4998, 6430, 11100]

'''
用于存储工具正对最后一个PCB的位置
'''
tool_last_position = [18745, 40331, 11100]

'''
=== PCB JSON ===
基准点与第一个PCB的相对位置(mm)
以基准点为原点来定义
'''
pcb_to_cursor = [11.487, 15.788]

'''
=== PCB JSON ===
PCB 卡具信息
'''
SETS_X_NUM = 1
SETS_Y_NUM = 2
SETS_X_MM = 0
SETS_Y_MM = 110

PCB_X_NUM = 5
PCB_Y_NUM = 5
PCB_X_MM = 17.589
PCB_Y_MM = 14.776

# 第一个 PCB 和 最后一个 PCB 的相对位置
pcb_model_mm = [70.356, 169.104]
pcb_model_steps = [int(pcb_model_mm[0] * MM_2_STEPS), int(pcb_model_mm[1] * MM_2_STEPS)]




'''
用于设置十字光标与烧录触点的相对位置
定义方式：十字光标为坐标原点，按照机器人坐标定则定义烧录触点的位置
'''
cursor_to_tool_position = [tool_init_position[0] - init_position[0], tool_init_position[1] - init_position[1]]

'''
工具下沉距离
'''
TOOL_DOWN = 1000

'''
当前下载操作的失败品坐标
'''
failed_products = []

'''
用于设置微调步幅
'''
stepper_resolution = 2

# 三轴电机的软件位置范围。机械结构的实际安全行程如果更小，建议再按
# 各轴的实际行程分别设置限位，避免撞到机械端点。
MIN_POSITION = 0
MAX_POSITION = 65534
FINE_STEP = stepper_resolution
FAST_STEP = 50
CTRL_SPEED = 500


def cursor_light_ctrl(cmd):
    if cmd == 1:
        nodeHandler.pwmCtl(NODE_ID, 1, 1000)
    elif cmd == 0:
        nodeHandler.pwmCtl(NODE_ID, 1, 0)


def back_to_zero():
    packetHandler.SetMode(X_ID, 1)
    packetHandler.SetMode(Y_ID, 1)
    packetHandler.SetMode(Z_ID, 1)

    packetHandler.WriteSpec(X_ID, -80, 30, 150)
    packetHandler.WriteSpec(Y_ID, -80, 30, 150)
    packetHandler.WriteSpec(Z_ID, -80, 30, 150)

    while True:
        x_present_position, x_present_speed, x_comm_result, x_error = packetHandler.ReadPosSpeed(X_ID)
        y_present_position, y_present_speed, y_comm_result, y_error = packetHandler.ReadPosSpeed(Y_ID)
        z_present_position, z_present_speed, z_comm_result, z_error = packetHandler.ReadPosSpeed(Z_ID)
        print(f"x_comm_result: {x_comm_result}, y_comm_result: {y_comm_result}, z_comm_result: {z_comm_result}")
        if x_comm_result == -7 and y_comm_result == -7 and z_comm_result == -7:
            break

    packetHandler.SetMode(X_ID, 0)
    packetHandler.SetMode(Y_ID, 0)
    packetHandler.SetMode(Z_ID, 0)

    packetHandler.SyncWritePosEx(X_ID, init_position[0], 500, 30, 200)
    packetHandler.SyncWritePosEx(Y_ID, init_position[1], 500, 30, 200)
    packetHandler.SyncWritePosEx(Z_ID, init_position[2], 500, 30, 200)
    packetHandler.groupSyncWrite.txPacket()
    packetHandler.groupSyncWrite.clearParam()


def xyz_basic_step_ctrl(X_STEP, Y_STEP, Z_STEP):
    """将三个轴的新目标位置放入同一个同步写入数据包。"""
    packetHandler.SyncWritePosEx(X_ID, X_STEP, CTRL_SPEED, 30, 200)
    packetHandler.SyncWritePosEx(Y_ID, Y_STEP, CTRL_SPEED, 30, 200)
    packetHandler.SyncWritePosEx(Z_ID, Z_STEP, CTRL_SPEED, 30, 200)
    packetHandler.groupSyncWrite.txPacket()
    packetHandler.groupSyncWrite.clearParam()


def get_init_position():
    """通过终端按键微调 XYZ 位置，并返回退出时的目标位置。"""
    global move_to_position

    key_movements = {
        "w": (1, 1),   # Y+
        "s": (1, -1),  # Y-
        "a": (0, -1),  # X-
        "d": (0, 1),   # X+
        "r": (2, -1),  # Z-
        "f": (2, 1),   # Z+
    }
    step = FINE_STEP

    print("\nXYZ 手动调整")
    print("W/S: Y+/Y-  A/D: X-/X+  R/F: Z-/Z+")
    print(f"T: 微调/快速切换  Q: 保存当前位置并退出  范围: {MIN_POSITION}~{MAX_POSITION}")

    def show_position():
        mode = "微调" if step == FINE_STEP else "快速"
        print(
            f"\r模式: {mode:<4} 步长: {step:<4} "
            f"X: {move_to_position[0]:<5} "
            f"Y: {move_to_position[1]:<5} "
            f"Z: {move_to_position[2]:<5}",
            end="",
            flush=True,
        )

    show_position()
    try:
        while True:
            key = msvcrt.getwch().lower()

            if key == "q":
                print("\n位置调整完成。")
                return move_to_position.copy()

            if key == "t":
                step = FAST_STEP if step == FINE_STEP else FINE_STEP
                show_position()
                continue

            if key not in key_movements:
                continue

            axis, direction = key_movements[key]
            old_position = move_to_position[axis]
            new_position = max(
                MIN_POSITION,
                min(MAX_POSITION, old_position + direction * step),
            )
            if new_position == old_position:
                print("\a", end="", flush=True)
                continue

            move_to_position[axis] = new_position
            try:
                xyz_basic_step_ctrl(*move_to_position)
            except Exception:
                # 通信失败时恢复内存中的目标位置，避免显示值与实际命令不符。
                move_to_position[axis] = old_position
                raise
            show_position()
    except KeyboardInterrupt:
        print("\n位置调整已中止。")
        return move_to_position.copy()


def set_current_position_as_zero():
    """将当前 XY 位置设置为步进电机的原点。"""
    packetHandler.reOfsCal(X_ID, 0)
    packetHandler.reOfsCal(Y_ID, 0)


def get_calibrated_pcb_offset(set_x, set_y, pcb_x, pcb_y):
    """返回指定 PCB 相对首块 PCB 的校准后 XY 步数。"""
    model_x = int(
        pcb_x * PCB_X_MM * MM_2_STEPS
        + set_x * SETS_X_MM * MM_2_STEPS
    )
    model_y = int(
        pcb_y * PCB_Y_MM * MM_2_STEPS
        + set_y * SETS_Y_MM * MM_2_STEPS
    )

    model_diagonal_x, model_diagonal_y = pcb_model_steps
    diagonal_length_squared = (
        model_diagonal_x ** 2 + model_diagonal_y ** 2
    )
    if diagonal_length_squared == 0:
        raise ValueError("pcb_model_steps 不能是零向量")

    actual_diagonal_x = tool_last_position[0] - tool_init_position[0]
    actual_diagonal_y = tool_last_position[1] - tool_init_position[1]

    # 复数比值形式的二维相似变换：
    # [actual_x]   [ scale*cos  -scale*sin ] [model_x]
    # [actual_y] = [ scale*sin   scale*cos ] [model_y]
    # 它会同时修正卡具旋转和对角线长度的统一比例误差。
    scale_cos = (
        actual_diagonal_x * model_diagonal_x
        + actual_diagonal_y * model_diagonal_y
    ) / diagonal_length_squared
    scale_sin = (
        actual_diagonal_y * model_diagonal_x
        - actual_diagonal_x * model_diagonal_y
    ) / diagonal_length_squared

    calibrated_x = scale_cos * model_x - scale_sin * model_y
    calibrated_y = scale_sin * model_x + scale_cos * model_y
    return calibrated_x, calibrated_y


def get_calibrated_tool_xy(set_x, set_y, pcb_x, pcb_y):
    """返回指定 PCB 的烧录触点绝对 XY 坐标。"""
    offset_x, offset_y = get_calibrated_pcb_offset(
        set_x, set_y, pcb_x, pcb_y
    )
    return (
        int(round(tool_init_position[0] + offset_x)),
        int(round(tool_init_position[1] + offset_y)),
    )


def move_to_every_pcb():
    failed_products.clear()

    for sx in range(0, SETS_X_NUM):
        for sy in range(0, SETS_Y_NUM):
            # 为每块拼版下载程序
            for ix in range(0, PCB_X_NUM):
                _, first_pcb_y = get_calibrated_tool_xy(sx, sy, ix, 0)
                move_to_position[1] = first_pcb_y - 1600
                xyz_basic_step_ctrl(move_to_position[0], move_to_position[1], move_to_position[2])
                waiting_for_stop()
                for iy in range(0, PCB_Y_NUM):
                    move_to_position[0], move_to_position[1] = (
                        get_calibrated_tool_xy(sx, sy, ix, iy)
                    )
                    move_to_position[2] = init_position[2]

                    print(f"sets({sx}, {sy})   downloading_pcb({ix}, {iy})")

                    xyz_basic_step_ctrl(move_to_position[0], move_to_position[1], move_to_position[2])
                    waiting_for_stop()
                    xyz_basic_step_ctrl(move_to_position[0], move_to_position[1], move_to_position[2]+TOOL_DOWN)
                    waiting_for_stop()
                    if not download_status():
                        failed_products.append([sx, sy, ix, iy])
                        print(f"下载失败产品：[{sx}, {sy}, {ix}, {iy}]")
                    xyz_basic_step_ctrl(move_to_position[0], move_to_position[1], move_to_position[2])
                    waiting_for_stop()
    
    print(f"下载失败产品：{failed_products}")


def tool_move_to_pcb(set_x, set_y, pcb_x, pcb_y):
    move_to_position[0], move_to_position[1] = get_calibrated_tool_xy(
        set_x, set_y, pcb_x, pcb_y
    )
    move_to_position[2] = init_position[2]
    print(f"tool moving to sets({set_x}, {set_y})   downloading_pcb({pcb_x}, {pcb_y})")
    xyz_basic_step_ctrl(move_to_position[0], move_to_position[1], move_to_position[2])


def cursor_move_to_pcb(set_x, set_y, pcb_x, pcb_y):
    offset_x, offset_y = get_calibrated_pcb_offset(
        set_x, set_y, pcb_x, pcb_y
    )
    move_to_position[0] = int(round(
        init_position[0] + pcb_to_cursor[0] * MM_2_STEPS + offset_x
    ))
    move_to_position[1] = int(round(
        init_position[1] + pcb_to_cursor[1] * MM_2_STEPS + offset_y
    ))
    move_to_position[2] = 1600
    print(f"cursor moving to sets({set_x}, {set_y})   downloading_pcb({pcb_x}, {pcb_y})")
    xyz_basic_step_ctrl(move_to_position[0], move_to_position[1], move_to_position[2])


def cursor_move_to_every_failed_pcb():
    """依次将光标移动到本轮下载失败的每一个产品位置。"""
    if not failed_products:
        print("没有下载失败的产品。")
        return

    total = len(failed_products)
    print(f"准备依次检查 {total} 个下载失败的产品。")

    for index, product_position in enumerate(failed_products, start=1):
        if len(product_position) != 4:
            raise ValueError(
                f"失败品坐标格式错误：{product_position!r}，"
                "应为 [set_x, set_y, pcb_x, pcb_y]"
            )

        set_x, set_y, pcb_x, pcb_y = product_position
        print(
            f"正在移动到第 {index}/{total} 个失败品："
            f"[{set_x}, {set_y}, {pcb_x}, {pcb_y}]"
        )
        cursor_move_to_pcb(set_x, set_y, pcb_x, pcb_y)
        waiting_for_stop()
        cursor_light_ctrl(1)
        time.sleep(0.5)
        cursor_light_ctrl(0)
        time.sleep(0.5)
        cursor_light_ctrl(1)
        time.sleep(0.5)

    print("已完成所有失败品位置的巡检。")


def waiting_for_stop():
    time.sleep(0.1)
    while True:
        groupSyncRead.addParam(X_ID)
        groupSyncRead.addParam(Y_ID)
        groupSyncRead.addParam(Z_ID)
        scs_comm_result = groupSyncRead.txRxPacket()
        if scs_comm_result != COMM_SUCCESS:
            print("%s" % packetHandler.getTxRxResult(scs_comm_result))
            return
        X_present_speed = groupSyncRead.getData(X_ID, LY_TTLSD_PRESENT_SPEED_L, 2)
        Y_present_speed = groupSyncRead.getData(Y_ID, LY_TTLSD_PRESENT_SPEED_L, 2)
        Z_present_speed = groupSyncRead.getData(Z_ID, LY_TTLSD_PRESENT_SPEED_L, 2)
        if X_present_speed == 0 and Y_present_speed == 0 and Z_present_speed == 0:
            return


def download_status():
    time.sleep(0.1)
    return random.random() >= 0.2


if __name__ == "__main__":
        cursor_light_ctrl(1)
        back_to_zero()
        xyz_basic_step_ctrl(init_position[0], init_position[1], init_position[2])
        waiting_for_stop()
    # while True:
    #     cursor_light_ctrl(1)
    #     back_to_zero()
    #     xyz_basic_step_ctrl(init_position[0], init_position[1], init_position[2])
    #     waiting_for_stop()
        # move_to_every_pcb()
        # cursor_move_to_every_failed_pcb()

        # xyz_basic_step_ctrl(init_position[0], init_position[1], 1600)


    # tool_move_to_pcb(0, 0, 0, 0)
    # waiting_for_stop()

    # tool_move_to_pcb(0, 1, 4, 4)
    # waiting_for_stop()
    # for i in range(0,5):
    #     xyz_basic_step_ctrl(move_to_position[0], move_to_position[1], move_to_position[2]+TOOL_DOWN)
    #     waiting_for_stop()
    #     xyz_basic_step_ctrl(move_to_position[0], move_to_position[1], move_to_position[2])
    #     waiting_for_stop()

    # xyz_basic_step_ctrl(move_to_position[0], move_to_position[1], move_to_position[2])

    # get_init_position()

    # time.sleep(1)
    # cursor_move_to_pcb(0, 0, 2, 2)
    # waiting_for_stop()

    # move_to_every_pcb()
    # cursor_move_to_every_failed_pcb()

    # time.sleep(3)
    # xyz_basic_step_ctrl(tool_init_position[0], tool_init_position[1], tool_init_position[2])

    # time.sleep(1)
    # xyz_basic_step_ctrl(tool_init_position[0], tool_init_position[1], tool_init_position[2])

    # time.sleep(1)
    # xyz_basic_step_ctrl(tool_init_position[0], tool_init_position[1], tool_init_position[2]+TOOL_DOWN)

    # time.sleep(1)
    # xyz_basic_step_ctrl(tool_init_position[0], tool_init_position[1], tool_init_position[2])

    # time.sleep(1)

    # get_init_position()




    # time.sleep(3)
    # xyz_basic_step_ctrl(21148, 21830, 11100)
    # time.sleep(3)
    # xyz_basic_step_ctrl(25148, 21830, 11100)
    # time.sleep(3)
    # xyz_basic_step_ctrl(21148, 21830, 11100)
    # time.sleep(3)
    # xyz_basic_step_ctrl(25148, 21830, 11100)
    # time.sleep(3)
