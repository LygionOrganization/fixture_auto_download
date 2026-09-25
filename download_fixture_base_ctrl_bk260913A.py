import time
import math
import json
from pathlib import Path
from lygion_devs_py.lydevs_sdk import *

current_dir = Path(__file__).parent
config_path = current_dir / "config.json"

with open(config_path, "r", encoding="utf-8") as f:
    config = json.load(f)

portHandler = PortHandler(config["fixture_com_port"]) #ex) Windows: "COM1"   Linux: "/dev/ttyUSB0" Mac: "/dev/tty.usbserial-*"

packetHandler = TTLSDClass(portHandler)
nodeHandler = NodeClass(portHandler)
groupSyncRead = GroupSyncRead(packetHandler, LY_TTLSD_PRESENT_POSITION_L, 4)

# Open port
if portHandler.openPort():
    print("Succeeded to open the port")
else:
    print("Failed to open the port")
    quit()

# Set port baudrate, default: 1000000
if portHandler.setBaudRate(config["fixture_baudrate"]):
    print("Succeeded to change the baudrate")
else:
    print("Failed to change the baudrate")
    quit()

'''
=== 电机ID ===
XYZ三轴电机的ID号
节点板的ID号
'''
X_ID = config["X_ID"]
Y_ID = config["Y_ID"]
Z_ID = config["Z_ID"]
NODE_ID = config["NODE_ID"]

safe_moving_Z = config["safe_moving_Z"]
human_operate_Z = config["human_operate_Z"]
xyz_move_acceleration = config["xyz_move_acceleration"]
xyz_move_speed = config["xyz_move_speed"]
xyz_zero_speed = config["xyz_zero_speed"]
stepper_current = config["stepper_current"]

MIN_STEP = config["MIN_STEP"]
MAX_STEP = config["MAX_STEP"]

'''
=== 单位转换 ===
毫米转步数的转换系数，1600是电机旋转一圈的步数，10是丝杆的导程, 1600/10 是每毫米的步数（系数）
'''
MM_2_STEPS = config["MM_2_STEPS"]

'''
用于设置十字光标与烧录触点的相对位置
定义方式：十字光标为坐标原点，按照机器人坐标定则定义烧录触点的位置
'''
cursor_to_tool_position_mm = config["cursor_to_tool_position_mm"]

'''
=== 工装安装平面参数 ===
该参数每个工装组装后需要重新获取
获取两个基准点位置后，基于这两个基准点和这两个基准点的理论相对位置来计算装配误差
理论相对位置是以mm单位存储的，这个数值 x MM_2_STEPS 就是步进电机的步数
'''
reference_point_A_steps = config["reference_point_A_steps"]
reference_point_B_steps = config["reference_point_B_steps"]
reference_points_relative_position_mm = config["reference_points_relative_position_mm"]

'''
=== 拼版底模参数 ===
用于存储拼版位置信息，包括第一个PCB的位置和拼版上PCB的数量和间距
本信息存储在 /pcb/pcb_xxxx(pcb型号).json 文件中
其中，"tool_down_distance_mm"为烧录时触点距离基准点A的数值距离，正数为在A点上方,如果想让触点下降的少一些，可以将这个数值调大一些
'''
PCB_Panelization = {
    "pcb_model": "pcb_2605",
    "download_index": 52,
    "first_pcb_position_steps": [17440, 10940],
    "first_pcb_position_mm": [78.6875, 11.1875],
    "pcb_count_x_y": [8, 5],
    "pcb_spacing_mm": [11.1, 19],
    "tool_down_distance_mm": 3.0,
    "cursor_offset_mm": [-2, 2]
}

'''
当前下载操作的失败品坐标
'''
failed_products = []


def load_pcb_panelization(pcb_model):
    """加载拼版参数"""
    global PCB_Panelization
    pcb_file_path = current_dir / "pcb" / f"{pcb_model}.json"
    if not pcb_file_path.exists():
        raise FileNotFoundError(f"PCB model file '{pcb_file_path}' not found.")
    
    with open(pcb_file_path, "r", encoding="utf-8") as f:
        pcb_data = json.load(f)
    
    PCB_Panelization = pcb_data


def cursor_light_ctrl(cmd):
    """控制十字光标的灯光开关"""
    if cmd == 1:
        nodeHandler.pwmCtl(NODE_ID, 1, 254)
    elif cmd == 0:
        nodeHandler.pwmCtl(NODE_ID, 1, 0)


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


def back_to_zero():
    """将XYZ三轴电机移动到原点位置进行初始化校准"""
    packetHandler.SetMode(X_ID, 1)
    packetHandler.SetMode(Y_ID, 1)
    packetHandler.SetMode(Z_ID, 1)
    time.sleep(0.1)
    print("改变步进电机运行模式为连续转动模式")

    packetHandler.WriteSpec(Z_ID, xyz_zero_speed, xyz_move_acceleration, stepper_current)
    waiting_for_stop()
    print("Z轴工具升至最高，避免撞刀")

    packetHandler.WriteSpec(X_ID, -xyz_zero_speed, xyz_move_acceleration, stepper_current)
    packetHandler.WriteSpec(Y_ID, -xyz_zero_speed, xyz_move_acceleration, stepper_current)
    waiting_for_stop()
    print("X轴和Y轴移动到原点")

    packetHandler.WriteSpec(Z_ID, -xyz_zero_speed, xyz_move_acceleration, stepper_current)
    waiting_for_stop()
    print("Z轴移动到原点")

    packetHandler.SetMode(X_ID, 0)
    packetHandler.SetMode(Y_ID, 0)
    packetHandler.SetMode(Z_ID, 0)
    time.sleep(0.1)
    print("改变步进电机运行模式为位置控制模式")
    
    packetHandler.SyncWritePosEx(Z_ID, safe_moving_Z, xyz_move_speed, xyz_move_acceleration, stepper_current)
    packetHandler.groupSyncWrite.txPacket()
    packetHandler.groupSyncWrite.clearParam()
    waiting_for_stop()
    print("Z轴工具升至安全高度，避免撞刀")

    packetHandler.SyncWritePosEx(X_ID, reference_point_A_steps[0], xyz_move_speed, xyz_move_acceleration, stepper_current)
    packetHandler.SyncWritePosEx(Y_ID, reference_point_A_steps[1], xyz_move_speed, xyz_move_acceleration, stepper_current)
    packetHandler.groupSyncWrite.txPacket()
    packetHandler.groupSyncWrite.clearParam()
    print("X轴和Y轴移动到参考点A")


def xyz_basic_step_ctrl(X_STEP, Y_STEP, Z_STEP):
    """(不建议使用，简易Z轴控制单独实现，避免撞刀)将三个轴的新目标位置放入同一个同步写入数据包。"""
    packetHandler.SyncWritePosEx(X_ID, X_STEP, xyz_move_speed, xyz_move_acceleration, stepper_current)
    packetHandler.SyncWritePosEx(Y_ID, Y_STEP, xyz_move_speed, xyz_move_acceleration, stepper_current)
    packetHandler.SyncWritePosEx(Z_ID, Z_STEP, xyz_move_speed, xyz_move_acceleration, stepper_current)
    packetHandler.groupSyncWrite.txPacket()
    packetHandler.groupSyncWrite.clearParam()


def calibration_xy_step(x_input, y_input):
    """仅校准 XY 平面相对于原点的旋转误差。"""

    # 理论 A -> B
    x_theory = reference_points_relative_position_mm[0] * MM_2_STEPS
    y_theory = reference_points_relative_position_mm[1] * MM_2_STEPS

    # 实际 A -> B
    x_real = reference_point_B_steps[0] - reference_point_A_steps[0]
    y_real = reference_point_B_steps[1] - reference_point_A_steps[1]

    # 防止参考点数据错误
    if x_theory == 0 and y_theory == 0:
        raise ValueError("理论参考点 A 和 B 不能重合")

    if x_real == 0 and y_real == 0:
        raise ValueError("实际参考点 A 和 B 不能重合")

    # 理论角度 / 实际角度
    theory_angle = math.atan2(y_theory, x_theory)
    real_angle = math.atan2(y_real, x_real)

    # 校准旋转角
    calibration_angle = real_angle - theory_angle

    # 旋转矩阵
    cos_a = math.cos(calibration_angle)
    sin_a = math.sin(calibration_angle)

    x_output = x_input * cos_a - y_input * sin_a
    y_output = x_input * sin_a + y_input * cos_a

    return round(x_output), round(y_output)


def download_tool_move_to_pcb(x_index, y_index):
    """根据拼版参数和当前PCB的索引，计算出当前PCB的坐标，并移动到该位置"""
    packetHandler.WritePosEx(Z_ID, safe_moving_Z, xyz_move_speed, xyz_move_acceleration, stepper_current)
    waiting_for_stop()

    x_offset_mm = PCB_Panelization["first_pcb_position_mm"][0] + (x_index * PCB_Panelization["pcb_spacing_mm"][0])
    y_offset_mm = PCB_Panelization["first_pcb_position_mm"][1] + (y_index * PCB_Panelization["pcb_spacing_mm"][1])

    x_offset_steps, y_offset_steps = calibration_xy_step(x_offset_mm * MM_2_STEPS, y_offset_mm * MM_2_STEPS)

    xyz_basic_step_ctrl(int(reference_point_A_steps[0] + x_offset_steps), 
                        int(reference_point_A_steps[1] + y_offset_steps), 
                        safe_moving_Z)


def download_start():
    time.sleep(8)  # 停留一段时间，确保下载完成
    return True


def single_download(pcb_x_index, pcb_y_index):
    """下载单个PCB"""
    download_tool_move_to_pcb(pcb_x_index, pcb_y_index)
    waiting_for_stop()

    packetHandler.WritePosEx(Z_ID, int(round(reference_point_A_steps[2] + (PCB_Panelization["tool_down_distance_mm"] * MM_2_STEPS))), xyz_move_speed, xyz_move_acceleration, stepper_current)
    waiting_for_stop()

    if download_start():
        print("successfully downloaded PCB at index ({}, {})".format(pcb_x_index, pcb_y_index))
    else:
        print("failed to download PCB at index ({}, {})".format(pcb_x_index, pcb_y_index))
        failed_products.append((pcb_x_index, pcb_y_index))

    packetHandler.WritePosEx(Z_ID, safe_moving_Z, xyz_move_speed, xyz_move_acceleration, stepper_current)
    waiting_for_stop()


def all_download():
    """下载整个拼版"""
    for y_index in range(PCB_Panelization["pcb_count_x_y"][1]):
        for x_index in range(PCB_Panelization["pcb_count_x_y"][0]):
            single_download(x_index, y_index)


def cursor_move_to_pcb(x_index, y_index):
    """根据拼版参数和当前PCB的索引，计算出当前PCB的坐标，并移动十字光标到该位置"""
    packetHandler.SyncWritePosEx(Z_ID, human_operate_Z, xyz_move_speed, xyz_move_acceleration, stepper_current)
    waiting_for_stop()
    
    x_offset_mm = PCB_Panelization["first_pcb_position_mm"][0] + (x_index * PCB_Panelization["pcb_spacing_mm"][0]) - cursor_to_tool_position_mm[0] - PCB_Panelization["cursor_offset_mm"][0]
    y_offset_mm = PCB_Panelization["first_pcb_position_mm"][1] + (y_index * PCB_Panelization["pcb_spacing_mm"][1]) - cursor_to_tool_position_mm[1] - PCB_Panelization["cursor_offset_mm"][1]

    x_offset_steps, y_offset_steps = calibration_xy_step(x_offset_mm * MM_2_STEPS, y_offset_mm * MM_2_STEPS)

    xyz_basic_step_ctrl(int(reference_point_A_steps[0] + x_offset_steps), 
                        int(reference_point_A_steps[1] + y_offset_steps), 
                        reference_point_A_steps[2])


if __name__ == "__main__":
    # all_download()
    # single_download(0, 0)
    # single_download(2, 2)
    single_download(7, 4)

    # load_pcb_panelization(config["last_selected_pcb_model"])
    # print("Loaded PCB panelization parameters:", PCB_Panelization)
    # cursor_light_ctrl(0)

    # back_to_zero()

    # cursor_move_to_pcb(0, 0)
    # waiting_for_stop()
    # cursor_light_ctrl(1)

    # time.sleep(3)
    # cursor_light_ctrl(0)

    # cursor_move_to_pcb(7, 4)
    # waiting_for_stop()
    # cursor_light_ctrl(1)

    # download_tool_move_to_pcb(7, 4)

    # xyz_basic_step_ctrl(reference_point_A_steps[0], reference_point_A_steps[1], safe_moving_Z)
    # waiting_for_stop()

    # xyz_basic_step_ctrl(int(reference_point_A_steps[0] + round(PCB_Panelization["first_pcb_position_mm"][0] * MM_2_STEPS)), 
    #                     int(reference_point_A_steps[1] + round(PCB_Panelization["first_pcb_position_mm"][1] * MM_2_STEPS)), 
    #                     safe_moving_Z)
    # waiting_for_stop()

    # print(reference_point_A_steps[0] + (PCB_Panelization["first_pcb_position_mm"][0] * MM_2_STEPS))
    # print(reference_point_A_steps[1] + (PCB_Panelization["first_pcb_position_mm"][1] * MM_2_STEPS))

    # xyz_basic_step_ctrl(reference_point_A_steps[0] + (reference_points_relative_position_mm[0] * MM_2_STEPS), 
    #                 reference_point_A_steps[1] + (reference_points_relative_position_mm[1] * MM_2_STEPS), 
    #                 reference_point_A_steps[2])
    # waiting_for_stop()

    # print(reference_point_A_steps[0] + (reference_points_relative_position_mm[0] * MM_2_STEPS))
    # print(reference_point_A_steps[1] + (reference_points_relative_position_mm[1] * MM_2_STEPS))