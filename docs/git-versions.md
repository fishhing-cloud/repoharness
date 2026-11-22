# Git 代码版本与测试绑定

新运行的工作区版本统一由 Git 生成，适用于本地任务与 GitHub 任务。
历史评测结果不重写，数据集和评分流程保持原样；新结果中的版本 ID 语义改为 Git tree。

| 标识 | 含义 | 何时变化 |
|---|---|---|
| starting_commit / base_commit / head_commit | GitHub 上冻结的历史提交 | 创建新任务、选择新历史版本 |
| workspace_version / snapshot_version | 过滤后的当前代码树的 Git tree ID | 文件内容、路径、增删变化 |
| Fix base_version | 修复开始前代码的 Git tree ID | 在任务中固定 |
| edit_file.before_blob / after_blob | 文件原始字节的 Git blob ID | 文件字节变化 |

例如，起始 commit 是 C，初始代码树是 T0。Agent 编辑后 HEAD 仍是 C，但代码树变成 T1。
测试结果记 `workspace_version=T1`；再编辑得到 T2 后，T1 的测试不能证明 T2 已通过。
将内容恢复成 T1，会重新得到同一个树 ID。相同代码放在不同路径的工作副本中，树 ID 相同。

## 对象存储

每个运行默认增加 `git-versions/.git`，用 Git 的 `hash-object` 与 `mktree` 保存 blob/tree。
Windows 深目录中，对象库改放在同一运行树的较短上层目录，避免 Git 仓库 cwd 长度限制；
`git-versions.json` 记录其位置，代码副本保持原处。这些目录均在模型工作区之外，
不被普通文件工具访问，也不挂载进测试容器。
版本对象可由标准 Git 的 `cat-file`、`show` 读取，不是自定义拼接的版本字符串。

不执行 git add / git commit，不修改用户仓库的 index、HEAD、分支或工作文件。
GitHub 工作区自身的 `.git` 仍用于固定历史和 diff；版本对象库独立于这些元数据。
本地目录即使没有 Git 历史，也能使用同样的版本机制。

代码树保留原始字节，关闭 Git 属性过滤器与自动换行转换；CRLF 和 LF 会得到不同 blob。
沿用原来的秘密配置、缓存、链接和 `.git` 排除规则。树按普通文件记录内容和路径，
不把宿主可执行权限作为跨 Windows/Linux 的代码版本依据。

文件清单直接由 Git 批量计算 blob ID，不再先算 SHA-256 再换成 Git blob。
无论是否接入 GitHub，本地普通 Git 仓库、带 `.git` 指针文件的 worktree、无 Git 历史的
目录快照都使用同一接口。原仓库的配置、索引和对象库不会被写入。
重复快照复用已保存的 blob/tree，清单仍重新核验；版本生成期间字节变化会报错，
包括文件修改后又恢复的竞争情况。未提交编辑无需 add/commit 即可得到新 tree。

## 绑定链路

1. 创建副本或准备 GitHub 仓库：保存初始 tree ID。
2. edit_file：原子编辑后返回 before_blob、after_blob 和新的 workspace_version。
3. git_diff / Fix 报告：初始版本和当前版本均使用 tree ID，远端 commit 单独保存。
   所有 Fix 补丁统一调用 Git 比较初始 tree 与当前 tree，不再使用 difflib 或读取可漂移的
   工作目录生成正文；普通本地输入和 GitHub Issue 使用同一路径。
4. run_tests：执行前保存当前 tree ID，执行后再核对；变化则返回 stale_test_result。
5. submit_fix：重新测试最新代码，结果版本必须与当前补丁一致。
6. Review：证据的 snapshot_version 与固定两侧 tree ID 绑定，快照变化即拒绝引用。
   本地目录输入将两侧固定树放入同一任务对象库，由 Git 生成 diff；GitHub PR 继续
   按冻结的 base/head 提交延迟读取 Git diff。变更行均解析 Git hunk，不用 SequenceMatcher。

manifest 的 files 字段直接保存 Git blob ID，files_integrity_algorithm 为 git_blob；
删除与 files 重复的 git_blobs 字段。复制一致性、原目录检查和 Fix 文件核验也比较 blob。
只读兼容入口支持核验旧评测工件和旧环境缓存的 SHA-256 清单，不重写历史结果。
证据原文、工具工件和日志的 SHA-256 完整性校验仍独立保留，不由 build_blob_manifest 生成。

主要代码：`workspaces/git_versions.py`、`workspaces/copy_workspace.py`、
`tools/edit_file.py`、`fix/patch.py`。Docker runner 继续通过统一的 workspace.version()
获取版本，因此不需要分别维护另一套测试版本算法。

Git 官方说明：[hash-object](https://git-scm.com/docs/git-hash-object)、
[mktree](https://git-scm.com/docs/git-mktree)。
