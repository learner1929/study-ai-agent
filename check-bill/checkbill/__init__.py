"""清结算差错智能治理 Agent - 主包。

分层结构(见 docs/technical-design.md v2.0):
- recon/  : 对账引擎(M1, 纯规则代码, 不允许 LLM 参与)
- agent/  : 治理 Agent(M3/M4, LangGraph 工作流)
- api/    : FastAPI 工作台后端(M4)
"""
