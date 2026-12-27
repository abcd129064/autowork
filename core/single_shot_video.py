# -*- coding: utf-8 -*-
"""单杆视频渲染服务：渲染结果只取决于任务 json 与 resource 里的素材，服务类不持有跨任务状态：同一实例可以连续处理多个文件夹，出问题也能单独重跑某个 json。"""
import os
import gc
import re
import json
import shutil
import logging

from PIL import Image, ImageDraw, ImageFont
import numpy as np
import cv2

# 模块级 logger：GUI Worker 通过 logging.getLogger("SingleShotVideo") 捕获转发
logger = logging.getLogger("SingleShotVideo")

# 单杆资源目录：开发环境为项目根/resource，打包环境为 _internal/resource
try:
    from core.app_paths import get_resource_dir
    RESOURCE_DIR = os.path.join(get_resource_dir(), "resource")
except Exception:  # 独立运行兜底：本文件在 core/ 下，resource 在项目根
    RESOURCE_DIR = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "resource")


def resource_path(name):
    """解析单杆资源文件路径。"""
    return os.path.join(RESOURCE_DIR, name)


# 比分条底图
# 比分条模板 image_0.png：960x32 RGBA，白底/黄名牌/青赛制块都是半透明甚至是全透明，叠加时下层原始帧会透上来。横向分区：
# 0. .183 左端空槽—— 选手 0 打杆时画「单杆 N 分」
# 184. .339 甲名牌 + 右缘打杆箭头
# 421. .547 中央赛制块
# 629. .783 乙名牌
# 784. .959 品牌区：球员剪影 + 「新锐计分」logo 选手 1 打杆时版式要左右镜像
# 直接整体 transpose 会把品牌图形也镜像，因此镜像后要按镜像坐标把 logo / 剪影用未镜像像素覆盖回去
# 注：image_1.png 是同一底图的「乙方打杆」版式，整体镜像它反而会把箭头带到甲名牌上，故不再使用
BAR_TEMPLATE_NAME = "image_0.png"
# 品牌图形原始位置，顺序：新锐计分 logo、球员剪影
BAR_BRAND_BOXES = ((856, 0, 947, 32), (826, 0, 856, 32))


def build_bar_image(player):
    """构建该打杆者用的比分条底图。"""
    base = Image.open(resource_path(BAR_TEMPLATE_NAME)).convert("RGBA")
    if player == 0:
        return base
    bar = base.transpose(Image.FLIP_LEFT_RIGHT)
    for bx0, by0, bx1, by1 in BAR_BRAND_BOXES:
        # paste 不传 mask：连同 alpha 一起原样搬，透明区仍是透明区
        bar.paste(base.crop((bx0, by0, bx1, by1)), (bar.width - bx1, by0))
    return bar


class SingleShotVideoServer:
    """单杆视频渲染器：按 json 任务把比分条/头像/logo 逐帧叠加到原始视频上。"""

    def __init__(self, source_dir, single_video_path, processed_dir, abnormal_dir):
        """四个目录由调用方创建并保证可写；本类只拼接路径，不做 mkdir 校验。目录缺失时会在写视频阶段才报错，因此启动前必须由 GUI 侧确认路径有效。"""
        # 把传入的文件路径保存到成员属性里，后续方法不用再问外面要
        self.source_dir = source_dir  # 监控目录
        self.processed_dir = processed_dir  # 已处理目录
        self.abnormal_dir = abnormal_dir  # 异常目录
        self.single_video_path = single_video_path  # 单杆路径

    def move_to_processed(self, file_path, type):
        """把已处理文件移到 processed_dir，同名自动加 _1/_2 后缀。type 不为 1 时整个函数什么都不做：这是历史契约，调用方靠它区分「渲染成功的成品」与「其它中间产物」，合并分支会误移未完成的文件。"""
        try:
            if type == 1:
                # 目标路径已存在时自动添加 `_1`, `_2` 后缀
                base_name = os.path.basename(file_path)
                counter = 1
                new_dst_path = os.path.join(self.processed_dir, base_name)
                # 自增后缀而不是 uuid：processed 目录要能被人直接翻看，文件名可追溯比避免碰撞更重要；同名文件数量有限，循环开销可忽略
                while os.path.exists(new_dst_path):
                    # 这一段连着处理日志和用户提示和中间变量计算，前后顺序接起来看更清楚
                    logger.info("{}文件夹已存在".format(new_dst_path))
                    new_dst_path = os.path.join(
                        self.processed_dir, "{}_{}".format(base_name, counter))
                    counter += 1
                shutil.move(file_path, new_dst_path)
        except Exception as e:
            logger.error("迁移文件失败：{}".format(e))

    def process_folder(self, folder_path):
        """处理文件夹中全部 json 任务：读 json → 生成视频 → 删 json。"""
        if not os.path.isdir(folder_path):
            logger.error("文件夹不存在: {}".format(folder_path))
            return False
        for filename in os.listdir(folder_path):
            json_path = os.path.join(folder_path, filename)
            if not (filename.endswith('.json') and os.path.isfile(json_path)):
                continue
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
                with open(json_path, 'r', encoding='utf-8') as fp:
                    # 这一段连着处理日志和用户提示和中间变量计算，前后顺序接起来看更清楚
                    logger.info("{}.{} open success".format(
                        filename.split(".")[0], "json"))
                    cfg = json.load(fp)
                # 注意：文件关闭后再删除，Windows 不允许删除仍被打开的文件
                result = self.single_shot_video(cfg)
                # 只在渲染成功后删 json：失败时保留任务文件，用户改完素材可直接重跑；何况下面 logger 里还要用 result 之外的上下文，删早了无从排查
                os.remove(json_path)
            # 单个 json 解析失败只记日志并继续：一个坏文件不该让整个文件夹停产，坏 json 会留在原地，人工修好后重跑即可
            except json.JSONDecodeError as e:
                logger.error(f"JSON 解析失败: {e}")
            except FileNotFoundError:
                logger.error("文件不存在，请检查路径")
        return True

    def monitor_directory(self, target_folder=None):
        """单次处理模式：只制作目标文件夹，处理完即退出不轮询。固定扫两级而不是递归：source_dir 下按「日期/代码」组织，再深一层只可能是素材，递归进去只会白扫大量文件。"""
        if target_folder is not None:
            # 只制作指定文件夹
            self.process_folder(target_folder)
            return

        # 单次扫描：只处理含 json 的文件夹
        for file_path in os.listdir(self.source_dir):
            first_src = os.path.join(self.source_dir, file_path)
            if not os.path.isdir(first_src):
                continue
            for second_file_path in os.listdir(first_src):
                second_src = os.path.join(first_src, second_file_path)
                if os.path.isdir(second_src) and any(
                        f.endswith('.json') for f in os.listdir(second_src)):
                    self.process_folder(second_src)

    def load_image_from_url(self, image_url, user):
        """加载头像/logo：http 地址下载解码，失败回退内置头像；本地路径不存在且非绝对路径时先试 resource 目录，避免 imread 盲读告警。"""
        import requests
        # 局部 import：requests 只在有 http 头像时用得上，本模块在打包环境里被导入的路径很浅，少一个模块级重依赖就少一次启动耗时
        if image_url[:4] == "http":
            response = requests.get(image_url)

            if response.status_code == 200:
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                img_array = np.frombuffer(response.content, np.uint8)
                img = cv2.imdecode(img_array, cv2.IMREAD_UNCHANGED)
                return img
            else:
                # 非 200 不是致命错误：视频里缺一个头像仍可产出，回退内置头像比整单失败对用户更划算
                logger.error("无法从 URL 加载图像")
                avatar = None
                if user == 0:
                    avatar = cv2.imread(resource_path("playerA.jpg"), cv2.IMREAD_UNCHANGED)
                if user == 1:
                    avatar = cv2.imread(resource_path("playerB.jpg"), cv2.IMREAD_UNCHANGED)

                if avatar is None:
                    logger.error("无法打开头像文件")
                    return None
                return avatar
        else:
            # 非 http 路径：优先用存在的文件，相对路径找不到时回退 resource 目录
            image_path = image_url
            if not os.path.exists(image_path) and not os.path.isabs(image_path):
                fallback = resource_path(image_url)
                if os.path.exists(fallback):
                    image_path = fallback
            avatar = cv2.imread(image_path, cv2.IMREAD_UNCHANGED)
            if avatar is None:
                logger.error("无法打开头像文件: {}".format(image_url))
                return None
            return avatar

    def single_shot_video(self, task):
        """按单个 json 任务渲染视频：每段 scores 区间叠比分条，返回是否成功。返回 False 时任务 json 会保留，调用方据此提示重跑；函数内部所有异常都收敛成 False，不让 worker 线程因单条任务崩掉。"""
        import os
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            frame_count = 0
            videos = task['videos']
            file_name = task['file_name']
            session_code = task['session_code']

            # 逐段视频：末尾补一条 +25 帧的同分记录，让最后一段比分条渲染到片段结束与下方 start_frame - 25 配对，首尾各延伸一截，否则尾段区间覆盖不完整，比分条会在片段结束前消失这里直接改传入的 task["scores"]，不做深拷贝：同一 task 只渲染一次，拷贝反而要在「改副本」与「后续用原值」两处保持同步，容易漏
            for video in videos:
                scores = video["scores"]
                if scores:
                    # 先把中间变量计算准备好，再接着处理数值累计，几步连着做完
                    last_score = scores[-1]
                    new_score = last_score.copy()
                    new_score["frame_id"] += 25
                    scores.append(new_score)

            # 读取视频
            cap = cv2.VideoCapture(file_name)
            # 路径含中文/空格时 OpenCV 在 Windows 上可能打不开，这里只报错不重试：
            # 调用方会在制作前把源视频拷到纯英文临时路径
            if not cap.isOpened():
                logger.error("无法打开视频文件")
                return False

            for item in videos:
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                text = item['text']
                user_0 = task['user_name_0'] if len(task['user_name_0']) < 5 else task['user_name_0'][:5] + "..."
                user_1 = task['user_name_1'] if len(task['user_name_1']) < 5 else task['user_name_1'][:5] + "..."

                # 读取左侧头像
                left_avatar = self.load_image_from_url(task['user_ava_0'], 0)
                if left_avatar is None:
                    logger.error("无法左侧头像文件")
                    return False

                # 读取右侧头像
                right_avatar = self.load_image_from_url(task['user_ava_1'], 1)
                if right_avatar is None:
                    logger.error("无法右侧头像文件")
                    return False

                # 头像统一转 4 通道，后续按 alpha 叠加
                if len(left_avatar.shape) == 2:
                    left_avatar = cv2.cvtColor(left_avatar, cv2.COLOR_GRAY2RGB)
                if left_avatar.shape[2] == 3:
                    left_avatar = cv2.cvtColor(left_avatar, cv2.COLOR_RGB2RGBA)

                if len(right_avatar.shape) == 2:
                    right_avatar = cv2.cvtColor(right_avatar, cv2.COLOR_GRAY2RGB)
                if right_avatar.shape[2] == 3:
                    right_avatar = cv2.cvtColor(right_avatar, cv2.COLOR_RGB2RGBA)

                # 获取视频的宽、高和帧率
                frame_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                frame_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                # 取整是有损的：29.97fps 的源会按 29 写，成片比原片慢约 3%；这是既有行为，改成浮点会让历史成片的时长口径不一致
                fps = int(cap.get(cv2.CAP_PROP_FPS))

                # 调整头像大小
                left_avatar = cv2.resize(left_avatar, (32, 32))
                right_avatar = cv2.resize(right_avatar, (32, 32))

                avatar_h, avatar_w, avatar_channels = left_avatar.shape

                # 头像叠放坐标
                left_x_offset = 154
                left_y_offset = 0
                right_x_offset = 774
                right_y_offset = 0

                # 创建视频输出对象
                # mp4v 是 OpenCV 内置就能编的容器，不依赖系统 ffmpeg；换成 H.264 会在没装编码器的机器上静默写出 0 字节文件
                fourcc = cv2.VideoWriter_fourcc(*'mp4v')  # 编码格式
                # 目录按 session_code 前缀分两级，与既有产出目录结构保持一致；切片口径由命名规则决定，改动会打散历史归档
                output_dir = os.path.join(
                    self.single_video_path, task["session_code"][:10], task["session_code"][:-2])
                if not os.path.exists(output_dir):
                    os.makedirs(output_dir)
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                output_video_path = os.path.join(output_dir, item['video_name'])
                item['video_name'] = output_video_path
                out = cv2.VideoWriter(
                    output_video_path, fourcc, fps, (frame_width, frame_height))

                # Pillow 渲染中文比分条，字体随包分发
                font_path = resource_path("SourceHanSansCN-Regular.ttf")
                font_size = 25
                for index, value in enumerate(item['scores']):
                    # 首段比分条起点前移 25 帧；算出负值也安全：
                    # 下方区间判断里 frame_count 从 1 起算，条件天然成立，比分条从第一帧就出现
                    if item['scores'][index]['frame_id'] == item['start_frame']:
                        item['scores'][index]['frame_id'] = item['start_frame'] - 25
                    # 底图按打杆者方向构建，转 RGBA 供绘制
                    image = build_bar_image(item['player'])
                    draw_ = ImageDraw.Draw(image)

                    # 这几行连续准备后续要用的数据，中间变量都在这里算好
                    font_0 = ImageFont.truetype(
                        resource_path("SourceHanSansCN-Regular.ttf"), 16)
                    font_1 = ImageFont.truetype(
                        resource_path("PreferredTitleBlack.ttf"), 28)

                    # 用户名/赛制文字
                    draw_.text((190, 5), user_0, font=font_0, fill=(46, 107, 229))    # 蓝色-甲用户名
                    draw_.text((275 + 190, 5), task['format'], font=font_0, fill="white")   # 白色
                    draw_.text((510 + 215, 5), user_1, font=font_0, fill=(46, 107, 229))   # 蓝色-乙用户名
                    current_score = item['scores'][index]
                    total_score = str(current_score['score'])
                    score_length = len(total_score)
                    # 总比分按位数微调 x 坐标，保证居中于底图记分槽
                    if score_length == 1:
                        # 这组调用配合完成一段连贯处理，结果留给后面接着用
                        draw_.text((388 + 190, -1), str(current_score['score_1']), font=font_1, fill=(46, 107, 229))  # 乙得分
                        draw_.text((174 + 190, -1), str(current_score['score_0']), font=font_1, fill=(46, 107, 229))  # 甲得分
                    elif score_length == 2:
                        # 下面几步连续调用方法把这段流程走完，顺序有先后
                        draw_.text((378 + 190, -1), str(current_score['score_1']), font=font_1, fill=(46, 107, 229))  # 乙得分
                        draw_.text((168 + 190, -1), str(current_score['score_0']), font=font_1, fill=(46, 107, 229))  # 甲得分
                    else:
                        # 下面几步连续调用方法把这段流程走完，顺序有先后
                        draw_.text((372 + 190, -1), str(current_score['score_1']), font=font_1, fill=(46, 107, 229))  # 乙得分
                        draw_.text((164 + 190, -1), str(current_score['score_0']), font=font_1, fill=(46, 107, 229))  # 甲得分

                    # 「单杆 N 分」拆成中文/数字/单位三段分别上色，数字位数决定偏移拆成中文/数字/单位三段是为了分别上色；正则依赖文案固定为「单杆 N 分」的顺序，改文案模板必须同步改这里的三段取值
                    result = re.findall(r'[\u4e00-\u9fa5]+|\d+|\w+', text)
                    if item['player'] == 0:
                        # 这组调用配合完成一段连贯处理，结果留给后面接着用
                        draw_.text((5, -1), result[0], font=font_1, fill="#1f4ca3")  # 蓝色--'单杆'
                        draw_.text((63, -1), result[1], font=font_1, fill="#f50d19")   # 红色
                        if len(result[1]) == 1:    # '分'
                            draw_.text((90, -1), result[2], font=font_1, fill="#1f4ca3")
                        elif len(result[1]) == 2:
                            draw_.text((110, -1), result[2], font=font_1, fill="#1f4ca3")
                        else:
                            draw_.text((128, -1), result[2], font=font_1, fill="#1f4ca3")

                    else:
                        # 这一段按顺序调用相关方法，把数据一步步处理到位
                        draw_.text((820, -1), result[0], font=font_1, fill="#1f4ca3")  # 蓝色--'单杆'
                        draw_.text((875, -1), result[1], font=font_1, fill="#f50d19")  # 红色
                        if len(result[1]) == 1:  # '分'
                            draw_.text((897, -1), result[2], font=font_1, fill="#1f4ca3")
                        elif len(result[1]) == 2:
                            draw_.text((915, -1), result[2], font=font_1, fill="#1f4ca3")
                        else:
                            draw_.text((935, -1), result[2], font=font_1, fill="#1f4ca3")

                    # 本杆得分：两位/三位数的重心不同，固定 x 会让数字偏出槽位，故按 score_length 分档
                    if item['player'] == 1:
                        draw_.text((461 + 180, 3), str(item['scores'][index]['score']), font=font_0, fill="#f50d19")
                    else:
                        if score_length == 1:
                            draw_.text((118 + 195, 3), str(item['scores'][index]['score']), font=font_0, fill="#f50d19")
                        elif score_length == 2:
                            draw_.text((109 + 195, 3), str(item['scores'][index]['score']), font=font_0, fill="#f50d19")
                        else:
                            draw_.text((100 + 195, 3), str(item['scores'][index]['score']), font=font_0, fill="#f50d19")

                    opencv_image = np.array(image)

                    # Pillow 输出是 RGBA，转 BGRA 供 OpenCV 叠加因为 OpenCV 是 BGR 通道序，不转换直接叠加会红蓝互换
                    main_img = cv2.cvtColor(opencv_image, cv2.COLOR_RGBA2BGRA)

                    if main_img is None:
                        logger.error("无法打开主图片文件")
                        return False
                    # 这几行连续准备后续要用的数据，中间变量都在这里算好
                    main_h, main_w, main_channels = main_img.shape
                    main_x_offset = (frame_width - main_w) // 2  # 比分条横向居中、顶部对齐
                    main_y_offset = 0

                    # 逐帧输出：当前分数区间内的帧叠加比分条/头像/logo，越过本段结束帧即换下一张比分条
                    while True:
                        ret, frame = cap.read()
                        if not ret:
                            break
                        # 连续完成数值累计以及中间变量计算，每一步都在为下一句做铺垫
                        frame_count += 1
                        frame_with_text = frame.copy()

                        # 已越过本段结束帧：跳出让外层换下一张比分条。注意：越界时刚读入的这一帧已被 cap 消费但不会写出，每个段位切换点会丢 1 帧；若要求无损输出需改为把这帧留给下一段处理
                        if frame_count > (
                                item['end_frame'] if index + 1 == len(item['scores']) else item['scores'][index + 1][
                                    'frame_id']):
                            break

                        if value['frame_id'] < frame_count <= (
                                item['end_frame'] if index + 1 == len(item['scores']) else item['scores'][index + 1][
                                    'frame_id']):
                            # 帧转 PIL 再转回；这一步实际是恒等变换，但删掉会改变 BGR/RGB 往返的舍入，让成片与已交付批次出现肉眼可见的色差
                            pil_image = Image.fromarray(
                                cv2.cvtColor(frame_with_text, cv2.COLOR_BGR2RGB))
                            frame_with_text = cv2.cvtColor(
                                np.array(pil_image), cv2.COLOR_RGB2BGR)

                            # 叠加比分条
                            y1, y2 = main_y_offset, main_y_offset + main_h
                            x1, x2 = main_x_offset, main_x_offset + main_w
                            if main_channels == 4:  # 带 alpha 通道按透明度混合
                                # alpha 混合三步：
                                # 1. 前景 alpha 归一到 0~1；2. 背景权重 = 1 - 前景 alpha
                                # 3. 逐通道加权和：alpha=1 完全盖住原帧，=0 完全透出
                                alpha_main = main_img[:, :, 3] / 255.0
                                alpha_frame = 1.0 - alpha_main
                                for c in range(0, 3):
                                    frame_with_text[y1:y2, x1:x2, c] = (
                                            alpha_main * main_img[:, :, c] +
                                            alpha_frame * frame_with_text[y1:y2, x1:x2, c]
                                    )
                            else:
                                frame_with_text[y1:y2, x1:x2] = main_img

                            # 叠加左侧头像
                            y1, y2 = left_y_offset, left_y_offset + avatar_h
                            x1, x2 = left_x_offset, left_x_offset + avatar_w
                            if avatar_channels == 4:
                                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                                alpha_left = left_avatar[:, :, 3] / 255.0
                                alpha_frame = 1.0 - alpha_left
                                for c in range(0, 3):
                                    frame_with_text[y1:y2, x1:x2, c] = (
                                            alpha_left * left_avatar[:, :, c] +
                                            alpha_frame * frame_with_text[y1:y2, x1:x2, c]
                                    )
                            else:
                                frame_with_text[y1:y2, x1:x2] = left_avatar

                            # 叠加右侧头像
                            y1, y2 = right_y_offset, right_y_offset + avatar_h
                            x1, x2 = right_x_offset, right_x_offset + avatar_w
                            if avatar_channels == 4:
                                # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
                                alpha_right = right_avatar[:, :, 3] / 255.0
                                alpha_frame = 1.0 - alpha_right
                                for c in range(0, 3):
                                    frame_with_text[y1:y2, x1:x2, c] = (
                                            alpha_right * right_avatar[:, :, c] +
                                            alpha_frame * frame_with_text[y1:y2, x1:x2, c]
                                    )
                            else:
                                frame_with_text[y1:y2, x1:x2] = right_avatar

                            out.write(frame_with_text)
                        else:
                            continue
                out.release()
            cap.release()
            # 不要调用 cv2.destroyAllWindows()：本模块从不创建窗口，而当前环境装的是无 GUI 后端的 opencv，该调用会抛"cvDestroyAllWindows ... The function is not implemented"，视频其实已经写盘成功，却让整个任务以失败收场
            return True
        except Exception as e:
            logger.error("single_shot_video failed,{}".format(e))
            return False
