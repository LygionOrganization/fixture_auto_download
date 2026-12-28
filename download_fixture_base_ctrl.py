import time
import math
import json
import atexit
from pathlib import Path
from XW16Proserial import XW16ProController
from lygion_devs_py.lydevs_sdk import *

current_dir = Path(__file__).parent
config_path = current_dir / "config.json"

with open(config_path, "r", encoding="utf-8") as f:
    config = json.load(f)

portHandler = PortHandler(config["fixture_com_port"])

packetHandler = TTLSDClass(portHandler)
nodeHandler = NodeClass(portHandler)
groupSyncRead = GroupSyncRead(packetHandler, LY_TTLSD_PRESENT_POSITION_L, 4)

def fixture_init():
    """显式打开工装串口，供 Web 服务启动时调用。导入模块不触发硬件。"""
    if portHandler.is_open:
        return
    if not portHandler.setBaudRate(config["fixture_baudrate"]):
        raise RuntimeError("无法打开工装串口或设置波特率")
    portHandler.ser.write_timeout = 0.5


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
PCB_Panelization = {}  # 由选定的 PCB JSON 加载，镜像号使用其中的 download_index

'''
当前下载操作的失败品坐标
'''
failed_products = []
downloader = None


def downloader_close():
    """释放下载器串口，可在程序退出或重新连接前调用。"""
    global downloader
    controller, downloader = downloader, None
    if controller is not None:
        try:
            controller.close()
        except Exception as exc:
            print(f"关闭下载器串口失败: {exc}")


def downloader_init():
    """根据 config.json 初始化下载器；成功返回 True，失败返回 False。"""
    global downloader
    try:
        if downloader is not None and downloader.ser.is_open:
            return True
        downloader_close()
        port = config["downloader_com_port"].strip()
        if not port:
            raise ValueError("请在 config.json 中填写 downloader_com_port")
        if port.upper() == config["fixture_com_port"].strip().upper():
            raise ValueError("下载器和工装不能使用同一个串口")
        downloader = XW16ProController(
            port, baudrate=int(config["downloader_baudrate"]),
            sn="88888888", channel="00000001", verbose=False,
        )
        print(f"下载器初始化成功: {port}")
        return True
    except Exception as exc:
        print(f"下载器初始化失败: {exc}")
        downloader_close()
        return False


atexit.register(downloader_close)


def load_pcb_panelization(pcb_model):
    """加载拼版参数"""
    global PCB_Panelization
    pcb_file_path = current_dir / "pcb" / f"{pcb_model}.json"
    if not pcb_file_path.exists():
        raise FileNotFoundError(f"PCB model file '{pcb_file_path}' not found.")
    
    with open(pcb_file_path, "r", encoding="utf-8") as f:
        pcb_data = json.load(f)
    
    PCB_Panelization = pcb_data
    if downloader is not None:
        downloader.reset_preparation()


load_pcb_panelization(config["last_selected_pcb_model"])


def cursor_light_ctrl(cmd):
    """控制十字光标的灯光开关"""
    if cmd == 1:
        nodeHandler.pwmCtl(NODE_ID, 1, 254)
    elif cmd == 0:
        nodeHandler.pwmCtl(NODE_ID, 1, 0)


def waiting_for_stop():
    deadline = time.monotonic() + float(config.get("motion_timeout", 60))
    time.sleep(0.1)
    while True:
        if time.monotonic() >= deadline:
            raise TimeoutError("等待电机停止超时，请检查工装")
        groupSyncRead.addParam(X_ID)
        groupSyncRead.addParam(Y_ID)
        groupSyncRead.addParam(Z_ID)
        scs_comm_result = groupSyncRead.txRxPacket()
        if scs_comm_result != COMM_SUCCESS:
            raise RuntimeError(packetHandler.getTxRxResult(scs_comm_result))
        X_present_speed = groupSyncRead.getData(X_ID, LY_TTLSD_PRESENT_SPEED_L, 2)
        Y_present_speed = groupSyncRead.getData(Y_ID, LY_TTLSD_PRESENT_SPEED_L, 2)
        Z_present_speed = groupSyncRead.getData(Z_ID, LY_TTLSD_PRESENT_SPEED_L, 2)
        if X_present_speed == 0 and Y_present_speed == 0 and Z_present_speed == 0:
            return


def back_to_zero():
    """将XYZ三轴电机移动到原点位置进行初始化校准"""
    packetHandler.SetMode(Z_ID, 1)
    time.sleep(0.1)
    print("改变步进电机运行模式为连续转动模式")

    packetHandler.WriteSpec(Z_ID, xyz_zero_speed, xyz_move_acceleration, stepper_current)
    waiting_for_stop()
    print("Z轴工具升至最高，避免撞刀")
    
    packetHandler.SetMode(X_ID, 1)
    packetHandler.SetMode(Y_ID, 1)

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
    waiting_for_stop()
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


def download_settings():
    """校验下载参数，返回镜像号、超时、查询间隔和触点稳定时间。"""
    index = str(PCB_Panelization["download_index"])
    if not index.isascii() or not index.isdigit() or not 0 <= int(index) <= 9999:
        raise ValueError("download_index 必须是 0~9999 的十进制镜像号")
    timeout = float(config.get("downloader_timeout", 60))
    poll = float(config.get("downloader_poll_interval", 0.2))
    settle = float(config.get("contact_settle_seconds", 0.2))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("downloader_timeout 必须为有限正数（秒）")
    if not math.isfinite(poll) or poll <= 0:
        raise ValueError("downloader_poll_interval 必须为有限正数（秒）")
    if not math.isfinite(settle) or settle < 0:
        raise ValueError("contact_settle_seconds 必须为有限非负数（秒）")
    return f"{int(index):04d}", timeout, poll, settle


def download_prepare():
    """触点下压前完成镜像检查和结果清除，失败时不移动工装。"""
    try:
        mirror, _, _, _ = download_settings()
        if not downloader_init():
            return False
        result = downloader.prepare_burn(mirror, log_callback=print)
        if result is not None:
            print(f"下载准备失败: {result}")
            return False
        return True
    except Exception as exc:
        print(f"下载准备异常: {exc}")
        downloader_close()
        return False


def download_start():
    """触点稳定后启动烧录，仅本次烧录确认成功时返回 True。"""
    try:
        mirror, timeout, poll, settle = download_settings()
        if not downloader_init():
            return False
        time.sleep(settle)
        result = downloader.start_burn_and_wait(
            mirror, timeout=timeout, poll=poll, log_callback=print,
        )
        if not isinstance(result, dict):
            print("下载失败: 未获得烧录结果")
            return False
        if "error" in result:
            print(f"下载失败: {result['error']}")
            return False
        success = result.get("success") is True and result.get("mirror") == mirror
        print(f"下载结果: 镜像={result.get('mirror')}, 状态={result.get('status')}")
        return success
    except Exception as exc:
        print(f"下载异常: {exc}")
        downloader_close()
        return False


def single_download(pcb_x_index, pcb_y_index, stop_requested=None):
    """下载单个 PCB，并返回实际成功状态。"""
    if not download_prepare():
        failed_products.append((pcb_x_index, pcb_y_index))
        return False
    download_tool_move_to_pcb(pcb_x_index, pcb_y_index)
    waiting_for_stop()
    packetHandler.WritePosEx(Z_ID, int(round(reference_point_A_steps[2] + (PCB_Panelization["tool_down_distance_mm"] * MM_2_STEPS))), xyz_move_speed, xyz_move_acceleration, stepper_current)
    waiting_for_stop()
    success = download_start()
    if not success:
        retry_times = config.get("retry_times", 3)
        if type(retry_times) is not int or retry_times < 0:
            raise ValueError("retry_times 必须为非负整数")
        down_z = int(round(reference_point_A_steps[2] + PCB_Panelization["tool_down_distance_mm"] * MM_2_STEPS))
        for retry in range(retry_times):
            if stop_requested and stop_requested():
                break
            # 重试只移动 Z；确认安全高度和原下压位置有效后才发运动指令。
            if not max(0, MIN_STEP) <= down_z < safe_moving_Z <= min(65534, MAX_STEP):
                raise ValueError("重试 Z 坐标无效：安全高度必须高于下压位置且在行程范围内")
            comm, _ = packetHandler.WritePosEx(Z_ID, safe_moving_Z, xyz_move_speed, xyz_move_acceleration, stepper_current)
            if comm != COMM_SUCCESS:
                raise RuntimeError(packetHandler.getTxRxResult(comm))
            waiting_for_stop()
            if stop_requested and stop_requested():
                break
            print(f"PCB ({pcb_x_index}, {pcb_y_index}): 重试 {retry + 1}/{retry_times}")
            if not download_prepare():
                continue  # 准备失败时留在安全高度，禁止下压。
            if stop_requested and stop_requested():
                break
            comm, _ = packetHandler.WritePosEx(Z_ID, down_z, xyz_move_speed, xyz_move_acceleration, stepper_current)
            if comm != COMM_SUCCESS:
                raise RuntimeError(packetHandler.getTxRxResult(comm))
            waiting_for_stop()
            if stop_requested and stop_requested():
                break
            success = download_start()
            if success:
                break
        if not success:
            failed_products.append((pcb_x_index, pcb_y_index))
    print(f"PCB ({pcb_x_index}, {pcb_y_index}): {'成功' if success else '失败'}")
    if stop_requested and stop_requested():
        return success  # 批次统一直接抬到人工高度，不再前往下一块。
    packetHandler.WritePosEx(Z_ID, safe_moving_Z, xyz_move_speed, xyz_move_acceleration, stepper_current)
    waiting_for_stop()
    return success


def move_xy_steps(x_steps, y_steps):
    """仅同步移动 XY；调用前必须先将 Z 抬到安全高度。"""
    packetHandler.SyncWritePosEx(X_ID, int(x_steps), xyz_move_speed, xyz_move_acceleration, stepper_current)
    packetHandler.SyncWritePosEx(Y_ID, int(y_steps), xyz_move_speed, xyz_move_acceleration, stepper_current)
    packetHandler.groupSyncWrite.txPacket()
    packetHandler.groupSyncWrite.clearParam()
    waiting_for_stop()


def move_to_human_position():
    """先抬 Z 并等待停止，再同步移动 XY；配置值直接使用 step。"""
    x_steps, y_steps = config["human_operate_XY"]
    packetHandler.WritePosEx(Z_ID, human_operate_Z, xyz_move_speed,
                             xyz_move_acceleration, stepper_current)
    waiting_for_stop()
    move_xy_steps(x_steps, y_steps)


def close_ports():
    downloader_close()
    if portHandler.ser is not None:
        portHandler.closePort()


def apply_settings(values):
    """设置保存后立即更新内存；更换端口后由用户重新初始化。"""
    global reference_point_A_steps, reference_point_B_steps
    if values["fixture_com_port"] != config["fixture_com_port"]:
        close_ports()
        portHandler.setPortName(values["fixture_com_port"])
    config.update(values)
    reference_point_A_steps = config["reference_point_A_steps"]
    reference_point_B_steps = config["reference_point_B_steps"]


# 手动校准使用已发送的绝对目标累加，不能用未核实的反馈坐标作下一步基准。
_calibration_steps = None


def calibration_position():
    """返回本次校准的指令坐标，不读取电机反馈寄存器。"""
    if _calibration_steps is None:
        raise RuntimeError("校准坐标未建立，请重新定位校准点")
    return list(_calibration_steps)


def _validate_calibration_steps(position):
    if any(type(value) is not int or not max(0, MIN_STEP) <= value <= min(65534, MAX_STEP)
           for value in position):
        raise ValueError("校准目标超出允许范围（0～65534 step），未发送运动指令")


def calibration_lift():
    global _calibration_steps
    _validate_calibration_steps([safe_moving_Z])
    _calibration_steps = None
    packetHandler.WritePosEx(Z_ID, safe_moving_Z, xyz_move_speed,
                             xyz_move_acceleration, stepper_current)
    waiting_for_stop()


def calibration_move_to(position):
    global _calibration_steps
    target = [position[0], position[1], safe_moving_Z]
    _validate_calibration_steps(target)
    calibration_lift()
    move_xy_steps(target[0], target[1])
    _calibration_steps = target
    return calibration_position()


def calibration_jog(axis, delta):
    global _calibration_steps
    if axis not in ("X", "Y", "Z") or type(delta) is not int or delta not in (-100, -10, 10, 100):
        raise ValueError("微调只允许 XYZ 轴每次增减 10 或 100 step")
    position = calibration_position()
    index = "XYZ".index(axis)
    position[index] += delta
    _validate_calibration_steps(position)
    # 发送或等待失败时不保留可能失效的基准，必须重新定位后才能继续。
    _calibration_steps = None
    comm, _ = packetHandler.WritePosEx((X_ID, Y_ID, Z_ID)[index], position[index], xyz_move_speed,
                                      xyz_move_acceleration, stepper_current)
    if comm != COMM_SUCCESS:
        raise RuntimeError("校准指令发送失败，请重新定位校准点")
    waiting_for_stop()
    _calibration_steps = position
    return calibration_position()


def all_download(progress_callback=None, stop_requested=None):
    """下载整个拼版，逐块通知 GUI；完成当前 PCB 后响应停止，统一返回人工操作位置。"""
    failed_products.clear()
    if not downloader_init():
        raise RuntimeError("下载器初始化失败")
    downloader.reset_preparation()
    for y_index in range(PCB_Panelization["pcb_count_x_y"][1]):
        if stop_requested and stop_requested():
            break
        for x_index in range(PCB_Panelization["pcb_count_x_y"][0]):
            if stop_requested and stop_requested():
                break
            if progress_callback:
                progress_callback(x_index, y_index, "running")
            success = single_download(x_index, y_index, stop_requested=stop_requested)
            if progress_callback:
                progress_callback(x_index, y_index, "success" if success else "failed")
    if progress_callback:
        progress_callback(None, None, "parking")
    move_to_human_position()
    return list(failed_products)


def cursor_move_to_pcb(x_index, y_index):
    """先将 Z 升至 human_operate_Z，等停后仅移动 XY；定位全程不下压触点。"""
    packetHandler.WritePosEx(Z_ID, human_operate_Z, xyz_move_speed, xyz_move_acceleration, stepper_current)
    waiting_for_stop()
    
    x_offset_mm = PCB_Panelization["first_pcb_position_mm"][0] + (x_index * PCB_Panelization["pcb_spacing_mm"][0]) - cursor_to_tool_position_mm[0] - PCB_Panelization["cursor_offset_mm"][0]
    y_offset_mm = PCB_Panelization["first_pcb_position_mm"][1] + (y_index * PCB_Panelization["pcb_spacing_mm"][1]) - cursor_to_tool_position_mm[1] - PCB_Panelization["cursor_offset_mm"][1]

    x_offset_steps, y_offset_steps = calibration_xy_step(x_offset_mm * MM_2_STEPS, y_offset_mm * MM_2_STEPS)

    move_xy_steps(int(reference_point_A_steps[0] + x_offset_steps),
                  int(reference_point_A_steps[1] + y_offset_steps))
    # 激光定位保持人工操作高度，不能在此下降到参考点或烧录高度。



if __name__ == "__main__":
    fixture_init()
    back_to_zero()
    cursor_light_ctrl(1)
    downloader_init()
    print("工装初始化完成。Web GUI 请运行 python ui_server.py")
