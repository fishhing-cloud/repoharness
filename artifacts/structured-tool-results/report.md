# RepoHarness 修复报告

- 运行状态：completed
- 当前补丁通过提交验证：True
- 原仓库保持不变：True
- 初始版本：`1dfcbcbb08137146e89a05d48d2832c58d84aab5fe382546c08f6c7f835bfa72`
- 补丁版本：`fe97b23c0bf78c13d706544a9d99fd51bec7d454fdf6248be96bc563dfabe943`
- 补丁文件：patch.diff（相对于初始仓库，a/、b/ 路径）

## 缺陷描述

任务：pricing-001 — 会员订单折扣金额计算错误

会员折扣配置为 20%，但订单实际收费不符合按比例优惠的规则。请修复生产代码，保留非会员及负数输入的既有行为，不修改测试。

## 复现步骤

1. 调用 pricing.checkout.total_cents(10000, True)，观察会员订单应付金额。
2. 调用 pricing.checkout.total_cents(5000, True)，检查优惠是否随订单金额变化。

## 预期行为

10000 分会员订单应付 8000 分，5000 分应付 4000 分；非会员原价，负数输入仍被拒绝。

来源类型：synthetic

## 修复说明

修复会员百分比折扣的计费回归。

- 按应付比例计算订单金额，保留非会员和负数输入处理。

## 修改文件

- `pricing/checkout.py`：modified

## 测试反馈

- Agent 调用 `unit`：ok=False，exit=1，error=tests_failed，版本 `1dfcbcbb08137146e89a05d48d2832c58d84aab5fe382546c08f6c7f835bfa72`；完整输出：`C:\Users\17861\AppData\Local\Temp\repoharness-log-runtime-temp-20261022\repoharness-day05-runs\ad79da3628f8423ab5cb0b374f91ab08\repoharness-91ca5fa9ce14441a8a632119fe406246.json`

~~~~text
test_discount_scales_with_subtotal (test_checkout.PricingTests.test_discount_scales_with_subtotal)
不同金额应按比例变化，而不是固定减免。 ... FAIL
test_member_discount (test_checkout.PricingTests.test_member_discount)
100 元按八折应为 80 元，不能只减 20 分。 ... FAIL
test_negative_subtotal (test_checkout.PricingTests.test_negative_subtotal)
负数金额应被拒绝。 ... ok
test_non_member (test_checkout.PricingTests.test_non_member)
非会员保持原价。 ... ok

======================================================================
FAIL: test_discount_scales_with_subtotal (test_checkout.PricingTests.test_discount_scales_with_subtotal)
不同金额应按比例变化，而不是固定减免。
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/work/repo/tests/test_checkout.py", line 17, in test_discount_scales_with_subtotal
    self.assertEqual(total_cents(5000, True), 4000)
AssertionError: 4980 != 4000

======================================================================
FAIL: test_member_discount (test_checkout.PricingTests.test_member_discount)
100 元按八折应为 80 元，不能只减 20 分。
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/work/repo/tests/test_checkout.py", line 13, in test_member_discount
    self.assertEqual(total_cents(10000, True), 8000)
AssertionError: 9980 != 8000

----------------------------------------------------------------------
Ran 4 tests in 0.001s

FAILED (failures=2)

~~~~

- Agent 调用 `unit`：ok=True，exit=0，error=None，版本 `fe97b23c0bf78c13d706544a9d99fd51bec7d454fdf6248be96bc563dfabe943`；完整输出：`C:\Users\17861\AppData\Local\Temp\repoharness-log-runtime-temp-20261022\repoharness-day05-runs\ad79da3628f8423ab5cb0b374f91ab08\repoharness-14a809d8946b4980b0d748ff4c9ef96e.json`

~~~~text
test_discount_scales_with_subtotal (test_checkout.PricingTests.test_discount_scales_with_subtotal)
不同金额应按比例变化，而不是固定减免。 ... ok
test_member_discount (test_checkout.PricingTests.test_member_discount)
100 元按八折应为 80 元，不能只减 20 分。 ... ok
test_negative_subtotal (test_checkout.PricingTests.test_negative_subtotal)
负数金额应被拒绝。 ... ok
test_non_member (test_checkout.PricingTests.test_non_member)
非会员保持原价。 ... ok

----------------------------------------------------------------------
Ran 4 tests in 0.000s

OK

~~~~

- 提交时重新验证 `unit`：ok=False，exit=1，error=tests_failed，版本 `e8b4ba6c57148abf1e8fd1446fa6b40a8ac417f31ce3ff07e78974c925d7493a`；完整输出：`C:\Users\17861\AppData\Local\Temp\repoharness-log-runtime-temp-20261022\repoharness-day05-runs\ad79da3628f8423ab5cb0b374f91ab08\repoharness-bae456205e1347baaddb329000decfb6.json`

~~~~text
test_discount_scales_with_subtotal (test_checkout.PricingTests.test_discount_scales_with_subtotal)
不同金额应按比例变化，而不是固定减免。 ... FAIL
test_member_discount (test_checkout.PricingTests.test_member_discount)
100 元按八折应为 80 元，不能只减 20 分。 ... FAIL
test_negative_subtotal (test_checkout.PricingTests.test_negative_subtotal)
负数金额应被拒绝。 ... ok
test_non_member (test_checkout.PricingTests.test_non_member)
非会员保持原价。 ... ok

======================================================================
FAIL: test_discount_scales_with_subtotal (test_checkout.PricingTests.test_discount_scales_with_subtotal)
不同金额应按比例变化，而不是固定减免。
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/work/repo/tests/test_checkout.py", line 17, in test_discount_scales_with_subtotal
    self.assertEqual(total_cents(5000, True), 4000)
AssertionError: 1000 != 4000

======================================================================
FAIL: test_member_discount (test_checkout.PricingTests.test_member_discount)
100 元按八折应为 80 元，不能只减 20 分。
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/work/repo/tests/test_checkout.py", line 13, in test_member_discount
    self.assertEqual(total_cents(10000, True), 8000)
AssertionError: 2000 != 8000

----------------------------------------------------------------------
Ran 4 tests in 0.001s

FAILED (failures=2)

~~~~

- 提交时重新验证 `unit`：ok=True，exit=0，error=None，版本 `fe97b23c0bf78c13d706544a9d99fd51bec7d454fdf6248be96bc563dfabe943`；完整输出：`C:\Users\17861\AppData\Local\Temp\repoharness-log-runtime-temp-20261022\repoharness-day05-runs\ad79da3628f8423ab5cb0b374f91ab08\repoharness-ebafbf6147a740e9b537060b4777c5c5.json`

~~~~text
test_discount_scales_with_subtotal (test_checkout.PricingTests.test_discount_scales_with_subtotal)
不同金额应按比例变化，而不是固定减免。 ... ok
test_member_discount (test_checkout.PricingTests.test_member_discount)
100 元按八折应为 80 元，不能只减 20 分。 ... ok
test_negative_subtotal (test_checkout.PricingTests.test_negative_subtotal)
负数金额应被拒绝。 ... ok
test_non_member (test_checkout.PricingTests.test_non_member)
非会员保持原价。 ... ok

----------------------------------------------------------------------
Ran 4 tests in 0.000s

OK

~~~~


## 未解决事项与边界

- 只验证四项现有可见测试，尚未运行独立隐藏评测。
- 仅验证可信配置中全部可见测试，未执行隐藏测试或独立 Evaluator。
- 测试通过不能充分证明缺陷完全修好；不能据此声称真实模型修复成功率。
- 补丁供人工检查，本程序不会自动写回原仓库。
