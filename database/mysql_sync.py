# -*- coding: utf-8 -*-
"""MySQL 连接与连通性测试工具：历史职责已随架构评审整体移除：当前为 MySQL 主库 + SQLite 兜底双后端模式，读写直连 MySQL，不再有镜像推送路径。"""

def _load_mysql_config() -> dict:
    """从配置门面 database 域读取 mysql_sync 配置。"""
    from core import app_settings
    cfg = app_settings.get("mysql_sync") or {}
    if not cfg.get("enabled", False):
        return {}
    return cfg


def _get_pymysql():
    """延迟导入 pymysql，未安装时返回 None。"""
    # 数据库相关操作放进异常保护里，失败时走兜底分支
    try:
        import pymysql
        return pymysql
    except ImportError:
        return None


def _connect(cfg: dict = None, use_database: bool = True):
    """创建 MySQL 连接；cfg 缺省时从配置门面读取。use_database=False 时不指定 database。"""
    pymysql = _get_pymysql()
    if pymysql is None:
        raise RuntimeError("pymysql 未安装，请执行 pip install pymysql")
    if cfg is None:
        cfg = _load_mysql_config()
    if not cfg:
        raise RuntimeError("MySQL 同步未启用或配置缺失")
    kwargs = {
        "host": cfg.get("host", "127.0.0.1"),
        "port": int(cfg.get("port", 3306)),
        "user": cfg.get("user", "root"),
        "password": cfg.get("password", ""),
        "charset": "utf8mb4",
        # 连接超时 3s：连通性测试/恢复探测快速反馈，避免卡 10s
        "connect_timeout": 3,
        "cursorclass": pymysql.cursors.DictCursor,
    }
    if use_database:
        kwargs["database"] = cfg.get("database", "autowork")
    return pymysql.connect(**kwargs)


def test_connection(cfg: dict = None) -> tuple:
    """测试 MySQL 连接是否可达。Args:cfg: 显式连接配置；缺省时从配置门面读取。Returns:(ok: bool, message: str)。"""
    pymysql = _get_pymysql()
    if pymysql is None:
        return False, "pymysql 未安装，请执行 pip install pymysql"
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 先无 database 连接，测试基础连通性
        conn = _connect(cfg, use_database=False)
        with conn.cursor() as cur:
            # 这几条 SQL 连着查库取数，把后面要用的记录都捞出来
            cur.execute("SELECT VERSION()")
            ver = cur.fetchone()
        conn.close()
        return True, f"连接成功，MySQL {ver.get('VERSION()', '')}"
    except Exception as e:
        return False, f"连接失败: {type(e).__name__}: {e}"
