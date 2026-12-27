# -*- coding: utf-8 -*-
"""
亚克力效果 PIL 替代补丁：qfluentwidgets 的 gaussianBlur 依赖 numpy + scipy，PyInstaller 打包时若排除 numpy/scipy 则亚克力失效。
- 用法：在 main.py 最顶部执行：import core.acrylic_patch # noqa: F401
"""

import sys
import types
import importlib.util


def _apply_patch():
    """检测 numpy/scipy 是否可用，不可用则注入 PIL 替代实现。"""
    # find_spec 只查找模块是否存在，不执行任何导入
    if importlib.util.find_spec('numpy') is not None \
            and importlib.util.find_spec('scipy') is not None:
        return  # 开发环境，使用真实实现，无需补丁

    # 以下为打包环境
    from PIL import Image, ImageFilter, ImageEnhance
    from PIL.ImageQt import fromqpixmap
    from PySide6.QtGui import QImage, QPixmap

    def gaussianBlur(image, blurRadius=18, brightFactor=1, blurPicSize=None):
        """PIL 实现的高斯模糊，接口与 qfluentwidgets.common.image_utils.gaussianBlur 一致。"""
        if isinstance(image, str) and not image.startswith(':'):
            pil_img = Image.open(image)
        elif isinstance(image, QPixmap):
            pil_img = fromqpixmap(image)
        elif isinstance(image, QImage):
            pil_img = fromqpixmap(QPixmap.fromImage(image))
        else:
            pil_img = fromqpixmap(QPixmap(image))

        if blurPicSize:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            w, h = pil_img.size
            ratio = min(blurPicSize[0] / w, blurPicSize[1] / h)
            if ratio < 1:
                pil_img = pil_img.resize((int(w * ratio), int(h * ratio)))

        # 转为 RGB
        pil_img = pil_img.convert('RGB')

        # PIL GaussianBlur 的 radius 参数等价于 scipy gaussian_filter 的 sigma
        pil_img = pil_img.filter(ImageFilter.GaussianBlur(radius=blurRadius))

        if brightFactor != 1:
            pil_img = ImageEnhance.Brightness(pil_img).enhance(brightFactor)

        # PIL Image → QPixmap
        data = pil_img.tobytes('raw', 'RGB')
        w, h = pil_img.size
        qimg = QImage(data, w, h, 3 * w, QImage.Format_RGB888)
        return QPixmap.fromImage(qimg)

    # 构造替代模块并注入 sys.modules
    mod = types.ModuleType('qfluentwidgets.common.image_utils')
    mod.gaussianBlur = gaussianBlur
    mod.__doc__ = 'PIL-based replacement (numpy/scipy unavailable)'
    sys.modules['qfluentwidgets.common.image_utils'] = mod


_apply_patch()
