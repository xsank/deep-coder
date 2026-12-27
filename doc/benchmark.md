# 开发与评测

[文档目录](README.md) · [项目首页](../README.md)

## 本地开发

```bash
python -m pip install -e ".[dev,build]"
make check
make coverage
python -m benchmarks.context_size
python benchmarks/compare.py > replay.json
python -m build
make vscode
```

`make vscode` 使用 Node.js 20 和 npm，生成包含运行依赖的 VSIX。包锁保留版本和完整性摘要，使用本机 npm 源。`make check` 会校验 Python 与插件版本，并执行离线回放。在 Linux 上还会通过伪终端测试计划确认、写文件和运行测试。

`python -m benchmarks.context_size` 使用 12 道历史题和 Auto 固定回答，逐阶段统计发送的消息、工具定义和输出格式的 UTF-8 字节数。无需 API Key 或 Docker。该测量仅衡量输入体积，真实 Token、缓存命中和费用以实测为准。

离线对照中，给两版相同的编辑计划，计入目标源码预读。12 道题各回放一轮，每版 50 次模拟请求。总输入从 0.2.2 的 409,405 字节降至 0.2.3 的 285,187 字节，减少 30.3%。回放直接使用参考补丁，不能推断首次修改成功率或真实费用。

<details>
<summary>在 Linux 上复现离线输入对照</summary>

在项目根目录使用已安装开发依赖的 Python。以下命令导出旧版到临时目录，为旧回放计划补上同样的读写工具声明，不修改旧版 Agent。两版都使用当前的测量脚本。临时路径长度等环境差异可能影响结果。

```bash
base=$(mktemp -d)
git archive v0.2.2 | tar -x -C "$base"
cp benchmarks/context_size.py "$base/benchmarks/"
sed -i '/"description": name,$/a\                    "tools_needed": ["read_file", "edit_file"],' "$base/benchmarks/compare.py"
(cd "$base" && python -m benchmarks.context_size)
python -m benchmarks.context_size
```

</details>

## 付费对照记录

[0.2.3 复核改进后的付费验收](../benchmarks/RESULTS-0.2.3-review.md)覆盖 DAG 和 Retry 两道题。主对照 4 次、Auto DAG 补测 2 次，均首轮交付且通过独立复评。与[改进前的同组试验](../benchmarks/RESULTS-0.2.3-acceptance.md)相比，完整交付从 5/6 增至 6/6，估算费用从 ¥0.16276 降至 ¥0.12956。最后一次补测需要更正一次验收格式。真实调用未触发重复补做，提前停止仅在离线回放中验证。

[0.2.2 小规模付费验收](../benchmarks/RESULTS-0.2.2-acceptance.md)覆盖 DAG 和 Retry 两道题。复测中 Auto 完整交付 2/2，固定 Flash 交付 1/2，四次试验共计约 ¥0.1489，未出现误报完成。可用 `deep-coder stats --report benchmarks/results/0.2.2-p0.json` 复算。

## 运行评测

### 选择评测方式

评测需要 Git。默认离线回放固定答案，用于验证流程。加 `--live` 会使用配置文件或环境变量中的 DeepSeek 官方 API Key 并产生费用。只检查任务数量、Docker 镜像与预算时，同时加 `--dry-run`，不会请求模型或创建批次。

`--variants` 可选 `auto` 自适应、`flash` 全 Flash、`pro` 全 Pro、`mixed` 混合单 Worker、`parallel` 混合并行（最多五个 Worker）。混合策略使用 Pro 规划与复核、Flash 执行。固定对照组关闭本地快速计划、自动升级和无进展提前停止。省略时运行全部五组。

默认 `smoke` 组每轮包含单文件修复、跨文件重命名、独立多文件修改。使用临时目录与文件工具，检查预期文件集合和 Python 语法树，不执行生成的代码。输出错误数、通过率、已通过但未报告完成次数、误报完成次数、P50/P95 和包含失败费用的每成功任务成本。`passed` 表示文件集合和语法树正确，`reported` 表示 Agent 报告完成，`completed` 同时满足两项。`cny_per_completed` 将该策略所有试验的总费用除以 `completed`，分母为零时返回 `null`。每次试验的 `route` 记录各阶段的模型。默认回放只验证软件流程。三个受控样例不足以推断真实项目的成功率或成本优势。

### 评测批次、缓存和补丁复评

以下示例使用同一批次 `demo`，新批次请更换 ID。

```bash
# 离线回放，显式读写跨批次结果缓存
python benchmarks/compare.py --suite real --variants auto --cache --run-id demo
python benchmarks/compare.py --suite real --variants auto --cache --dry-run
python benchmarks/compare.py --resume demo

# 使用本地 Docker 隔离复评已保存的补丁，无需密钥
python benchmarks/compare.py --regrade demo

# 小规模付费对照预检，2 道题 × 2 个策略
python benchmarks/compare.py --live --suite real --variants auto flash \
  --cases dag retry --budget 0.08 --total-budget 0.32 --dry-run
```

移除最后一条命令的 `--dry-run` 才会启动付费对照。单题软预算为 ¥0.08，批次总软预算为 ¥0.32。独立检查搜索和文档工具可运行 `python scripts/smoke_deepseek.py --live`，会发送公开查询和脚本生成的单页 PDF，费用另计。

- 默认批次目录为 `~/.deep-coder/benchmarks/runs/<ID>/`，可用 `--runs-dir` 替换根目录。新批次会在标准错误中打印 ID。`state.json` 保存进度和预留，`*.patch` 保存可重放的 Git 补丁，`report.json` 和 `report.md` 汇总判分结果。不要公开包含私有代码的批次目录。
- `--total-budget` 是同一付费批次的累计人民币软预算。父进程先为每个并发任务预留整份单题预算，结束后按用量结算。余额不足一题时保留剩余任务，退出码为 3。中断且缺失用量时保守保留未确认的额度。单题请求基于估算，无法保证实际账单绝对不超额。
- 恢复付费批次需显式运行 `python benchmarks/compare.py --live --resume 批次ID --total-budget 2.00`。这里的 2 元包含之前的费用。已判分的题目会跳过，已保存补丁的题目只补判分。没有生成补丁的中断题从头尝试。续跑需保持题面、代码和评测参数一致，可调整 `--jobs`。
- JSON 策略汇总中的 `first_round_completion_rate` 表示首轮即有净修改、Agent 报告完成且独立判分通过的试验占比。一轮允许多次工具调用。`review_repairs` 统计验收格式纠正次数。缺少记录时指标为 `null`。
- `followup_reasons` 按模型给出的原因统计补做请求，`no_progress_stops` 统计因补做没有新进展而停止的次数。逐题 `followups` 可对照[运行时问题和决策](acceptance.md)。使用 `deep-coder stats --report 路径 --format json` 复算。历史报告若缺少这些记录，对应汇总为 `null`。
- 逐题报告的 `rounds` 记录每轮文件写入尝试次数、未解决的工具错误数、截至该轮的净变更文件数和缺少修改的原因。这些计数不包含文件正文。旧报告可能没有此字段。
- `--cache` 跨批次复用相同代码、提示、题目、模型、预算和判分环境下的结果。`--repeat` 大于 1 时自动跳过缓存。报告中的 `spent_cny` 为批次累计估算，`new_cost_cny` 为本次新增费用，`uncertain_cny` 为保留的未确认额度。策略汇总保留缓存样本的历史成本与用时，便于复算。
- `--regrade` 从初始源码重新应用补丁并独立判分，生成 `regrade.json` 和 `regrade.md`，保留原报告。`real` 复评需要 Docker 和本地 `python:3.11-slim` 镜像，`smoke` 仅比较 AST。0.2.1 的历史结果没有保存补丁，只可重新汇总。`--cases dag retry` 可指定题目。

### 真实代码回归评测

[查看 0.2.1 两轮付费对照与逐题数据](https://github.com/xsank/deep-coder/blob/main/benchmarks/RESULTS-0.2.1.md)。两轮各 36 次试验。Auto 的外部测试通过数均为 9/12，完整交付由 6/12 增至 7/12，每完成一题估算费用由 ¥0.1241 降至 ¥0.0694。本轮全 Flash 和混合并行均完成 6/12。每种策略每轮仅跑一次，结果受模型输出和缓存影响。

`--suite real` 包含 12 项基于[本项目 0.1.0 源码](https://github.com/xsank/deep-coder/tree/125f17acbe1fcb345e435d00c28166c1dac22182)的修复与功能任务，涉及依赖图、重试、模型别名、记忆解析、分步撤销、换行符、目录遍历和跨模块修改。每题都会先确认初始代码失败、参考修复通过。模型仅能看到题目和初始模块，使用读取、编辑和写入工具。验收在 Agent 之外执行行为断言，允许不同实现。

```bash
# 使用已有 python:3.11-slim 镜像核验容器环境，不调用模型
python benchmarks/compare.py --suite real --docker --variants auto > real-docker.json

# 付费对照，36 次试验，每次软预算 0.08 元
python benchmarks/compare.py --suite real --live --variants auto flash parallel --jobs 6 \
  --budget 0.08 --total-budget 2.88 > real-live.json
```

实测需本机 Docker 和预先准备好的 `python:3.11-slim` 镜像。评测不会拉取镜像。每次在禁网、非特权、只读根文件系统、限制内存与进程数的临时容器中执行，不挂载宿主目录。无容器时不会在宿主机执行模型生成的代码。`--jobs` 控制同时运行的独立试验数，默认为 1，与单次试验内 Worker 并发独立。并发、缓存命中和计费时段均可能影响数据。

对比 `pass_rate`（行为测试通过率）、`completion_rate`（通过且报告完成的比例）、`false_complete` 和 `cny_per_completed`。离线回放固定使用参考答案，费用字段为 `null`。样本来自单一项目，重复试验可用 `--repeat`，不要将一次实测泛化到其他仓库。
