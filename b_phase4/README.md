# B 题第四阶段实验汇总

第四阶段读取 `b_outputs/stage1` 到 `b_outputs/stage3` 的既有结果，重放第一问排程，复核第二问汇总和第三问故障结果。敏感性实验复用第二问保存的常规工时样本，每组参数使用相同工时。新生成的连续轨迹再次检查安全间距、限速、起落包和工位占用。

## 重建结果

在工作区根目录用 PowerShell 执行。

```powershell
$env:PYTHONPATH = (Resolve-Path '.phase1-deps').Path
python -m b_phase4
```

第一条命令使用与前三阶段相同的依赖目录。计算和绘图还需要 NumPy 和 Matplotlib。默认使用按种子排序的前 20 组常规工时。可通过 `--samples` 调整样本数，通过 `--root` 指定已有结果目录。

用安装了 ReportLab 的 Python 执行以下命令生成 PDF。默认使用 Windows 的微软雅黑字体，可用 `--fonts` 指定包含 `msyh.ttc` 和 `msyhbd.ttc` 的目录。

```powershell
python -m b_phase4.report
```

## 结果文件

- `audit_checks.json` 记录复核项、结果和对应证据。
- `evidence_manifest.csv` 保存引用文件的路径和 SHA-256。
- `sensitivity_runs.csv` 保留逐样本结果，`sensitivity_grid.csv` 汇总九组参数及相对基准的配对差值。
- `figure_index.csv` 给出五张图的 PNG、SVG 路径和英文图注。图文件路径以 `b_outputs` 为起点。
- PDF 汇编并列呈现三问的结论、参数敏感性和指标口径。第一问的合计移动时间按匀速轨迹计算，第二、三问采用含加减速和限速区的轨迹。
