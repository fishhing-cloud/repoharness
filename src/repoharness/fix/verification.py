"""区分环境阻塞与真实测试失败；仅前者允许导出未验证提交。"""

from repoharness.execution.result import ExecutionResult

ENVIRONMENT_BLOCKERS = frozenset(
    {
        "environment_build_failed",
        "environment_build_timeout",
        "environment_preparation_failed",
        "environment_discovery_failed",
        "environment_validation_failed",
        "environment_attempt_limit",
        "environment_busy",
        "image_pull_timeout",
        "image_pull_failed",
        "docker_unavailable",
        "image_unavailable",
        "unknown_environment",
        "unresolved_environment",
        "unsupported_python_version",
        "setup_download_failed",
    }
)


def environment_blocked(result: ExecutionResult) -> bool:
    """必须是无测试退出码的明确环境故障，断言失败、OOM、超时和收集结果不能冒充。"""
    return (
        not result.ok
        and result.exit_code is None
        and result.error_type in ENVIRONMENT_BLOCKERS
        and not result.timed_out
        and not (result.selection and result.selection.collect_only)
    )
