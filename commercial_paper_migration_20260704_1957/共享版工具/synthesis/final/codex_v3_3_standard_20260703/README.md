# 票据买卖智能体标准版本（Codex v3.3 / 2026-07-03）

本目录是后续共同协作的标准版本快照。它保留完整可运行代码、180天满血标准答案、报告附件和基准/结果数据库。

## 1. 标准答案结论

- 决策日：2025-01-02
- 收益评价截止日：2025-06-30
- 求解器：MindOpt 2.3.0 / IPM / 16 threads
- 状态：Optimal
- LP优化目标值：3.5356 亿元
- 业务综合收益（六项勾稽）：7.9588 亿元
- 累计主动买入：5650.00 亿元
- 累计卖出：13495.04 亿元
- 期末现金：2215.63 亿元
- 求解耗时：2209.28 秒；端到端 2266.28 秒
- 模型规模：225.75 万变量、225.72 万约束、1511.68 万非零元

月末票据余额硬约束已校验命中：

| 日期 | 目标/结果（亿元） |
|---|---:|
| 2025-01-31 | 3611 |
| 2025-02-28 | 3583 |
| 2025-03-31 | 3071 |
| 2025-04-30 | 2802 |
| 2025-05-31 | 2367 |
| 2025-06-30 | 2244 |

## 2. 目录说明

| 路径 | 内容 |
|---|---|
| `src/bill_agent/` | Streamlit UI、数据引擎、聚合、LP建模、利率、执行、校验等源码 |
| `scripts/` | 标准答案跑批、报告生成、MPS导出、求解器烟测脚本 |
| `tests/` | 当前回归测试 |
| `docs/codex_docs/` | Codex 版本文档 |
| `standard_answer/reports/` | 180天标准答案综合收益报告与CSV附件 |
| `data/strategy_1231_base.sqlite` | 2024-12-31基准/求解输入库 |
| `data/strategy_1231_standard_answer.sqlite` | 180天标准答案展示/结果库 |

## 3. 启动 UI

在本机 PowerShell 中执行：

```powershell
cd D:\share-workplace\commercial-paper\共享版工具\synthesis\final\codex_v3_3_standard_20260703
$env:PYTHONPATH="$PWD\src"
$env:BILL_DB_PATH="$PWD\data\strategy_1231_standard_answer.sqlite"
python -m streamlit run src\bill_agent\app.py --server.port 8505 --server.headless true
```

若当前 Python 没有 Streamlit，请使用已安装 Streamlit 的 Python 解释器。

## 4. 重新生成报告

报告生成采用“双库口径”：结果库读取最优操作，基准库重建决策日初始持仓，避免执行后库中 `remaining_face_value_cents` 被改写导致余额复原偏差。

```powershell
$env:PYTHONPATH="$PWD\src"
$env:BILL_STANDARD_ANSWER_DB="$PWD\data\strategy_1231_standard_answer.sqlite"
$env:BILL_DB_PATH="$PWD\data\strategy_1231_base.sqlite"
$env:BILL_STANDARD_ANSWER_OUT="$PWD\standard_answer\reports"
python scripts\build_standard_answer_report.py
```

## 5. 后续协作基准

- 利率聚合精度：1bp，不使用利率带降维。
- 12602：被动买入，可主动卖出。
- 基准日是存量快照日；会计收益从基准日次一自然日开始，主动交易从基准日之后第一个工作日开始。
- 到期与现金流：按实际结清日；调休周末视为工作日。
- 商票直贴、商票转贴市场利率：同期限银票转贴收益率 +20bp。
- 主动买入银票：按实际结清月份归属期限，并在符合该结清月份的合同到期自然日中均匀分配。
- RWA：表内为持仓余额×票据权重；表外为卖出未到期金额×CCF×票据权重，其中转贴银票卖出 CCF=20%，其余为100%。
- 目标函数支持综合收益最大化、利息+非息收入最大化、非息收入最大化；支持逐月非息收入最小值约束。
- 正式模型不自动放松硬约束；不可行时另跑最小松弛诊断模型。
- 现有 180 天标准答案是 v3.3 历史结果；处理逻辑 v2 已落地，若要得到新 RWA/目标函数口径下的标准答案，需要基于新基础数据重新导入并重跑。
## 6. UI 重设计与性能优化

- `docs/UI_REDESIGN_AND_PERFORMANCE_PLAN.md`：基于 ui-ux-pro-max 方法论的 UI 重设计方案与加载速度优化方法论。
- `docs/UI_IMPLEMENTATION_TASKS.md`：可直接拆给后续 Agent 的实现任务清单。

## 7. Scenario comparison data

- `scenario_rate_paths` stores actual and simulated forecast paths for
  `TRANSFER`, `DR001`, and `NCD` rates under one scenario id.
- `actual_strategy_trades` stores placeholder actual-strategy trade ledgers
  shaped like passive direct/passive transfer purchase rows. Replace these
  rows after real transaction ledgers are uploaded.
- `scripts/generate_scenario_simulation.py` populates
  `baseline_20241231_actual_vs_forecast` for 2025-01-01 through 2026-05-31.
  Trades start on 2025-01-02 because 2025-01-01 is not executable.

