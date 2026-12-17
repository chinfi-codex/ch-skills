# 四层价格 + 一层供给：口径定义与可比性规则

这份文件回答一件事：**手里这个数到底是什么价，它能跟谁比。**
跨平台比价出错，九成不是因为算错，而是因为把两个不同口径的数放进了同一个减法。

## 一、四层价格

| 层 | price_type | 是什么 | 代表源 | 拿它回答什么 |
|---|---|---|---|---|
| ① 家族租金基准 | `rental_index` | 按家族、市场分组的日度指数 | Silicon Data | 同一市场同一家族的租金方向 |
| 存档 | `transaction_index` | 停采前的日度成交指数 | Ornn OCPI | 只复核历史，不接续新源 |
| ② 即时报价 | `offer_min` | 单条可租实例的挂牌价 | Vast、Runpod | 最低可得价在哪 |
| ③ 市场聚合报价 | `offer_p25/median/p75` | 对大量 offer 求分位数 | Vast | 报价分布整体在不在下移 |
| ④ 标准报价 | `on_demand` / `spot` / `preemptible` / `committed_3m` | 云厂商公开挂牌价 | Runpod、DataCrunch、CoreWeave、Nebius | 运营商自己怎么定价、有没有促销压力 |

**②和③不是两个独立信号，是同一批数据的两个视图。** ③ 是 ② 的聚合。
评分时把两者都算进"价格维度"等于把 Vast 的同一批 offer 数了两遍，
所以 `metrics.py` 的跨平台中枢只吃 `offer_median`，不吃 `offer_min`。

## 二、供给层

供给不是第五种价格，是横向指标，用来回答"价格在动，是需求变了还是供给变了"。

- `offer_count` / `offer_share`：市场上主动找需求的供给量。**用份额，不用绝对数**——平台自身规模变大时所有 SKU 的 offer 数都会涨，那是平台效应。
- `available_gpu_count`：直接可租的 GPU 张数，比 offer 条数更接近真实产能。
- `stock_status`：Runpod 的 None/Low/Medium/High 四档，配 `consecutive_days_at_latest` 看是不是在升档。
- `available_region_count`：当前有货的地理区域数（来自 Vast offer 的 `geolocation`），看的是覆盖广度不是深度。
- `quote_dispersion`（P75−P25）：报价竞争程度。分散度扩大常常先于中枢下移。
- `supply_breadth`：多平台"有货"占比。宽松只有从单平台扩散到全市场才算数。

## 三、可比性规则（违反其中任何一条，减法就没有意义）

1. **同 price_type 才能比。** `committed_3m` 比 `on_demand` 便宜 20% 是合同结构，不是降价。Runpod 实测 H100 SXM：`securePrice` 3.29、`communityPrice` 2.69、`threeMonthPrice` 3.29。
2. **同 market_segment 才能比。** Runpod 的 secure（自营机房）和 community（P2P）是两个市场；Vast 的 `is_bid=true` 是可抢占档。混在一起，分布会凭空多出一条低价尾巴。
3. **同 query_fingerprint 才能比。** offer 数与分位数都是查询口径的函数。Vast 匿名接口单次最多回 64 条，多 SKU 混合查询会互相挤占样本；2026-10-29 起改成逐 SKU 查询，新旧指纹之间不能直接算供给或分位数变化。
4. **同源集合才能比。** 跨平台中位数在源上下线的那天会跳。实测新接入 Runpod+Vast 的当天，H100 跨平台中枢凭空"跌" 25%——那是口径变动。`metrics.py` 用 `basis_match` 拦这个，并把锚点挪到最近 14 天出现最多的那个口径下。
5. **同结算频率才能比。** 按实际发布日期对齐。周末、节假日或尚未公布的指数留空。
6. **单卡口径才能比。** Vast 的 `dph_total` 是整条 offer 的价（`num_gpus` 张卡），人工核对的整机挂牌价同理。都必须除以 GPU 数，并把 `node_gpu_count` 一起存，让换算可审计。
7. **同费用范围才能比。** Vast 的 `dph_total` 裹着磁盘费与 SLA 溢价，`search.gpuCostPerHour` 才是纯 GPU 费。默认取纯 GPU 费（`price_scope=gpu_only`）；Neocloud 的整机挂牌价通常含本地 NVMe 与网络，只能标 `bundled`，与纯 GPU 价对比时要说明这层差异。
8. **同 SKU 才能比。** "H100" 不是一个 SKU。Runpod 实测同日 SXM 2.69 / NVL 2.59 / PCIe 1.99，差 35%。挂牌价的 canonical id 一律到 SKU 粒度。

## 三点五、挂牌价与成交中枢不在同一个价位带

2026-08-25 核对完 CoreWeave 后发现的结构性事实，值得当成常识记住：

CoreWeave 的 H100 按需价是 6.16 USD/GPU·hour，Ornn 的成交指数是 3.00——**企业级挂牌价是实际成交中枢的两倍还多**。但 CoreWeave 同规格的 spot 价 2.46，反而落进了成交中枢与 Runpod 社区云 2.69 的同一区间。

推论：OCPI 那条"实际成交"曲线对应的不是 list price，而更接近可抢占档与议价水平。所以拿④标准报价去解释历史成交价的走势时，别期待两者的绝对值收敛；它们本来就在不同价位带上。能对照的是**方向**和**同源内部的折价**，不是水平。

## 四、折价的分子分母

- `Spot Discount = 1 − Spot ÷ On-demand`，**分子分母必须同源同 segment**。跨平台算折价没有含义：两边的成本结构不一样。
- Runpod 的 `minimumBidPrice` 实测常常等于 `uninterruptablePrice`。相等时不记为 spot，否则会算出一个恒等于 0 的假折价。
- Vast 的可抢占折价用 `interruptible` 段的 `offer_min` 比 `on_demand` 段的 `offer_median`——同平台同一批机器的两种租法。

## 五、各条历史的覆盖范围

- Silicon Data 按 Basic 的 30 天窗口试取，实际以账号权限和已发布点数为准。家族指数保留家族名称，禁止映射到 SXM、PCIe 或 NVL 子型号。
- Ornn 仅保留停采前的日结历史。旧 `transaction_live` 不进日线。新旧指数的价格、涨跌幅和样本数都不能拼接。
- Vast、Runpod、DataCrunch 的连续性取决于实采记录。跨平台中位数仅纳入启用的 `offer_median` 和 `on_demand`，评分不使用两路指数。
- 日期、来源、价格类型、市场、地区和指纹必须可比。基准点缺失时列明可用区间，不填前值。

## 六、代际溢价

`B200/H200`、`H200/H100` 的比值只在两端**同一天**都有跨平台中枢时才算，
`date_aligned=false` 的比值掺了时间错位，不能拿来说"稀缺溢价在收窄"。

溢价收窄有两种完全不同的成因，得靠供给侧分辨：新一代供给放量（B200 offer 份额上升）
是真的稀缺缓解；老一代加速贬值（H100 份额没变但价在跌）是需求迁移。
