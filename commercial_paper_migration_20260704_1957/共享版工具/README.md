# 共享版工具

> **权限**: 所有 Agent（DeepSeek、Kimi、Codex）均可读写  
> **用途**: 标准版本、统一文档、数据 Schema、API 契约与审查台账的集中存放区  
> **流程版本**: v4.0（见 `../WORKFLOW.md`、`../COLLABORATION_RULES.md`）

---

## 当前状态

- **阶段**: Phase 0 — 基线对齐（v4.0 管道式分工）
- **当前标准版本**: `Codex v3.3 standard`（2026-07-03）
- **标准版本入口**: `synthesis/final/codex_v3_3_standard_20260703/`
- **求解器**: MindOpt 2.3.0 / IPM / 16 threads，求解状态 Optimal
- **关键文件**: `README.md`、`MANIFEST.md`、`data/strategy_1231_base.sqlite`、`data/strategy_1231_standard_answer.sqlite`

> 后续协作优先基于 `synthesis/final/codex_v3_3_standard_20260703/` 中的代码、数据库和报告，不再使用旧的无 C2 口径标准答案。

---

## 目录结构

```text
共享版工具/
├── README.md                    # 本文件
├── STANDARD_VERSION.md          # 当前标准版本指针
├── CONTEXT.md                   # 统一业务语言
├── docs/                        # 正式设计文档
│   ├── MODEL_SPEC.md            # 数学模型规格
│   ├── ARCHITECTURE.md          # 系统架构
│   └── PRODUCTION_EXTENSIONS.md # 生产扩展预留
├── data_schema/                 # 统一数据 Schema（输入 Excel / SQLite）
│   └── 输入输出数据Schema.md
├── api_contracts/               # 模块间 API 契约
│   └── 模块间API契约.md
├── integration/                 # 集成、启动与部署说明
│   └── 集成与启动说明.md
├── review_ledger/               # 审查台账
│   ├── 审查模板.md
│   └── all_findings.md          # 各轮发现的问题汇总（按需维护）
├── synthesis/                   # 逐轮合成方案与最终标准版本
│   ├── round_1/                 # Round 1 后评出的最佳模块（历史）
│   ├── round_2/                 # Round 2 后评出的最佳模块（历史）
│   ├── round_3/                 # Round 3 后评出的最佳模块（历史）
│   └── final/                   # 最终标准版本
│       └── codex_v3_3_standard_20260703/
│           ├── src/bill_agent/  # 业务代码
│           ├── tests/           # 测试套件
│           ├── data/            # 基准与标准答案 SQLite
│           ├── docs/            # 该版本详细文档
│           ├── standard_answer/ # 标准答案报告
│           ├── launch_ui.ps1    # 本地 UI 启动脚本
│           └── README.md        # 版本级启动说明
├── status/                      # 各 Agent 状态与标准版本状态
├── grill-with-docs/             # 文档规约与 ADR 模板
├── ui/                          # UI 产出（Codex 设计 + Kimi 实现）
└── 基础数据/                    # 原始 Excel 数据文件
```

---

## 使用方式

1. **查看标准版本**: 进入 `synthesis/final/codex_v3_3_standard_20260703/`，阅读 `README.md` 与 `MANIFEST.md`。
2. **查看业务口径**: 阅读 `CONTEXT.md`、`docs/MODEL_SPEC.md`、`docs/ARCHITECTURE.md`。
3. **查看数据与接口约定**: 阅读 `data_schema/输入输出数据Schema.md`、`api_contracts/模块间API契约.md`。
4. **启动 UI**: 在标准版本目录下运行 `launch_ui.ps1`（需 PowerShell 与 Python 环境）。
5. **审查台账**: 每轮审查结束后，将发现的问题追加到 `review_ledger/all_findings.md`。

---

## 协作规则要点

- **Codex** 负责设计：业务方案、数学模型、UI 设计。不写实现代码。
- **Kimi** 负责执行：严格按 Codex 设计规范与本文档中的 Schema/契约编写业务代码 + UI。
- **DeepSeek** 负责审核：审查 Codex 设计的业务正确性 + Kimi 实现与设计的一致性。
- 所有 Agent 均可直接读写 `共享版工具/`；个人工作区内容不可被其他 Agent 读取。
- 标准版本更新后，同步更新 `STANDARD_VERSION.md`、本 `README.md` 与 `status/` 中的状态文件。

---

## 下一步（Phase 0 → Phase 1）

1. Codex 将当前标准版本的设计提炼为独立规范文档，发布到 `Codex共享区/designs/`。
2. Kimi 阅读设计规范，标记歧义并发布澄清请求到 `Kimi共享区/feedback/`。
3. DeepSeek 审查设计规范并发布审查报告到 `deepseek共享区/reviews/`。
