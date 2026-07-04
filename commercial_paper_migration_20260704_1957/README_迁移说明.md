# 票据买卖智能体迁移包说明

生成时间：2026-07-04 19:57  
来源机器目录：`D:\share-workplace\commercial-paper`  
当前业务版本：Codex v3.3 + 处理逻辑 v2

压缩包位置：`D:\share-workplace\commercial-paper\文件迁移文件夹\commercial_paper_migration_20260704_1957.zip`  
压缩包校验：以同目录下 `commercial_paper_migration_20260704_1957.zip.sha256` 为准。

## 1. 迁移包内容

```text
commercial_paper_migration_20260704_1957/
├── 根目录协作文件/
│   ├── DASHBOARD.md
│   ├── WORKFLOW.md
│   └── COLLABORATION_RULES.md
├── Codex共享区/
│   ├── status/current.md
│   └── reports/领导汇报-业务实现总结.md
└── 共享版工具/
    ├── CONTEXT.md
    ├── README.md
    ├── docs/
    │   ├── MODEL_SPEC.md
    │   ├── ARCHITECTURE.md
    │   └── adr/
    ├── 基础数据/
    │   ├── 基准日持仓.xlsx
    │   ├── 被动直贴买入.xlsx
    │   ├── 被动商票买入.xlsx
    │   ├── DR001和NCD.xlsx
    │   └── 【2025-202605】票交所国股收益率.xlsx
    └── synthesis/final/codex_v3_3_standard_20260703/
        ├── src/
        ├── scripts/
        ├── tests/
        ├── data/
        │   ├── strategy_1231_base.sqlite
        │   ├── strategy_1231_standard_answer.sqlite
        │   └── strategy_1231_v2_30d.sqlite
        └── standard_answer/reports/
```

未打包内容：其他 Agent 私有工作区、`.git`、本机 Python 环境、MindOpt 安装目录、临时缓存。

## 2. 当前最新逻辑口径

- 基准日是存量快照日；会计收益从基准日次一自然日开始。
- 以 `2024-12-31` 为基准日时，会计开始日为 `2025-01-01`，首个主动操作日为 `2025-01-02`。
- 商票直贴、商票转贴市场利率 = 同期限银票转贴收益率 +20bp。
- 表内 RWA = 持仓余额 × 票据权重。
- 表外 RWA = 卖出未到期金额 × CCF × 票据权重；转贴银票卖出 CCF=20%，其余 CCF=100%。
- 目标函数支持：综合收益最大化、利息+非息收入最大化、非息收入最大化。
- 支持逐月非息收入最小值约束 C10。
- 正式满血求解走 MindOpt；`scipy.optimize.linprog` 仅作为小模型/fallback。当前建模层仍依赖 `scipy.sparse`。

## 3. 30D 小测试结果

测试库：`共享版工具/synthesis/final/codex_v3_3_standard_20260703/data/strategy_1231_v2_30d.sqlite`

| 项目 | 结果 |
|---|---:|
| 基准日 | 2024-12-31 |
| 会计区间 | 2025-01-01 ~ 2025-01-30 |
| LP组数 | 29,527 |
| 主动买入族 | 114 |
| 变量数 | 571,695 |
| 等式约束 | 135,662 |
| 不等式约束 | 435,984 |
| 非零元 | 3,536,293 |
| 建问题耗时 | 9.78 秒 |
| 建模型耗时 | 10.83 秒 |
| MindOpt求解耗时 | 332.86 秒 |
| 端到端耗时 | 353.47 秒 |
| 求解状态 | Optimal |
| LP目标值 | 42,435,635.45 元 |
| 累计主动买入 | 350.00 亿元 |
| 累计卖出 | 345.86 亿元 |
| 期末现金 | 42.28 亿元 |

注意：本次 30D 截止到 `2025-01-30`，未覆盖 `2025-01-31`，因此月末余额约束为空。若要检查 1 月月末 C2，请跑 31D 或把截止日设为 `2025-01-31`。

## 4. 在新电脑继续工作

建议把本迁移包放回：

```powershell
D:\share-workplace\commercial-paper\文件迁移文件夹\commercial_paper_migration_20260704_1957
```

进入标准版目录：

```powershell
cd D:\share-workplace\commercial-paper\文件迁移文件夹\commercial_paper_migration_20260704_1957\共享版工具\synthesis\final\codex_v3_3_standard_20260703
```

如果要启动 UI：

```powershell
$env:PYTHONPATH="$PWD\src"
$env:BILL_DB_PATH="$PWD\data\strategy_1231_standard_answer.sqlite"
python -m streamlit run src\bill_agent\app.py --server.port 8505 --server.headless true
```

如果要复跑 30D MindOpt smoke：

```powershell
$env:BILL_DB_PATH="$PWD\data\strategy_1231_v2_30d.sqlite"
$env:BILL_START="2024-12-31"
$env:BILL_HORIZON_DAYS="30"
$env:MINDOPT_MAX_TIME="1800"
$env:MINDOPT_THREADS="16"
python scripts\smoke_mindopt_model.py
```

如果要用新基础数据重新建库：

```powershell
$DATA="D:\share-workplace\commercial-paper\文件迁移文件夹\commercial_paper_migration_20260704_1957\共享版工具\基础数据"
python -c "import sys; sys.path.insert(0,'src'); from bill_agent.cli import main; sys.argv=['bill_agent','import-data','--data-dir',r'$DATA','--database',r'.\data\strategy_1231_v2_new.sqlite']; raise SystemExit(main())"
```

## 5. 新电脑依赖提醒

至少需要：

- Python 3.11+；当前源机器使用 Python 3.14；
- `numpy`、`pandas`、`scipy`、`openpyxl`、`streamlit`；
- MindOpt CLI/求解器可用，并保证脚本可调用；
- 若只看 UI，可先不装 MindOpt；若跑满血 LP，需要 MindOpt。

## 6. 下一步建议

1. 先在新电脑复跑 30D smoke，确认环境和 MindOpt 正常。
2. 跑 31D，覆盖 `2025-01-31`，检查 C2 月末余额目标命中。
3. 若 31D 正常，再跑 90D / 180D v2 标准答案。
4. 把三种目标函数和逐月非息收入最小值接入 UI 参数区。

