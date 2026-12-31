"""售后与收款列表共用的分页和占比格式。"""


def pages_of(total: int, page_size: int) -> int:
    """空表保留一页，缺少每页条数时按每页一条计算。"""
    size = max(1, int(page_size or 1))
    return max(1, (int(total or 0) + size - 1) // size)


def pager_text(page_no: int, total: int, page_size: int) -> str:
    """分页栏的当前页和总页数。"""
    return "%d / %d" % (page_no, pages_of(total, page_size))


def format_rate_pct(count: int, total: int) -> str:
    """占比文案：小样本保留 1 位小数、大样本半进位取整，避免 round(12.5)=12。"""
    total = int(total or 0)
    count = int(count or 0)
    if total <= 0 or count <= 0:
        return "0%"
    if count >= total:
        return "100%"
    exact = count * 100.0 / total
    if total < 20:
        return "%.1f%%" % exact
    return "%d%%" % int(exact + 0.5)
