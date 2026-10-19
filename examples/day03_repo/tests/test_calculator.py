"""使用标准库 unittest 验证修复，无需安装 pytest 到容器。"""

import unittest
from calculator import divide


class CalculatorTests(unittest.TestCase):
    """用正常值与负值区分缺陷版本和正确版本。"""

    def test_division(self):
        """6 除以 2 必须是 3，而不是 12。"""
        self.assertEqual(divide(6, 2), 3)

    def test_negative_division(self):
        """负数输入也必须执行除法。"""
        self.assertEqual(divide(-9, 3), -3)


if __name__ == "__main__":
    unittest.main()
