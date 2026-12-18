# treasury-stress

Offline stress test for a crypto treasury: concentration, depeg / crash /
freeze scenarios, stablecoin runway, and policy-cap breaches with the exact
dollar amount to move to fix each one. Zero dependencies, no network, no keys —
you feed it a holdings CSV you exported yourself, nothing leaves your machine.

离线加密金库压力测试：集中度、脱锚/崩盘/冻结情景、稳定币 runway、政策上限
违规及修复所需金额。零依赖、不联网、不要私钥——喂它一份你自己导出的持仓
CSV，数据不出本机。

## Why / 为什么做

DAO/small-team treasury tooling consolidated hard: Coinshift sunset its
treasury product in March 2026, Utopia Labs and Parcel also exited; the
remaining hosted option, Request Finance, is $50–600/mo with KYB, and Safe is
custody infrastructure, not risk analysis. Small treasuries that will not hand
their balances to a SaaS (or do KYB for one) have no offline way to answer
"what if our biggest stablecoin issuer freezes us / depegs, and how many
months can we still pay people?" This tool answers that from a CSV.

DAO/小团队金库工具已大幅出清：Coinshift 2026 年 3 月关停金库产品，Utopia
Labs、Parcel 亦退出；剩下的托管方案 Request Finance 为 $50–600/月且需 KYB，
Safe 是托管基础设施而非风险分析。不愿把余额交给 SaaS（或为此做 KYB）的小
金库，没有离线办法回答"最大稳定币发行方冻结/脱锚时还能发几个月工资"。本
工具用一份 CSV 回答这个问题。

## Usage / 用法

```sh
python3 treasury_stress.py examples/holdings.csv --policy examples/policy.json
python3 treasury_stress.py holdings.csv --burn 50000 --json
python3 -m unittest discover -s tests   # 42 tests
```

Exit codes: `0` no finding at/above `--fail-on` (default `high`), `3` findings,
`2` bad input. Suitable for cron/CI: fail the job when the treasury drifts
outside policy.

退出码：`0` 无达到 `--fail-on`（默认 high）的发现，`3` 有发现，`2` 输入错误。
适合 cron/CI：金库漂出政策时让任务失败。

### Holdings CSV

Required columns: `asset, chain, custody, amount_usd`.
Optional: `label, issuer, custody_type` (`self`|`custodial`; inferred from the
venue name when omitted). `issuer` is inferred for known stablecoins
(USDC/EURC→Circle, USDT→Tether, DAI/USDS→Sky, PYUSD→Paxos, FDUSD→First
Digital, USDe→Ethena) when blank. Amounts are USD values you supply — the tool
never fetches prices.

必填列：`asset, chain, custody, amount_usd`。可选：`label, issuer,
custody_type`（`self`|`custodial`，省略时按场所名推断）。`issuer` 为空时对
已知稳定币自动推断。金额是你提供的美元价值——工具从不抓价格。

### Policy JSON (defaults)

```json
{"max_issuer_pct": 40, "max_chain_pct": 60, "max_custody_pct": 50,
 "max_custodial_pct": 30, "min_stable_pct": 50, "min_runway_months": 12,
 "monthly_burn_usd": null,
 "stable_assets": ["USDC","USDT","DAI","USDS","PYUSD","FDUSD","EURC","USDe"],
 "scenarios": [{"name": "my_case", "stable_haircut_pct": 10,
                "volatile_haircut_pct": 50, "freeze_issuer": "Circle"}]}
```

Issuer/chain/custody grouping is case- and whitespace-insensitive
(`circle`/`Circle`, `ops  multisig`/`ops multisig` are one exposure, first
spelling wins), so merging exports cannot split a position and hide a cap
breach. Policy input is strictly validated: wrong types (e.g.
`"stable_assets": "USDC"` instead of a list), booleans, NaN, out-of-range
caps/haircuts and unknown scenario keys are exit-2 errors, never silent
misreads or tracebacks.

发行方/链/托管分组大小写与空白不敏感（`circle`/`Circle` 为同一敞口，取首次
拼写），合并多份导出不会把仓位拆开藏掉超限。政策输入严格校验：类型错误
（如 `stable_assets` 写成字符串而非列表）、布尔、NaN、越界上限/折损、未知
情景键一律退出码 2，绝不静默误读或抛 traceback。

Caps are % of **total** treasury. Issuer exposures/HHI in the report are over
the stablecoin subset (that is the concentration that matters for a freeze);
the cap check itself uses % of total, and the finding says so.

上限为占**总金库**百分比。报告中 issuer 敞口/HHI 以稳定币子集为分母（冻结
风险看这个集中度）；上限检查本身用占总金库百分比，发现条目里会写明。

### Built-in scenarios / 内置情景

`stable_depeg_5`, `stable_depeg_20`, `volatile_crash_50`, `combined_crash`
(stable −10% + volatile −50%), `issuer_freeze:<largest issuer>`,
`custody_freeze:<largest venue>`, plus your custom ones. A *freeze* does not
destroy value — it makes it illiquid, so it drops out of liquid stablecoins
and runway. Runway is always liquid stablecoins ÷ monthly burn (volatile
assets are not counted as payroll money).

冻结不销毁价值——使其不可流动，从流动稳定币与 runway 中扣除。Runway 恒为
流动稳定币 ÷ 月支出（波动资产不算工资钱）。

When a burn is set, a `STRESS_RUNWAY` finding (medium) fires if any scenario
drops runway below `min_runway_months`, naming the worst scenario and the
dollars of extra liquid stablecoins that would clear it. A custom freeze
target that matches no holding (typo, or the position was sold) raises
`SCENARIO_FREEZE_NO_MATCH` instead of silently modelling nothing; freeze
matching is case-insensitive.

设了月支出时，任一情景把 runway 打到 `min_runway_months` 以下会报
`STRESS_RUNWAY`（medium），指出最差情景与补足所需流动稳定币金额。自定义
冻结目标匹配不到任何持仓（拼写错误或已卖出）会报
`SCENARIO_FREEZE_NO_MATCH`，不会静默当作无事发生；冻结匹配大小写不敏感。

## Monetization path / 变现路径

1. **Open source + crypto donations** (this repo, MIT). Donation address:
   `<DONATION_ADDRESS_PLACEHOLDER — owner to fill in at publish time>`.
   开源 + 加密捐赠（MIT）。捐赠地址：`<占位符，发布时由所有者填入>`。
2. **Paid USDC reports/API**: a hosted endpoint that takes the same CSV and
   returns a signed, dated PDF/JSON stress report for board/DAO governance
   votes, priced per report in USDC (comparable hosted treasury tooling is
   $50–600/mo; a per-report price undercuts it for quarterly checks), plus a
   scheduled-monitoring tier that re-runs the check and alerts on drift.
   USDC 付费报告/API：托管端点接收同一份 CSV，返回带签名日期的 PDF/JSON
   压力报告供董事会/DAO 治理投票，按份以 USDC 计价（同类托管金库工具
   $50–600/月，按份计价在季度检查场景更便宜），另有定时监控档位在漂移时告警。

Nothing here is published or sold yet; publishing and any donation/payment
address require the owner's explicit approval first.

目前尚未发布或出售任何东西；发布与任何捐赠/收款地址都需所有者先明确批准。

## Limitations / 局限（如实）

- Garbage in, garbage out: it trusts your CSV amounts, issuer and custody
  labels. It does not verify balances on-chain or fetch prices.
  输入即真理：信任你的 CSV 金额、发行方与托管标签；不链上核余额、不抓价。
- Scenarios are deterministic haircuts/freezes you choose, not probabilities
  or predictions. Correlations (a depeg causing a crash) only exist if you
  model them in a custom/combined scenario.
  情景是你选的确定性折损/冻结，不是概率或预测。相关性（脱锚引发崩盘）只有
  你在自定义/组合情景里建模才存在。
- "Stable" is a policy list, not a safety judgement: USDe and DAI carry
  different risks than USDC, and the default list lumps them together.
  Adjust `stable_assets` and issuer caps to your own risk view.
  "稳定"是政策名单而非安全判断：USDe、DAI 与 USDC 风险不同，默认名单混在
  一起。按自己的风险观调整 `stable_assets` 与发行方上限。
- Custodial inference from venue names is a keyword heuristic; set
  `custody_type` explicitly for anything ambiguous.
  按场所名推断托管是关键词启发式；含糊的请显式填 `custody_type`。
- Not financial advice. It measures exposure; decisions stay yours.
  非投资建议。它只测敞口，决策在你。

## AI disclosure / AI 披露

This tool was written with AI assistance (code, tests and docs), then verified
by running its test suite and the bundled example. Review before trusting it
with real treasury decisions.

本工具由 AI 辅助编写（代码、测试与文档），并已通过运行其测试套件与自带示例
验证。用于真实金库决策前请先审阅。

## License

MIT. See [LICENSE](LICENSE).
