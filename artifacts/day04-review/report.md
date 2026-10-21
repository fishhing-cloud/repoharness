# RepoHarness 代码审查报告

任务：重构会员折扣计算

运行状态：completed
输入类型：directory_snapshots；来源：synthetic
Base：fe97b23c0bf78c13d706544a9d99fd51bec7d454fdf6248be96bc563dfabe943
Head：1dfcbcbb08137146e89a05d48d2832c58d84aab5fe382546c08f6c7f835bfa72

说明：本报告检查结构、定位和证据引用，不代表已证明所有问题成立。
未发现问题不等于没有缺陷；测试未运行时不会标记为通过。

## 审查结论

发现一处会员折扣计算回归，代码引用已经过程序校验。

Finding 数量：1
已访问 diff 文件：1/1 个变更文件

## 1. [high] 会员折扣把百分比当作固定金额扣减

定位：head / pricing/checkout.py:12-12

问题：折扣常量的 20 表示百分数，head 却直接从分金额扣除。

影响：10000 分订单应收 8000 分，实际收取 9980 分，导致会员被多收费。

建议：恢复百分比计算，并保留已有的不同订单金额回归测试。

### 代码证据

ev_968ef122e1b63bf1784f595955c211e3 — head / pricing/checkout.py:1-12
文件 SHA-256：3ecd6467f2a06892523bcfe5e2fa1b16189661e5a8781b04616a2d0da4f42b86

```
"""购物车金额统一以分表示，会员按配置百分比折扣。"""

from pricing.policy import MEMBER_DISCOUNT_PERCENT


def total_cents(subtotal_cents: int, is_member: bool) -> int:
    """计算订单应付金额，负数输入拒绝处理。"""
    if subtotal_cents < 0:
        raise ValueError("subtotal_cents must be non-negative")
    if not is_member:
        return subtotal_cents
    return subtotal_cents - MEMBER_DISCOUNT_PERCENT
```

ev_fda87b9497ee0bca27b4bebfa857c717 — head / pricing/policy.py:1-3
文件 SHA-256：cfc2f9f6b5960aaab0a64df8f96a6768a7f869e46816941b810d1ced6dbc4c29

```
"""会员优惠配置，以百分数表示。"""

MEMBER_DISCOUNT_PERCENT = 20
```

ev_4581634e57774678ca54524cfc1da5b8 — base / pricing/checkout.py:1-12
文件 SHA-256：2825f36b7fad1ba9de65974226f11cc1d6e6422f8ca771a83685bdc1c6d4fa05

```
"""购物车金额统一以分表示，会员按配置百分比折扣。"""

from pricing.policy import MEMBER_DISCOUNT_PERCENT


def total_cents(subtotal_cents: int, is_member: bool) -> int:
    """计算订单应付金额，负数输入拒绝处理。"""
    if subtotal_cents < 0:
        raise ValueError("subtotal_cents must be non-negative")
    if not is_member:
        return subtotal_cents
    return subtotal_cents * (100 - MEMBER_DISCOUNT_PERCENT) // 100
```

## 测试执行记录

- 入口：unit；ok=False；退出码=1；错误类型=tests_failed
  工作区版本：1dfcbcbb08137146e89a05d48d2832c58d84aab5fe382546c08f6c7f835bfa72
  原始记录：C:\Users\17861\AppData\Local\Temp\repoharness-day04-runs\5cd9e4d8743a4125a9a358f4962c65f3\repoharness-1305390729b446a3b251c219568adee6.json

## 限制与未解决事项

- 目录快照按过滤后的文件内容哈希固定；本版不解析 Git ref。
- 只检查明显的同位置同标题重复，不提供完整的语义去重。
- 人工案例和脚本模型仅验证工程链路，不用于测量模型审查效果。

## 运行统计

```
{"status": "completed", "rounds": 6, "tool_calls": 8, "input_tokens": null, "output_tokens": null, "error": null}
```
