# -*- coding: utf-8 -*-
"""windows.tools 包：工具页（ToolHub）工作区的界面层后端

收纳「工具」页工作区的界面模块：port_fake（端口占用模拟）与 video_enhance_hub
（画质提升五子页工作台）。真正干活的纯逻辑模块 2026-11-30 已下沉 core/
（newlog / video_repair / video_enhance / single_shot_video / single_video_tool）：
worker 层要用它们，留在本包会形成 workers → windows 的反向依赖。本包的同名文件
只是指向 core 实现的模块别名壳，旧导入路径继续可用。

注意：本包与仓库根的 tools/（开发/运维脚本）无关，这里全是运行时功能代码。
"""
