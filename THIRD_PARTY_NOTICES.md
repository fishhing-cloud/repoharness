# Sources and attribution

The primary learning reference is shareAI-lab/learn-claude-code:
https://github.com/shareAI-lab/learn-claude-code

Locally consulted lessons:
- s01_agent_loop/agent_loop.py
- s02_tool_use/tool_use.py
- s08_context_compact/context_compact.py (future context boundary)

The day-one implementation independently rewrites the model/tool feedback pattern and dispatch-map idea into typed, modular interfaces. The upstream MIT notice is retained in licenses/learn-claude-code-MIT.txt.

PR Review scenario reference:
https://github.com/csy-csy123/pr-review-agent-council

Its explicit tools, structured findings, and evidence-oriented review flow inform future task modules. No source from that repository is copied into the day-one implementation. Review business logic and multi-agent roles are not implemented today.

Any later reuse of third-party source must preserve its applicable license and attribution.
