# Deep Coder 0.2.4 开发版小规模付费验收

2026-12-27 17:56:55 至 17:58:20（北京时间） · [Python 回归逐题记录](results/0.2.4-acceptance-real.json) · [多语言定位逐题记录](results/0.2.4-acceptance-locate.json)

**补丁判分和独立复评均为 5/5，首轮完整交付 4/5，误报完成 0 次。** TypeScript 改名题的两个文件均正确更新，但 Agent 状态为 `unverified`。建议在发布前排查这次漏报。实测只使用 Auto，每题一次，不能据此判断长期成功率或成本趋势。

## 逐题结果

| 任务 | 修改文件数 | 判分 / 复评 | Agent 报告完成 | 输入 / 输出 Token | Agent 用时 | 估算费用 |
|---|---:|---|---|---:|---:|---:|
| Python DAG | 1 | 通过 / 通过 | 是 | 14,460 / 3,864 | 16.25 秒 | ¥0.021261 |
| Python Retry | 1 | 通过 / 通过 | 是 | 10,924 / 2,259 | 10.96 秒 | ¥0.013312 |
| Go 分页 | 1 | 通过 / 通过 | 是 | 7,682 / 1,564 | 8.45 秒 | ¥0.009422 |
| Java 额度 | 1 | 通过 / 通过 | 是 | 7,176 / 1,173 | 7.01 秒 | ¥0.007728 |
| TypeScript 跨文件改名 | 2 | 通过 / 通过 | 否 | 7,490 / 1,961 | 9.77 秒 | ¥0.010944 |

完整交付要求 Agent 报告完成且独立判分通过。五题各运行一轮，每题 6 次 DeepSeek 请求。全部 30 次均使用 `deepseek-flash`，没有 Pro 升级、补做、验收格式更正、超时或预算暂停。平均 Agent 用时 10.49 秒，P50 为 9.77 秒，P95 为 16.25 秒，不含容器判分。

三道[多语言受控题](locate.py)均不提供目标文件名。独立测量的本地符号定位命中 3/3，实测净修改文件集合与预期一致 3/3，完整交付 2/3。定位指标单独计算，不能据此判断模型具体采用了哪条线索。这些小题不代表大型仓库。

## TypeScript 漏报

- 实测有 2 次写入，净修改 `keys.ts` 与 `route.ts`，保留 `display.ts`。旧导出已移除，新导出 `normalizeKey` 和调用方通过测试。没有未解决的工具错误，`edit_gap` 为空，没有补做。独立测试只在 Agent 返回后执行，结果不会回填其状态。
- 使用同一份实测补丁做了三次离线回放，固定复核答复为完成。单任务修改两个文件、两个任务分别修改各自文件时均通过。第一个任务完成两处修改、后续编辑任务无须再次写入时，[Worker](../deep_coder/agent/worker.py) 将第二个任务标为失败，最终得到 `unverified`，与实测的公开轮次计数一致。
- 原批次只保存补丁、计量与轮次摘要，未保留当时的子任务描述和终止原因。上述回放证明存在一种能触发相同现象的路径，无法确定本轮就是该原因。建议先增加不含代码正文的失败分类，再验证前序修改能否覆盖后续目标，保留对未写入和写错目标的拦截。

## 费用与历史对照

单题软预算 ¥0.08，Python 和多语言两批上限分别为 ¥0.16 和 ¥0.24。两批合计估算 **¥0.06266656**，占总软预算 ¥0.40 的 15.67%。平均每题 ¥0.01253，计入漏报后每次完整交付 ¥0.01567。所有请求均有 API 用量记录，未复用跨批次结果缓存，无未定价或待确认费用。按[本次运行的本地计价逻辑](../deep_coder/client.py)复算如下，实际扣款以平台账单为准。

```text
输入 47,732，缓存命中 28,928，未命中 18,804，输出 10,821
(18,804 × 1 + 28,928 × 0.02 + 10,821 × 4) / 1,000,000 = ¥0.06266656
```

只比较[0.2.3 主批次](results/0.2.3-review.json)和本次相同的两道 Python Auto 题，排除固定 Flash、额外 DAG 补测和新增多语言题。两轮的题面、初始代码、镜像、模型参数、单题预算和超时一致。0.2.3 同批还运行了固定 Flash，调用顺序、服务端缓存与生成内容可能影响结果。

| 两道 Python Auto 题 | 0.2.3 | 0.2.4 开发版 |
|---|---:|---:|
| 完整交付 | 2/2 | 2/2 |
| 请求次数 | 12 | 12 |
| 输入 Token | 23,849 | 25,384 |
| 输出 Token | 5,659 | 6,123 |
| 平均 Agent 用时 | 12.89 秒 | 13.61 秒 |
| 估算合计 | ¥0.03193396 | ¥0.03457232 |

两题费用增加 8.3%，本轮未观察到节省。仅两题各一次，无法归因于版本改动。

## 判分与复现

两批均先验证初始代码失败、参考实现通过。判分在禁网容器内执行。复评核对补丁摘要，在原始代码上重新应用并使用新容器，5 份结果一致，未再次调用模型。TypeScript 使用 Node 去除类型标注后进行行为检查，未运行完整类型检查。

另用相同隔离方式补充验证，参考实现和实测补丁全部通过。覆盖 64 和 1,500 节点的依赖链与环、重试状态的 243 种五步序列、Go 整数上下界、Java 65,536 组额度组合，以及 TypeScript 的 Unicode 空白、大小写和长字符串。补充测试不重复计入试验次数。

以下统计只读取仓库中的 JSON。补丁复评需要原机批次目录和本地镜像。两批使用单进程，单题超时 240 秒。

```bash
deep-coder stats --report benchmarks/results/0.2.4-acceptance-real.json --format json
deep-coder stats --report benchmarks/results/0.2.4-acceptance-locate.json --format json
python benchmarks/compare.py --regrade v024-3v6cwtik-real
python benchmarks/compare.py --regrade v024-3v6cwtik-locate
```

以下仅预检。移除 `--dry-run` 会重新调用 DeepSeek 并产生费用。

```bash
python benchmarks/compare.py --live --suite real --variants auto --cases dag retry \
  --jobs 1 --timeout 240 --budget 0.08 --total-budget 0.16 --dry-run
python benchmarks/compare.py --live --suite locate --variants auto --cases go java typescript \
  --jobs 1 --timeout 240 --budget 0.08 --total-budget 0.24 --dry-run
```
