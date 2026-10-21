"""固定回归测试：两侧使用相同测试，禁止 Agent 修改验收标准。"""

import unittest

from pricing.checkout import total_cents


class PricingTests(unittest.TestCase):
    """检查百分比折扣、非会员和非法输入。"""

    def test_member_discount(self):
        """100 元按八折应为 80 元，不能只减 20 分。"""
        self.assertEqual(total_cents(10000, True), 8000)

    def test_discount_scales_with_subtotal(self):
        """不同金额应按比例变化，而不是固定减免。"""
        self.assertEqual(total_cents(5000, True), 4000)

    def test_non_member(self):
        """非会员保持原价。"""
        self.assertEqual(total_cents(10000, False), 10000)

    def test_negative_subtotal(self):
        """负数金额应被拒绝。"""
        with self.assertRaises(ValueError):
            total_cents(-1, True)
