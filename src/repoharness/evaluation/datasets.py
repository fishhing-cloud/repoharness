"""数据集适配边界：公开任务输入送给工作框架，私有答案只由独立评分方法读取。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from repoharness.contracts import TaskMode
from repoharness.environments.schemas import EnvironmentHint
from repoharness.evaluation.config import ReviewEvaluationConfig
from repoharness.execution.config import TaskConfig
from repoharness.execution.docker_cli import DockerCLI
from repoharness.settings import ModelSettings
from repoharness.tasks.runner import RunArtifact


@dataclass(frozen=True)
class BenchmarkCase:
    """只描述 Agent 可以接收的任务、工作模式和环境提示，不携带参考补丁或标签。"""

    task_id: str
    directory: Path
    repo: Path
    mode: TaskMode
    fix_input: Path | None
    review_input: Path | None
    execution: TaskConfig
    environment: EnvironmentHint
    prompt: str
    prepare_environment: bool = True
    additional_sources: tuple[Path, ...] = ()


class DatasetAdapter(Protocol):
    """新增数据集只需转换任务和实现评分，不改工作入口或 Runtime。"""

    def load(self, task_id: str) -> BenchmarkCase:
        """加载白名单公开输入；不得把隐藏测试和答案交给 Agent。"""
        ...

    def evaluate(
        self, case: BenchmarkCase, artifact: RunArtifact, output: Path, cli: DockerCLI
    ) -> dict[str, Any]:
        """仅在工作运行停止后，使用工件在独立副本评分。"""
        ...

    def calibrate(
        self, case: BenchmarkCase, config: TaskConfig, output: Path, cli: DockerCLI
    ) -> dict[str, Any]:
        """检查缺陷版本失败、参考补丁通过；结果不能算成 Agent 成功率。"""
        ...


def dataset_adapter(
    name: str,
    root: Path,
    *,
    review: ReviewEvaluationConfig | None = None,
    model: ModelSettings | None = None,
) -> DatasetAdapter:
    """显式选择已实现的数据集适配器，不为未知数据集伪造通用评分。"""
    if name == "swebench_lite":
        from repoharness.evaluation.fix_dataset import SWEBenchLiteAdapter

        return SWEBenchLiteAdapter(root)
    if name == "reviewbench":
        # 延迟导入具体适配器，公共协议不依赖任一 Review 评分实现。
        from repoharness.evaluation.review_dataset import ReviewBenchAdapter

        return ReviewBenchAdapter(root, review, model)
    raise ValueError("尚未实现该数据集的适配器：" + name)
