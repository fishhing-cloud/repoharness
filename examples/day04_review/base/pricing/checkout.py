"""购物车金额统一以分表示，会员按配置百分比折扣。"""

from pricing.policy import MEMBER_DISCOUNT_PERCENT


def total_cents(subtotal_cents: int, is_member: bool) -> int:
    """计算订单应付金额，负数输入拒绝处理。"""
    if subtotal_cents < 0:
        raise ValueError("subtotal_cents must be non-negative")
    if not is_member:
        return subtotal_cents
    return subtotal_cents * (100 - MEMBER_DISCOUNT_PERCENT) // 100
