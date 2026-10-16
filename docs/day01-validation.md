> Historical record of the original day-one entry. For the current interactive program, see simple-entry-validation.md.

# First-day validation

- Date: 2026-10-14 (Asia/Shanghai).
- Environment: Conda repo; Python 3.12.15; user-level packages disabled.
- Tests: 52 passed, 1 skipped.
- Ruff: all checks passed.
- Mypy: no issues in 17 source files.
- CLI demo: completed; 2 model rounds; 1 actual read_file execution.

The skipped test needs Windows symlink creation privileges. Absolute-path and parent-directory escape tests passed.

The model is ScriptedModel during offline validation. No paid API request or model-quality benchmark was run. The compatible adapter was validated against mocked HTTP exchanges.

Core behavior exercised: sequential batches, matching tool_call_id observations, unknown tools, invalid JSON and schema arguments, tool errors, empty/truncated/filtered responses, duplicate IDs, cancellation, round/tool budgets, workspace boundaries, and isolated conversation state.
