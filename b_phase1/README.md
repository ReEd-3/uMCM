# B 题第一问实现

从 12 份原始工作簿生成计划审计和任务，使用固定计划的共同匀速模型派车，并从导出的结果独立回放五台行车。代码覆盖开发清单 1–4。

## 运行

在工作区根目录执行以下 PowerShell 命令。当前工作区的 `.phase1-deps` 已安装求解及读表库。如需在新环境重建，先执行 `python -m pip install -r b_phase1/requirements.txt --target .phase1-deps`。

```powershell
$env:PYTHONPATH = (Resolve-Path '.phase1-deps').Path
python -m b_phase1 audit
python -m b_phase1 demo
python -m b_phase1 window --config b_phase1/example_window.json --time-limit 30
python -m b_phase1 replay b_outputs/window/exact/solution.json --out b_outputs/window/replay_check.json
python -m pytest -q b_phase1
```

`audit` 会自动查找含出钢计划的附件目录，也可通过 `--data` 指定。排程支持 `--method insertion`、`--method exact` 和 `--method both`。每个 SCIP 实例按给定时限分两阶段求解。重放命令从结果 JSON 重新读取快照、动作时刻与轨迹，无需启动求解器。

## 输入及模型口径

- `audit` 读取原表时间、设备和行号，以严格匹配关联同一物理事件。它保留未匹配及冲突记录。原表设备标签的重叠需结合生效版本和物理席位核准；审计中保留这一条件。
- `example_window.json` 选用 `26CD4985` 和 `26BD6185` 的固定计划。工位坐标、钢包吊载重量、可达性配置、回程耗时及在途初态按显式情景设定。本算例的期初在途空包为构造输入。时段内其他炉次未纳入该小窗的资源竞争。
- `refining` 以炉次和工序指定具体站点。也可一个工序写候选站点数组。程序对有限组合分别构建带物理席位的模型，比较通过回放的词典序目标。只有所有候选模型有结论并且最佳解两级证优时才给出组合意义下的 `OPTIMAL`。
- `handoffs` 可为设备指定相互独立的入位与出位，`allowed_cranes` 可限制站点对的行车资格。资源占用以单个物理席位建模，多席资源可配置成独立席位。配置中的 `blocks` 可导入窗口内已占用或停用的资源时段。
- 行车共速，一维运行，可在各自允许区间停驻。吊段的轨道运行时间为距离除以速度，起放按瞬时事件处理。正时长的厂外运输或工序按外部服务活动建模。这个版本按给定快照求解一个窗口。

## 输出和状态

| 路径 | 内容 |
|---|---|
| `b_outputs/audit/plan.csv`、`events.csv`、`equipment_events.csv` | 计划、标准事件及设备明细，均带出处。 |
| `b_outputs/audit/links.csv`、`match_issues.csv`、`audit.csv` | 源事件配对、待核记录和计划审计发现。 |
| `b_outputs/audit/provisional_legs.csv` | 路线推导的重包段与待拆回程。 |
| `b_outputs/{demo,window}/{insertion,exact}/` | 任务、动作顺序、轨迹段、资源占用、逐段等待、最小车距及求解证据。 |

`INPUT_CONFLICT` 表示在配置的固定计划解释下检测到冲突。`MISSING_INPUT` 给出缺参项。`MODEL_INFEASIBLE` 适用于当前模型输入。`UNKNOWN` 表示启发式未完成或限时内没有可交付解。`FEASIBLE` 和 `OPTIMAL` 都需要独立回放通过，两级证优时才报 `OPTIMAL`。目标比较采用秒与米的数值容差。

## 10 月 11 日四小时验证

```powershell
$env:PYTHONPATH = (Resolve-Path '.phase1-deps').Path
python -m b_phase1.stage1 --time-limit 35
python -m b_phase1 replay b_outputs/stage1/baseline/solution.json --out b_outputs/stage1/independent_check.json
```

主报告时段是 10:00–14:00。模型带上至 19:00 的尾段，以便给主时段内炉次核对后续交接。尾段只包含选中炉次及期初回程。两次状态表按指定时刻的同步动作执行后取样。

- `cohort.csv` 列出当时仍在各工序流转的 17 炉。`initial_evidence.csv` 有期初工序位置与历史回程的证据和假设。`input_evidence.csv` 包含实际与情景的设备、重量和缺失状态。
- `strict_plan_report.json` 保存严格连续浇铸口径下的输入冲突。`cast_intervals.csv` 保留原计划间隔。模拟在保留这些时刻的情景下检验行车、钢包交接和资源占位。
- `four_hour_activities.csv`、`four_hour_trajectory.csv`、`four_hour_waits.csv` 对应主时段。`at_1000*`、`at_1400*` 对应两个边界。`comparison` 是首末行车位置固定、工序与外部服务时刻固定的局部对照。
- `four_hour_schedule.png` 和 `.svg` 共用时间轴，展示吊运与五车位置。轨道几何、初态、交接席位、未记录的回程状态由情景给定。模型中设有热修前后暂存位置和独立渡车资源。两条跨多日且无法重建期初占用的原始回程记录单列待核。
