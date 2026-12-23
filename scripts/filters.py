"""公司过滤规则：哪些公司不投

用户要求：BAT / 快手 / 美团等大型互联网公司不投。
抽成独立模块，是因为 run_flow（投递筛选）和 ledger（台账标注）都要用，
而 ledger 不该为了一个字符串判断去 import 整个浏览器栈。
"""
from __future__ import annotations

# 用「包含」匹配，所以别放太短的词（"58"、"360" 这类数字词要带上下文）
COMPANY_BLOCK = [
    # BAT
    "百度", "阿里", "腾讯",
    # 字节系
    "字节", "抖音", "今日头条", "飞书", "火山引擎", "tiktok",
    # 其他大型互联网
    "快手", "美团", "京东", "拼多多", "网易", "滴滴", "小米", "华为",
    "哔哩哔哩", "b站", "小红书", "微博", "知乎", "携程", "去哪儿",
    "58同城", "奇虎", "360科技", "搜狐", "新浪", "爱奇艺", "优酷",
    "唯品会", "得物", "贝壳找房", "货拉拉", "满帮", "boss直聘",
    # 阿里/腾讯系子品牌
    "蚂蚁", "菜鸟", "钉钉", "高德", "饿了么", "盒马", "阿里云",
    "微信", "微众银行", "腾讯云",
]
# 说明：用友 / 金蝶 / 浪潮 / 中兴 / 大疆 / OPPO / vivo 这类是软件、硬件、通信设备公司，
# 不属于「大型互联网公司」，而且和 ToB 产品背景更对口，**不要**误伤，所以不放进黑名单。


def _list(block_list):
    """传了就用传的（profile 里的），没传用内置默认"""
    return block_list if block_list else COMPANY_BLOCK


def is_blocked_company(company, block_list=None, block_anonymous=True):
    """大厂 + 匿名大厂（"某大型互联网公司"这类，实际就是大厂发的）都要排除

    block_list：profile.json 里 job.company_block 的覆盖列表
    block_anonymous：是否连「大型+互联网」这种匿名大厂一起排
    """
    c = (company or "").strip().lower()
    if not c:
        return False
    if any(b.lower() in c for b in _list(block_list)):
        return True
    if block_anonymous and "大型" in c and "互联网" in c:
        return True
    return False


def block_reason(company, block_list=None, block_anonymous=True):
    """返回命中的关键词，方便日志里说明为什么被排除"""
    c = (company or "").strip().lower()
    if not c:
        return ""
    for b in _list(block_list):
        if b.lower() in c:
            return b
    if block_anonymous and "大型" in c and "互联网" in c:
        return "大型+互联网（匿名大厂）"
    return ""
