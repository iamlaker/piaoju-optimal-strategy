# 票据最优策略驾驶舱

这是票据策略线性规划、MindOpt 跑批和 Streamlit 驾驶舱的当前工作仓库。当前代码主线位于：

`commercial_paper_migration_20260704_1957/共享版工具/synthesis/final/codex_v3_3_standard_20260703`

## 当前能力

- 基于 SQLite 票据台账、利率曲线、约束配置构建滚动线性规划模型。
- 支持 SciPy HiGHS、HiGHS/MPS、MindOpt CLI detached job 三类求解路径。
- MindOpt 跑批已独立为后台进程：
  - `scripts/mindopt_job_runner.py start`
  - `scripts/mindopt_job_runner.py status`
  - `scripts/mindopt_job_runner.py stop`
  - `scripts/mindopt_job_runner.py finalize`
  - `scripts/mindopt_job_runner.py diagnose-iis`
- UI 支持“参数配置 -> 后台跑批 -> 任务状态 -> 固化结果 -> 结果版本展示”流程。
- UI 结果选择按“基准日 / 收益测算日 / 周期”归类，并默认展示最新可展示结果。
- 基准日总览改为从当前 SQLite 动态计算，不再使用固定旧口径。
- MindOpt IIS 诊断会把 MPS 行号映射回业务约束标签，辅助定位不可行硬约束。

## 代码结构

| 路径 | 说明 |
|---|---|
| `src/bill_agent/` | 领域对象、数据库、导入、聚合、LP 建模、求解、Streamlit UI |
| `scripts/` | MindOpt/HiGHS 跑批、MPS 导出、标准答案报表生成 |
| `tests/tests/` | 单元测试和 Streamlit 轻量回归测试 |
| `docs/codex_docs/` | 模型、架构、UI 说明文档 |
| `docs/sql/schema.sql` | SQLite schema，来自 `src/bill_agent/db.py` 的 `SCHEMA_SQL` |
| `launch_ui.ps1` | 本地启动脚本 |

## 本地启动

```powershell
cd "D:\workspace\commercial paper\commercial_paper_migration_20260704_1957\共享版工具\synthesis\final\codex_v3_3_standard_20260703"
$env:PYTHONPATH="$PWD\src"
python -m streamlit run src\bill_agent\app.py --server.port 8501 --server.address 127.0.0.1
```

如果没有本地数据文件，UI 会启动，但标准答案图表需要把 SQLite 和报表 CSV 放回 `data/`、`standard_answer/` 对应目录，或通过环境变量指定。

## 数据与 SQL

本仓库跟踪 SQL schema，不跟踪大体积业务 SQLite、Excel 和生成 CSV：

- SQLite 二进制结果库最大超过 400MB，超过 GitHub 普通文件限制。
- 原始 Excel、标准答案 CSV、`.mps`、`.sol`、solver log 都是本地或可再生产物。
- schema 文件已提交到 `docs/sql/schema.sql`。

常用数据文件名约定：

| 文件 | 说明 |
|---|---|
| `data/strategy_1231_v2_reimport.sqlite` | V2 重新入库后的基础数据 |
| `data/strategy_1231_v2_reimport_181d_solutiontarget1.sqlite` | 181D MindOpt 固化结果 |
| `standard_answer/reports_181d_v2/` | 181D 标准答案报表目录 |

## MindOpt 跑批

示例：

```powershell
$root = "D:\workspace\commercial paper\commercial_paper_migration_20260704_1957\共享版工具\synthesis\final\codex_v3_3_standard_20260703"
cd $root
$env:PYTHONPATH="$PWD\src"

python scripts\mindopt_job_runner.py start `
  --database data\strategy_1231_v2_reimport.sqlite `
  --standard-db data\strategy_1231_job_181d.sqlite `
  --job-dir jobs\mindopt_manual_181d `
  --start 2024-12-31 `
  --horizon-days 181 `
  --max-time 14400 `
  --threads 16 `
  --method 2 `
  --copy-input-to-standard

python scripts\mindopt_job_runner.py status --job-dir jobs\mindopt_manual_181d
python scripts\mindopt_job_runner.py finalize --job-dir jobs\mindopt_manual_181d
python scripts\mindopt_job_runner.py diagnose-iis --job-dir jobs\mindopt_manual_181d
```

MindOpt 默认可执行文件路径在 `scripts/mindopt_job_runner.py` 和 `src/bill_agent/lp.py` 中配置为：

`D:\Program Files (x86)\mindopt\2.3.0\win64-x86\bin\mindopt.exe`

## 当前 181D 结果口径

最近一次 181D MindOpt detached job：

- 状态：`OPTIMAL`
- 周期：`2025-01-01` 至 `2025-06-30`
- 求解耗时：约 `1063s`
- LP 变量数：`3,617,381`
- 等式约束：`551,178`
- 不等式约束：`3,065,890`
- 非零元：`24,179,327`
- 目标值：约 `135,043,851.24`

这些结果文件不进入 Git；后续 Agent 可通过本地工作机上的 `data/` 和 `standard_answer/` 目录复用。

## 测试

```powershell
cd "D:\workspace\commercial paper\commercial_paper_migration_20260704_1957\共享版工具\synthesis\final\codex_v3_3_standard_20260703"
$env:PYTHONPATH="$PWD\src"
python -m unittest tests.tests.test_app_paths tests.tests.test_jobs tests.tests.test_mindopt_job_runner tests.tests.test_lp
```

当前核心验证：`32 tests OK`。

## 给后续 UI Agent 的提示

- 主 UI 文件是 `src/bill_agent/app.py`。
- 后台任务注册和结果选择逻辑在 `src/bill_agent/jobs.py`。
- UI 当前是功能优先版本，适合整体重做信息架构和视觉设计。
- 不要把长求解放进 Streamlit 请求生命周期；继续使用 `mindopt_job_runner.py` 独立进程。
- 结果展示必须跟随选中的 job，不要重新写死到单一 SQLite 或单一报表目录。
- “基准日总览”现在是当前 SQLite 的基准日静态盘面；未来经营路径来自标准答案 CSV。
