"""独立执行 F2P/P2P 检查；使用结构化测试报告，不从截断的工具预览猜测结果。"""

import ast
import json
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from repoharness.contracts import RunResult
from repoharness.evaluation.patches import apply_patch
from repoharness.execution.config import TaskConfig, TestEntry
from repoharness.execution.docker_cli import DockerCLI
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.sessions.artifacts import write_json
from repoharness.workspaces.copy_workspace import create_workspace


def read_junit(path: Path) -> list[dict[str, str]]:
    """有界解析 JUnit，禁止 DTD/实体；保留失败、跳过与 xfail 的区别。"""
    with path.open("rb") as stream:
        raw = stream.read(2 * 1024 * 1024 + 1)
    text = raw.decode("utf-8-sig")
    if len(raw) > 2 * 1024 * 1024 or "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("测试报告超限或包含实体声明")
    tree = ET.fromstring(text)
    records = []
    for case in tree.iter("testcase"):
        status = "passed"
        if case.find("failure") is not None or case.find("error") is not None:
            status = "failed"
        elif (skipped := case.find("skipped")) is not None:
            status = "xfailed" if "xfail" in skipped.get("type", "").lower() else "skipped"
        records.append(
            {
                "name": case.get("name", ""),
                "classname": case.get("classname", ""),
                "file": case.get("file", ""),
                "status": status,
            }
        )
    if not records:
        raise ValueError("测试报告没有实际测试记录")
    return records


def grade_group(
    expected: list[str], records: list[dict[str, str]], *, maintenance: bool
) -> dict[str, Any]:
    """按文件、类和测试名匹配，参数 ID 截断仅在唯一语义一致时允许前缀匹配。"""
    results = []
    for nodeid in expected:
        pieces = nodeid.split("::")
        filename, name = pieces[0], pieces[-1]
        module = filename.removesuffix(".py").replace("/", ".")
        classname = module + ("." + ".".join(pieces[1:-1]) if len(pieces) > 2 else "")
        truncated = name.count("[") > name.count("]")
        matched = [
            record
            for record in records
            if (record["name"] == name or truncated and record["name"].startswith(name))
            and (
                record["classname"] == classname
                or record["file"].replace("\\", "/") == filename
                or record["file"].replace("\\", "/").endswith("/" + filename)
            )
        ]
        if not matched:
            # 某些旧 pytest 使用相对测试根的 classname；有歧义时不承认匹配。
            suffix = Path(filename).stem + ("." + ".".join(pieces[1:-1]) if len(pieces) > 2 else "")
            matched = [
                record
                for record in records
                if record["name"] == name and record["classname"].endswith(suffix)
            ]
            if len({(item["classname"], item["file"]) for item in matched}) > 1:
                matched = []
        statuses = [record["status"] for record in matched]
        allowed = {"passed", "xfailed", "skipped"} if maintenance else {"passed", "xfailed"}
        ok = bool(statuses) and all(status in allowed for status in statuses)
        results.append({"test": nodeid, "ok": ok, "statuses": statuses, "missing": not statuses})
    passed = sum(1 for item in results if item["ok"])
    return {
        "passed": passed,
        "total": len(expected),
        "all_satisfied": passed == len(expected),
        "tests": results,
    }


def normalize_test_ids(root: Path, files: list[str], labels: list[str]) -> list[str]:
    """将 SymPy 等数据集的裸函数名映射为唯一节点；只静态读取隐藏补丁涉及的测试文件。"""
    if all("::" in label for label in labels):
        return labels
    candidates: dict[str, list[str]] = {}

    def visit(nodes: list[ast.stmt], filename: str, classes: tuple[str, ...] = ()) -> None:
        """索引模块函数和测试类方法，不执行测试源码，也不扫描无关测试文件。"""
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                candidates.setdefault(node.name, []).append(
                    "::".join((filename, *classes, node.name))
                )
            elif isinstance(node, ast.ClassDef):
                visit(node.body, filename, (*classes, node.name))

    for filename in files:
        path = (root / filename).resolve()
        if not path.is_relative_to(root.resolve()) or path.is_symlink():
            raise ValueError("测试节点映射路径越界")
        if path.is_file() and path.suffix == ".py":
            visit(ast.parse(path.read_text(encoding="utf-8-sig")).body, filename)
    normalized = []
    for label in labels:
        if "::" in label:
            normalized.append(label)
            continue
        matches = candidates.get(label, [])
        if len(matches) != 1:
            raise ValueError(f"测试标注无法唯一映射：{label}，候选数 {len(matches)}")
        normalized.append(matches[0])
    return normalized


class FixEvaluator:
    """评测数据与 Agent 副本分离；只读取最终 patch，结果不会反馈给 Loop。"""

    def __init__(self, task: Path, config: TaskConfig, cli: DockerCLI | None = None) -> None:
        """绑定数据包任务和已准备好的镜像，不把答案挂载到 Agent 容器。"""
        self.task = task.resolve()
        self.config = config
        self.cli = cli or DockerCLI()
        self.private = self.task.parents[2] / "evaluation/fix" / self.task.name

    def evaluate(
        self,
        patch: str,
        output: Path,
        run: RunResult | None = None,
        *,
        reference: bool = False,
    ) -> dict[str, Any]:
        """在新副本应用生产补丁和隐藏测试，保存逐条结果及实际 API usage。"""
        started = time.monotonic()
        output.mkdir(parents=True, exist_ok=True)
        result: dict[str, Any] = {
            "instance_id": self.task.name,
            "resolved": False,
            "status": "evaluating",
            "reference_run": reference,
            "error_type": None,
            "patch_applied": False,
        }
        try:
            row = json.loads((self.private / "original-instance.json").read_text(encoding="utf-8"))
            if row["instance_id"] != self.task.name:
                raise ValueError("评测任务 ID 与原始记录不一致")
            workspace = create_workspace(self.task / "repo", output / "workspaces")
            if reference:
                patch = row["patch"]
            if patch.strip():
                apply_patch(workspace.path, patch, self.config)
            patched_tests = apply_patch(
                workspace.path, row["test_patch"], self.config, tests_only=True
            )
            result["patch_applied"] = bool(patch.strip())
            f2p = row["FAIL_TO_PASS"]
            p2p = row["PASS_TO_PASS"]
            if isinstance(f2p, str):
                f2p = json.loads(f2p)
            if isinstance(p2p, str):
                p2p = json.loads(p2p)
            if not f2p:
                raise ValueError("缺陷任务必须有非空 F2P 测试集合")
            original_ids = f2p + p2p
            normalized = normalize_test_ids(workspace.path, patched_tests, original_ids)
            result["test_id_mapping"] = dict(zip(original_ids, normalized, strict=True))
            f2p, p2p = normalized[:len(f2p)], normalized[len(f2p):]
            test_files = sorted({name.split("::")[0] for name in f2p + p2p})
            argv = (
                "python",
                "-m",
                "pytest",
                *test_files,
                "-q",
                "--junitxml=/reports/junit.xml",
            )
            config = self.config.model_copy(
                update={
                    "tests": {"evaluate": TestEntry(argv=argv, timeout_seconds=300)},
                    "reports": ("junit.xml",),
                }
            )
            execution = DockerTestRunner(workspace, config, self.cli).execute("evaluate")
            result["execution"] = execution.model_dump(mode="json")
            if execution.error_type not in {None, "tests_failed"}:
                result.update(status="environment_error", error_type=execution.error_type)
                return result
            if "junit.xml" not in execution.reports:
                result.update(status="evaluation_error", error_type="missing_test_report")
                return result
            records = read_junit(Path(execution.reports["junit.xml"]))
            if execution.exit_code not in {0, 1}:
                result.update(
                    status="environment_error", error_type="pytest_collection_or_runner_error"
                )
                return result
            result["FAIL_TO_PASS"] = grade_group(f2p, records, maintenance=False)
            result["PASS_TO_PASS"] = grade_group(p2p, records, maintenance=True)
            result["resolved"] = bool(
                result["patch_applied"]
                and result["FAIL_TO_PASS"]["all_satisfied"]
                and result["PASS_TO_PASS"]["all_satisfied"]
            )
            result["status"] = "resolved" if result["resolved"] else "unresolved"
            result["skipped_tests"] = sum(item["status"] == "skipped" for item in records)
            if not workspace.original_unchanged():
                raise ValueError("评测期间原始任务源码变化")
        except Exception as error:
            result.update(
                status="evaluation_error",
                error_type=type(error).__name__,
                reason=str(error),
            )
        finally:
            result["evaluation_seconds"] = round(time.monotonic() - started, 3)
            if run is not None:
                result["runtime"] = {
                    "status": run.status,
                    "rounds": run.rounds,
                    **run.tool_metrics(),
                }
                result["usage"] = {}
                for name in ("input_tokens", "output_tokens"):
                    values = [getattr(usage, name) for usage in run.usages]
                    result["usage"][name] = (
                        sum(values)
                        if values and all(value is not None for value in values)
                        else None
                    )
            write_json(output / "evaluation.json", result)
        return result
