# -*- coding: utf-8 -*-
"""斯诺克视频日志全自动整理工具：按当天 Excel 中的署名筛选记录，逐条把视频、同名 log、daily 日志、detect.bin、日期文件夹从 videos/{球房}归档到输出目录下的「球房 and 球房」总文件夹。"""
import logging
import os
import sys
import json
import shutil
import openpyxl
from datetime import datetime, timedelta

# 日志内时间戳精确到微秒；只认这一种格式，解析不出按「该行无时间戳」处理
TIME_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


# GUI 收编默认署名
DEFAULT_TARGET_NAME = "沈喆"

# 路径默认值
_DEFAULT_VIDEOS_DIR = os.path.expanduser(r"~\Desktop\videos")
_DEFAULT_EXCEL_DIR = os.path.expanduser(r"~\Desktop\excel")
_DEFAULT_OUT_DIR = os.path.expanduser(r"~\Desktop")

logger = logging.getLogger("newlog")


def _out(*args):
    """统一写 newlog 日志器：GUI 由 Worker 的 Handler 捕获，CLI 入口自己挂控制台 Handler。"""
    logger.info(" ".join(str(a) for a in args))


def _load_settings() -> dict:
    """读取配置门面合并视图，失败时返回空配置。配置读不到只该让各处路径回退到桌面默认值，不该让整个工具不可用；core.app_settings 会连带引入 Qt 依赖，独立 CLI 环境下导入失败也走这条兜底。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from core import app_settings
        return app_settings.get_merged()
    except Exception:
        # 空 dict 让下面每个 get 都落到默认路径，比抛异常中断整理更可接受
        return {}


def parse_time_from_line(line):
    """解析日志行开头的 [时间戳] 前缀，取不到合法时间就返回 None。日志里混着启动横幅、分隔线这类无时间戳的行，调用方靠 None 判断该行是否参与时间窗口过滤；解析异常统一归成 None。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 取首个 [ 与首个 ]：时间戳固定行首，行内其它方括号不参与解析
        left = line.find('[')
        right = line.find(']')
        if left == -1 or right == -1:
            return None
        time_str = line[left + 1: right].strip()
        return datetime.strptime(time_str, TIME_FORMAT)
    except Exception:
        return None


def get_log_start_end_time(log_path):
    """取日志首/末行时间戳作为时间范围，任一端取不到就返回 None。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(log_path, "r", encoding="gbk", errors="ignore") as f:
            lines = [line.strip() for line in f if line.strip()]
        # 空文件视为没有时间范围
        if not lines:
            return None, None
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        start_t = parse_time_from_line(lines[0])
        end_t = parse_time_from_line(lines[-1])
        return start_t, end_t
    except Exception:
        # 文件被占用或权限不足时按「无时间范围」处理，不牵连其它归档步骤
        return None, None


def filter_daily_log(daily_path, expand_start, expand_end, save_path):
    """按时间窗口截取 daily 日志行另存为 UTF-8，返回是否写成功。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        result = []
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(daily_path, "r", encoding="gbk", errors="ignore") as f:
            for line in f:
                # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
                try:
                    line = line.strip()
                    if not line:
                        continue
                    curr_t = parse_time_from_line(line)
                    # 无时间戳的行一律丢弃：判断不了它属于哪个时间窗口
                    if curr_t and expand_start <= curr_t <= expand_end:
                        result.append(line)
                except Exception:
                    continue
        # 一条都没命中也要落空文件：下游以「文件已生成」作为这一步完成的标志
        with open(save_path, "w", encoding="utf-8-sig") as f:
            f.write("\n".join(result))
        return True
    except Exception as e:
        # 目标被占用或磁盘满只返回 False 保留现场，但要在日志里留痕，避免静默少拷文件
        logger.warning("daily 日志截取失败 %s: %s", daily_path, e)
        return False


def read_excel_data(excel_path, target_name=DEFAULT_TARGET_NAME):
    """按署名从三个 sheet 提取 (球房, 视频名)，返回 (记录列表, 球房集合)。"""
    result = []
    # 球房去重后用来拼总文件夹名，同一球房的多条记录只算一次
    all_rooms = set()
    wb = None
    try:
        wb = openpyxl.load_workbook(excel_path, data_only=True)
        # 三个 sheet 是业务固定分类，写死名字；表名改了要同步改这里，不做模糊匹配
        sheets_to_read = ["问题", "未复现", "精度"]

        for sheet_name in sheets_to_read:
            if sheet_name not in wb.sheetnames:
                # 缺 sheet 只提示不失败：不同日期的台账可能只建了其中几类
                _out(f"  ⚠️ 工作表 '{sheet_name}' 不存在，跳过")
                continue

            ws = wb[sheet_name]

            # 表头只扫第一行：模板约定表头固定在第 1 行，向下扫描会把数据值当列名
            headers = {}
            for col_idx, cell in enumerate(ws[1], 1):
                if cell.value:
                    headers[cell.value.strip()] = col_idx

            # 列名按原样比对，模板把「署名」改成「写名人」之类就必须同步改代码
            if "署名" not in headers or "球房" not in headers or "视频名" not in headers:
                _out(f"  ⚠️ 工作表 '{sheet_name}' 缺少必要的列（署名/球房/视频名），跳过")
                continue

            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            sig_col = headers["署名"]
            room_col = headers["球房"]
            video_col = headers["视频名"]

            for row_idx in range(2, ws.max_row + 1):
                # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
                try:
                    sig_cell = ws.cell(row_idx, sig_col).value
                    # 署名精确匹配：包含匹配会把「沈喆」和「沈喆 1」的记录混到一起
                    if sig_cell and sig_cell.strip() == target_name:
                        # 这几行连续准备后续要用的数据，中间变量都在这里算好
                        room_val = ws.cell(row_idx, room_col).value
                        video_val = ws.cell(row_idx, video_col).value

                        # 空球房/空视频名定位不到源文件，跳过该行而不是拼出错误路径
                        if not room_val or not video_val:
                            continue

                        # 下面几步连续调用方法把这段流程走完，顺序有先后
                        room = str(room_val).strip()
                        video = str(video_val).strip()
                        result.append((room, video))
                        all_rooms.add(room)
                        _out(f"  📋 从 '{sheet_name}' 提取: 球房={room}, 视频名={video}")
                except Exception as e:
                    logger.debug("跳过第 %s 行异常数据: %s", row_idx, e)
                    continue

        # 显式关闭释放句柄：Windows 下不关会让下次重跑读同一文件时报占用
        wb.close()
        _out(f"\n✅ 共提取 {len(result)} 条记录（署名：{target_name}）")
        _out(f"✅ 涉及球桌: {', '.join(sorted(all_rooms))}")
        return result, all_rooms

    except Exception:
        # 工作簿损坏/加密打不开必须向上抛，不能伪装成「该署名无数据」
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass
        raise


def get_video_date_from_name(video_name):
    """把视频名前 8 位数字日期转成 YYYY-MM-DD，格式不符返回 None。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        date_part = video_name.split('_')[0]
        if len(date_part) == 8 and date_part.isdigit():
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            year = date_part[0:4]
            month = date_part[4:6]
            day = date_part[6:8]
            return f"{year}-{month}-{day}"
    except Exception:
        pass
    return None


def find_daily_log(table_path, date_str):
    """在球桌目录找以 daily 开头且文件名含指定日期的日志，找不到返回 None。"""
    try:
        for f in os.listdir(table_path):
            if f.lower().startswith("daily") and date_str in f:
                return os.path.join(table_path, f)
    except Exception as e:
        logger.debug("daily 日志目录探测失败 %s: %s", table_path, e)
    return None


def find_log_file(table_path, video_name):
    """找与视频同名的 .log 文件，不存在返回 None。录像程序把 log 写在视频旁边并用视频名命名，所以只做同名探测；不做模糊匹配，避免把别的场次日志一起带进归档目录。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        log_file = f"{video_name}.log"
        log_path = os.path.join(table_path, log_file)
        if os.path.exists(log_path):
            return log_path
    except Exception as e:
        # 非法路径或权限问题按「不存在」处理，缺 log 不算归档失败，但 debug 留痕便于排障
        logger.debug("同名 log 探测异常 %s: %s", log_path, e)
    return None


def get_today_excel_path():
    """当天 Excel 路径：{excel_dir}/{YYYY MM DD}.xlsx。文件名用空格分隔日期，与台账模板的命名约定一致，改成短横线就读不到当天的表。每次调用都重读配置，设置页改完目录立刻生效。"""
    today = datetime.now()
    # 文件名用空格分隔，与台账模板约定一致
    date_str = today.strftime("%Y %m %d")
    excel_filename = f"{date_str}.xlsx"
    # Excel 目录来自 settings.json 的 newlog_excel_dir，缺失时回退桌面默认值
    excel_dir = str(_load_settings().get("newlog_excel_dir") or _DEFAULT_EXCEL_DIR)
    return os.path.join(excel_dir, excel_filename)


def main(target_name=None, interactive=False, return_stats=False):
    """整理主流程：读 Excel、逐条归档并写日志，默认返回输出总目录；return_stats=True 时返回 (输出目录或 None, 统计字典)。"""
    _out("==================================================")
    _out("     斯诺克视频日志自动整理工具（Excel驱动版）")
    _out("        根据Excel署名筛选，自动归档")
    _out("==================================================\n")

    target_name = (str(target_name or "").strip() or DEFAULT_TARGET_NAME)
    stats = {"success": 0, "failed": 0, "reason": ""}
    settings = _load_settings()
    work_root = str(settings.get("videos_dir") or _DEFAULT_VIDEOS_DIR)
    out_save_dir = str(settings.get("newlog_out_dir") or _DEFAULT_OUT_DIR)
    excel_path = get_today_excel_path()

    if not os.path.exists(excel_path):
        _out(f"❌ Excel文件不存在: {excel_path}")
        _out(f"   请确保今天的Excel文件已放置在: {os.path.dirname(excel_path)}")
        _out(f"   文件名格式应为: {datetime.now().strftime('%Y %m %d')}.xlsx")
        stats["reason"] = f"Excel 文件不存在：{excel_path}"
        if interactive:
            input("\n按下回车键退出...")
        return (None, stats) if return_stats else None

    _out(f"📄 使用Excel文件: {os.path.basename(excel_path)}")
    _out("📖 正在读取Excel文件...")
    try:
        records, all_rooms = read_excel_data(excel_path, target_name=target_name)
    except Exception as e:
        _out(f"❌ 读取Excel失败: {e}")
        stats["reason"] = f"Excel 读取失败：{e}"
        if interactive:
            input("\n按下回车键退出...")
        return (None, stats) if return_stats else None

    if not records:
        _out(f"❌ 未找到署名'{target_name}'的数据，程序退出。")
        stats["reason"] = f"未找到署名「{target_name}」的数据"
        if interactive:
            input("按下回车键退出...")
        return (None, stats) if return_stats else None

    # 创建总文件夹，名字为所有球桌号用 " and " 连接排序后拼接：set 遍历顺序不稳定，不排序会让同一批球房反复生成不同名目录
    folder_name = " and ".join(sorted(all_rooms))
    main_out_path = os.path.join(out_save_dir, folder_name)

    if not os.path.exists(main_out_path):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        os.makedirs(main_out_path)
        _out(f"\n📁 创建总文件夹: {folder_name}")

    _out(f"\n🚀 开始处理 {len(records)} 条记录...\n")

    # 失败清单不单独落盘，这两个计数是用户唯一能看到的整体结果
    success_count = 0
    fail_count = 0

    # 逐条处理且各自兜底：已完成的文件留在输出目录，重跑只覆盖同名文件
    for idx, (room, video_name) in enumerate(records, 1):
        _out(f"\n[{idx}/{len(records)}] 处理: 球房={room}, 视频名={video_name}")

        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 1. 构建球桌路径
            table_path = os.path.join(work_root, room)
            # 球桌目录不存在通常是 videos_dir 配错，或 Excel 里的球房号写法不一致
            if not os.path.exists(table_path):
                # 把业务方法调用和数值累计放在一起做，处理完的结果直接给后面用
                _out(f"  ❌ 球桌文件夹不存在: {table_path}")
                fail_count += 1
                continue

            # 2. 在总文件夹下创建球桌子文件夹输出侧按球房再分一层，与源目录结构一致，方便整桌打包发人
            table_out_path = os.path.join(main_out_path, room)
            if not os.path.exists(table_out_path):
                # 这组调用配合完成一段连贯处理，结果留给后面接着用
                os.makedirs(table_out_path)
                _out(f"  📁 创建子文件夹: {room}")

            # 3. 查找视频文件
            video_file = f"{video_name}.mp4"
            src_video = os.path.join(table_path, video_file)

            if not os.path.exists(src_video):
                # 视频缺失直接判失败：没有视频的归档没有意义，不为它建半成品目录
                _out(f"  ❌ 视频文件不存在: {video_file}")
                fail_count += 1
                continue

            # 4. 复制视频文件 copy2 保留修改时间：复盘时要靠文件时间把视频画面与日志时间轴对上
            dst_video = os.path.join(table_out_path, video_file)
            shutil.copy2(src_video, dst_video)
            _out(f"  ✅ 视频复制完成: {video_file}")

            # 5. 查找并复制 log 文件日志与视频同名只差扩展名，直接按名拼接，不做目录扫描
            src_log = find_log_file(table_path, video_name)
            if src_log:
                # 这组调用配合完成一段连贯处理，结果留给后面接着用
                dst_log = os.path.join(table_out_path, f"{video_name}.log")
                shutil.copy2(src_log, dst_log)
                _out(f"  ✅ log复制完成: {video_name}.log")
            else:
                # log 缺失不判失败：老录像可能只落了视频，没有同名日志
                _out(f"  ⚠️ log文件不存在，跳过")

            # 6. 从视频名提取日期，查找并复制 daily 日志 daily 日志按日期命名、与视频不同名，只能靠视频名里的日期反查
            date_str = get_video_date_from_name(video_name)
            if date_str:
                daily_log = find_daily_log(table_path, date_str)
                if daily_log and os.path.exists(daily_log):
                    # 这组调用配合完成一段连贯处理，结果留给后面接着用
                    dst_daily = os.path.join(table_out_path, os.path.basename(daily_log))
                    shutil.copy2(daily_log, dst_daily)
                    _out(f"  ✅ daily日志复制完成: {os.path.basename(daily_log)}")
                else:
                    _out(f"  ⚠️ daily日志不存在，跳过")
            else:
                _out(f"  ⚠️ 无法从视频名提取日期，跳过daily日志")

            # 7. 复制 detect.bin 标定文件整个球桌共用一份、不分日期，缺了只能回源头重新标定
            src_bin = os.path.join(table_path, "detect.bin")
            if os.path.exists(src_bin):
                # 这一段按顺序调用相关方法，把数据一步步处理到位
                dst_bin = os.path.join(table_out_path, "detect.bin")
                shutil.copy2(src_bin, dst_bin)
                _out(f"  ✅ detect.bin复制完成")
            else:
                _out(f"  ⚠️ detect.bin不存在，跳过")

            # 8. 查找并复制日期文件夹
            if date_str:
                # 日期目录有两种命名，命中第一个就 break，避免重复拷贝
                possible_date_folders = [date_str, date_str.replace("-", "")]
                # 只认这两种命名，其它名字的目录不猜，避免把无关目录整包拷走
                for date_folder_name in possible_date_folders:
                    src_date_folder = os.path.join(table_path, date_folder_name)
                    if os.path.exists(src_date_folder) and os.path.isdir(src_date_folder):
                        dst_date_folder = os.path.join(table_out_path, date_folder_name)
                        # 目标已存在时 copytree 会直接抛错，先清掉再复制保证可重跑
                        if os.path.exists(dst_date_folder):
                            shutil.rmtree(dst_date_folder)
                        # copytree 递归整目录复制，日期目录内的分层结构原样保留
                        shutil.copytree(src_date_folder, dst_date_folder)
                        _out(f"  ✅ 日期文件夹复制完成: {date_folder_name}")
                        break
                else:
                    _out(f"  ⚠️ 日期文件夹不存在，跳过")

            # 先把数值累计准备好，再接着处理业务方法调用，几步连着做完
            success_count += 1
            _out(f"  ✅ 处理完成!")

        except Exception as e:
            # 单条记录的异常只记账不中断：一条坏数据不该拖住整批归档
            _out(f"  ❌ 处理异常: {str(e)}")
            fail_count += 1
            continue

    # 这组调用配合完成一段连贯处理，结果留给后面接着用
    _out("\n" + "=" * 50)
    _out(f"📊 处理完成！")
    _out(f"   ✅ 成功: {success_count} 条")
    _out(f"   ❌ 失败: {fail_count} 条")
    _out(f"   📁 输出目录: {main_out_path}")
    _out("=" * 50)

    if interactive:
        input("\n按下回车键关闭工具...")

    stats["success"] = success_count
    stats["failed"] = fail_count
    if fail_count:
        stats["reason"] = f"{fail_count} 条记录处理失败"
    return (main_out_path, stats) if return_stats else main_out_path


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _console_handler = logging.StreamHandler(sys.stdout)
    _console_handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_console_handler)
    logger.propagate = False
    main(interactive=True)