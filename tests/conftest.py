# -*- coding: utf-8 -*-
"""pytest 全局隔离约定：禁止单测读写真实用户目录下的配置快照与镜像。

core.app_settings 在每次成功写配置后会向外置 %LOCALAPPDATA%\\AutoWork\\config_backup
同步一份镜像，并在检测到 exe 旁 config/ 缺失时从该目录自愈恢复。若不做全局隔离，
单测写入的临时配置会污染真实用户快照，真实运行时的快照也可能被测试误读。
"""
import pytest


@pytest.fixture(autouse=True)
def _isolate_ext_config_backup(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOWORK_CONFIG_BACKUP_DIR",
                       str(tmp_path / "_autowork_ext_cfg_backup"))
