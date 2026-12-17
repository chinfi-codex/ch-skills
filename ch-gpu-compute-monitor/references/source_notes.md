# 数据源实测契约与陷阱

各节标明直连实测日期，不把历史实测当成今天仍然成立的事实。文档会过时，
所以每条都写明"实测到的样子"和"结构变了会怎样表现"。

## 2026-12-17 从 Ornn 切换至 Silicon Data

- **本地停用 Ornn 在线采集**。日采、默认回填、健康度和评分已移除这一来源。
  旧 `transaction_index` 留在库内，`transaction_live` 不进日线。离线导入只认原始 OCPI 日结存档和既有型号映射。
- **存档验收**。2026-09-18 至 2026-12-16 共 7 × 90 个观测。456 条与旧库一致，
  插入 B300 的 90 条和其余六个型号各 14 条。快照位于主仓 `raw/archive/ornn/`，采集日志保留绝对路径。
- **现行指数源**。使用 [Silicon Data 官方 MCP](https://docs.silicondata.com/products/mcp)
  的 `get_gpu_index`，服务端公开授权范围为 `gpu_index:read`。匿名实测 HTTP 401。
  [Basic 门户](https://www.silicondata.com/pricing) 显示 30 天历史，付费计划提供 REST API。
  尚未验证 Basic 登录后的工具、市场或具体返回格式。按实际订阅和[授权条款](https://www.silicondata.com/terms-of-use)使用，禁止把网页内容抓取入库。
- **申请范围**。NeoCloud 试取 H100、H200、A100、B200、B300、MI300X，HyperScaler 试取 H100、A100。
  这 8 组只表示配置。先检查工具参数和可用型号，再核验响应中的家族、市场、日期和价格。
  按 `source=silicondata`、`price_type=rental_index`、市场、家族分别存放，负值和空值视作未发布，绝不插值。
  缺少型号或市场回显则跳过该组。无授权时不回退到 Ornn 或网页。
- **授权**。经用户允许后，`backfill.py --source silicondata --login --dry-run` 会在官方服务注册
  本次 OAuth 客户端，使用 localhost 回调及 PKCE，只取 GPU 只读权限。交互模式不缓存令牌。
  正式写入前须确认有保存权，自动任务从运行环境取得有效令牌，不从浏览器提取凭证。
- **图表**。Silicon Data 家族基准分市场展示，DataCrunch 单卡按需价单列，OCPI 在历史折叠区。
  当前跨平台中位数和评分仅使用已启用的可比报价。新源未验证时显示授权或首采待验证。

## 2026-10-29 增量核对：B300、更多 SKU 与样本扩容

- **Ornn 免费名单已从 5 个增至 6 个**，新增 `RTX PRO 6000 WS`；匿名
  `/api/gpu-types` 与 `/api/daily-index/all` 也返回同一套 6 个 SKU。B300 仍不在
  Ornn 名单里，所以没有给它登记 Ornn 别名，更不能拿其他源的 B300 价补成 OCPI。
- **Runpod 已有 B300 真实报价**：`NVIDIA B300 SXM6 AC`，288GB，本次返回
  community 6.94、secure 8.99 USD/GPU·hour，库存 Low。还核实了 MI300X OAM、
  RTX 4090、RTX PRO 6000 Server/Workstation、L40S、L40、L4、A40、A100 PCIe、
  A100 SXM4 40GB、RTX A6000 与 RTX 6000 Ada。平台用 `securePrice=0` 表示部分
  SKU 不在 secure 市场提供，采集器现在跳过所有非正数价格，避免误记成免费。
- **Vast 的 64 条返回上限会截断多 SKU 混合查询。** 改成逐 SKU 查询后，同一轮
  实测的合格样本变化如下；这些数字只证明查询扩容有效，不是固定库存：

  | SKU | 混合查询合格 offer | 逐 SKU 查询合格 offer |
  |---|---:|---:|
  | B200 | 3 | 15 |
  | B300 | 2 | 6 |
  | H100 SXM | 7 | 19 |
  | H200 SXM | 4 | 10 |
  | A100 SXM4 | 4 | 21 |
  | RTX 5090 | 10 | 40 |

  B300 仍未达到 8 条分位数门槛，所以只出 `offer_min`，不为了"看起来完整"降低门槛。
  表中 A100 是原始名称的合计；入库时还会按 `gpu_ram` 拆成 40GB 与 80GB，
  39936MiB 这类 39GB 显示值归入 40GB，匹配不到显存档位则记 unmapped，不再同名混样。
  RTX 4090、RTX 5090 等热门 SKU 单查也触及 64 条，返回数仍只是下界；`offset` 直接
  传整数会被接口以 400 拒绝，当前没有已实现的分页假设。
- **DataCrunch 新接为标准云报价源**：`GET https://api.datacrunch.io/v1/instance-types`
  匿名可用，本次返回 84 个实例类型，覆盖 B300、GB300、B200、H100/H200、A100、
  L40S、RTX A6000、RTX 6000 Ada、RTX PRO 6000 等。`price_per_hour` / `spot_price`
  是整机实例美元小时价，必须除以 `gpu.number_of_gpus`；1/2/4/8 卡分 segment。
  `B200 CC` / `B300 CC` / `RTX PRO 6000 CC` 是 Confidential Computing 服务档，
  再单独放进 `confidential_*` segment。部分实例 spot 与按需相同，两个公开字段都照录，
  不等同于 Runpod 那种 minimumBid 与按需重复的情况。相同 GPU/卡数/服务档的重复实例
  只有价格完全一致才去重；若同 segment 出现不同价，采集显式失败，不允许主键随机覆盖。
- **DataCrunch 历史只能走公开存档。** 2026-10-29 实测官方 OpenAPI 仍列出
  `/v1/instance-types/price-history`，但已标 deprecated，实际请求返回 HTTP 410：
  动态定价与历史接口均已移除，API key 也无法恢复。Wayback 保存了同一
  `/v1/instance-types` 的历史原始 JSON；最近 92 天（2026-07-29…10-29）CDX 共有
  10 份快照、9 个日期，覆盖 2026-08-31…10-15。B300 单卡按需/spot 实测：
  08-31 7.500/3.750、09-26 8.285/4.143、10-15 9.812/4.906；GB300 同期为
  8.620/4.310、9.528/4.764、11.280/5.642。用 `backfill_datacrunch_archive.py`
  回填，存档点 `quality_flag=archived`，不插值、不前值填充、不覆盖实时观测。
- **DataCrunch 不是供给源**：instance type 是商品目录，不代表当前有货，也不提供
  历史价格；只写价格表，不写供给表。源目录把 B300 写成 268GB，而 Runpod 与硬件规格
  是 288GB，本 skill 不擅自改源数据，canonical 映射依据 `model=B300` 与 SXM6 形态，
  核对时需要知道这个源侧差异。DataCrunch 的 Tesla V100 未标 PCIe/SXM，暂不映射。
- **本次 Vast query fingerprint 有意断开。** 2026-10-29 之前的混合查询与之后的逐
  SKU 查询不能直接算 offer 份额、供给数或分位数变化；指标层通过 fingerprint 拒绝
  这种伪变化，不从新口径反写旧历史。

## Vast.ai（P0，现货深度）

- **没有历史接口。** `bundles` 只回"此刻"的挂牌快照，翻不出昨天。所以 Vast 的所有序列都从首次采集当天开始，补不回去——这不是实现偷懒，是接口不存在（`/bundles/history` 之类的路径实测都是 404 或要登录）。
- **匿名可用**：`GET https://console.vast.ai/api/v0/bundles/?q=<json>`。PRD 说需要账号/API Key，实测查询类接口不需要。
- `dph_total` 是**整条 offer** 的小时价，不是单卡价。必须除以 `num_gpus`。
- `dph_total` 含磁盘费与 SLA 溢价；`search.gpuCostPerHour` 才是纯 GPU 费。默认取后者。
- `is_bid=true` 是可抢占档，和按需档分成两个 `market_segment`。
- **offer 数是查询口径的函数，不是市场普查**：不带 `gpu_name` 过滤实测只回 64 条，带过滤回 47 条（仅三个 SKU）。所以绝对值没有跨口径意义，只有同 `query_fingerprint` 下的时间序列可比。
- C2C 市场，供给质量参差。`reliability2 < 0.90` 与 `verification == "deverified"` 的机器会被过滤掉——垃圾供给涌入会压低 P25，读起来像降价。
- **样本很薄**：实测三个目标 SKU 各 10–20 条 offer。样本不足 `min_sample_for_quantiles`（默认 8）时只出 `offer_min`，不出分位数——15 条样本上的 P75 不是市场中枢，是噪音。
- 结构变了会怎样：返回里没有 `offers` 数组即抛错。

## Runpod（P0，库存分级）

- **同样没有历史接口**，而且 GraphQL 关掉了 introspection（实测报 `INTROSPECTION_DISABLED`），没法靠自省找出别的时序入口。序列同样只能从首次采集当天开始。
- **匿名可用**：`POST https://api.runpod.io/graphql`，不带 key 也能查 `gpuTypes`。PRD 说需要 API Key，实测不需要（设了 `RUNPOD_API_KEY` 会带上）。
- 实测同日：B200 5.98（Low）、B300 6.94（Low）、H100 SXM 2.69（High）、H100 NVL 2.59（Low）、H100 PCIe 1.99（Low）、H200 SXM 3.59（High）、H200 NVL 全 null。
- **`securePrice` vs `communityPrice` 是两个市场**（H100 SXM 实测 3.29 vs 2.69），分开存。`threeMonthPrice` 是承诺期价，另存 `committed_3m`。
- **`minimumBidPrice` 常常等于 `uninterruptablePrice`**（实测五个目标 SKU 全部相等）。相等时不记为 spot。
- **`lowestPrice` 全 null ≠ 接口坏了**，是该 gpuCount 下当前无货（实测 MI300X、A100 PCIe、H200 NVL 就是全 null）。这种情况 `quality_flag=no_stock`，与采集失败区分开。
- PRD 点名的 `availableGpuCounts` 字段在当前 schema 里没查到；供给侧目前靠 `stockStatus` + `maxGpuCount`。要用它得先确认字段名还在不在。
- 结构变了会怎样：`gpuTypes` 为空、或一个目标 SKU 都没匹配上，都直接抛错并提示去核对 `config/gpu_catalog.yaml` 的别名——**因为"匹配不上"和"市场上没有"看起来一模一样，必须靠报错区分。**

## OpenRouter（P0，需求端量价）

两个接口一起用，缺一路就出不了 spend：

| 用途 | 端点 | 认证 | 实测（2026-08-25） |
|---|---|---|---|
| 量 | `/api/frontend/v1/rankings/models?view=day` | 匿名 | 530 行，模型 × 变体级 prompt/completion token 与请求数 |
| 价 | `/api/v1/models` | 匿名 | 419 条，`pricing.{prompt,completion,input_cache_read}`，USD/token |
| 价差带 | `/api/v1/models/{id}/endpoints` | 匿名 | 单模型最多 36 个 provider 报价 |
| 调用方 | `/api/frontend/v1/rankings/apps?view=day` | 匿名 | 20 行，app_id + token + 请求数 + 应用元信息 |

**字段陷阱（踩过的，按严重程度排）：**

1. **`:batch` / `:free` 变体与标准条目共用同一个 `canonical_slug`**，实测 69 处碰撞。
   按 canonical_slug 建索引会让变体覆盖标准条目，标准流量被按半价甚至零价计——
   整站 spend 从 $8.69M/日 掉到 $5.33M/日（差 63%），混合价从 $0.797 掉到 $0.529/Mtok。
   **join 键必须是「剥掉 `-20YYMMDD` 的 base + variant」**，`variant_permaslug` 就是
   `model_permaslug:variant`。
2. **`total_native_tokens_reasoning` / `total_native_tokens_cached` / `total_tool_calls`
   全部为 0**。字段在、值不给，别以为能拿它们拆 reasoning 通胀或缓存命中率。
3. **零价的主体不是免费档**。`free` 变体只占当日 token 7.8%，而零价合计 40.1%——
   差额几乎全来自榜首那个匿名 stealth 模型（`standard` 变体、pricing 明写 `"0"`、
   一家 32.3%）。它进出榜单会让总量序列直接跳一大截。
4. **日期范围参数全部被忽略**。`start_date` / `days` / `period` 传了不报错也不生效，
   只有 `view=day|week|month` 有用。别以为能靠参数回填历史。
5. **`view=day` 给的是已结算的 T-1**。相隔 20 分钟的两次快照逐行完全一致
   （总量都是 18,352,911,061,978），说明那一天是冻结的、不是滚动 24 小时累加。
   与其他价格序列比较时按日对齐。**日切是否严格卡在 UTC 午夜尚未验证**，
   要跨日采集后回看，所以证据包里照样报 `alignment_lag_days`。
6. **未匹配的 0.43% 主要是 embedding / rerank / STT / 图像视频模型**，
   它们本来就不按 token 对价。记进 `unmapped` 供审计，不静默丢。

**调用方那一路（`rankings/apps`）自己的四个坑：**

1. **响应形状是 `data.{day,week,month}` 三个桶，不是像模型榜那样 `data` 直接是数组。**
   取错桶就会把滚动 7 天的量当成单日量。
2. **`total_tokens` 是字符串**（bigint 序列化成 str），当整数直接相加会拼成字符串。
   `total_requests` 倒是整数——同一行里两种类型，很容易只 cast 一个。
3. **返回的 20 行不是「前 20 名」。** 实测 rank 是 `1,5,6,7,8,9,10,11,12,13,14,17,19,
   20,21,22,23,24,25,26`——跳过了 2/3/4/15/16/18，说明有名次不公开露出。所以合计
   只是应用侧总量的**下界**，「其他」也不能读成「未上榜的应用」。
4. **响应里没有 date 字段。** 观测日只能沿用同一次取数里模型榜的结算日（同站同 `view`，
   同一个 T-1）。这是个假设不是事实，跨日采集后要回看验证。

还有一条不是坑但决定了它能干什么：**这一路只给 token 与请求数，不拆模型，也没有价**，
所以它和 `token_model_observations` 没有任何可 join 的键，spend 无从归属。落进
`token_app_observations` 另一张表。实测 2026-08-25 榜上 20 个应用合计 7.13T token，
占当日全站 18.78T 的 38.0%；但请求数只占 9%——agentic 应用单次调用的 token 量比
长尾对话高一到两个数量级，这个错位本身就是信息。

**降级策略**：这是未文档化的前端接口，随时可能改版或封禁。解析不出预期结构一律抛
`CollectorError`，绝不返回 0 或沿用前值。逐 provider 价差带与应用榜都是补强不是核心，
取不到时降级成一条 note，不拖垮整次采集。**降级的边界要划在整段外面**：应用榜的解析
与逐行构造必须被同一个 try 包住，逐行校验散在 try 外面的话，任一应用缺
`total_requests` 就会把整个源判失败，连带 500 多行核心模型观测一起不落库。
另外只有全部行构造成功才写进结果——半截行落库会在库里留下一份残缺的当日榜单，
比没有更难发现。

**历史只有一路，而且是另一个口径**：`/api/frontend/v1/rankings/market-share`
给厂商级周度序列，实测 52 个点回到 2025-09-01（丢掉未结算的最新点后 51 个）。
它与日榜对不上（同日各厂商比值 1.42–1.75，非常数倍），落进 `token_volume_history`
另一张表，只能看份额与增速。**最后一个点是活的**：两次取数间它从 2.78443e13
降到 2.75664e13，会往下走说明是滑动窗口，采集时就丢。厂商级是硬上限——
grouping / by / level / dimension / limit 五个参数试过，都不改变返回的键集合。

**日度序列没有历史接口**：rankings 只回当下，序列从首采日往后长，补不回去。
`view=month` 的滚动总量能给上线首日一个水平锚，但那是一个数不是一条线；
能不能靠每日差分构造 30 日滚动序列，要拿两天以上真实数据验过才敢用。

## CoreWeave / Nebius / Crusoe（P1/P2，人工核对）

只有营销 Pricing 页，没有稳定 API，**不做自动抓取**。理由：这类页面改版频繁，
选择器一失效，解析器最容易做的事就是悄悄返回 0 或空，而空值会被下游读成"降价"——
比没有数据更危险。

改成 attested 模式：人核对后写进 `config/attested_prices.yaml`，每条带 `as_of` 与 `source_url`，
超过 `max_age_days`（默认 30 天）自动降级 `stale`，退出跨平台中位数与评分，
只留在标准报价矩阵里并标出核对日期。

哪天要给它们写爬虫，必须先加**结构指纹校验**：抓取时确认页面上的关键锚点文本还在，
不在就报错，而不是让选择器返回空。

### 2026-08-25 核对到的东西（下次核对前先读这段）

**两家的计价单位不一样，这是抄错概率最高的地方。**

- **CoreWeave 报整机价。** 表格里明写 `GPU Count`，HGX 节点是 8 卡，$49.24/小时是整台 HGX H100 的价，单卡要除以 8。写进 `attested_prices.yaml` 时 `node_gpu_count: 8`。
- **Nebius 报单卡价。** 表头明写 `On-demand, GPU-hour`，旁边的 `16` / `200` 是每卡配的 vCPU 与内存，不是 GPU 数。`node_gpu_count: 1`。把 16 当成 GPU 数再除一遍，价格会缩到十六分之一。
- 两家的价都含配套 vCPU、系统内存、本地 NVMe 与网络，`price_scope` 一律 `bundled`，跟 Vast 的纯 GPU 费不是一个口径。

**当天抄到的数**（单卡口径，USD/GPU·hour）：CoreWeave 北美区 H100 6.16 / H200 6.31 / B200 8.60（spot 2.46 / 2.62 / 4.26）；Nebius H100 3.85 / H200 4.50 / B200 7.15（preemptible 2.15 / 2.45 / 3.95），另有 B300 7.85 / 4.30。

**看到了但没抄的，以及为什么：**

- CoreWeave 的 HGX B300 与 GB200/GB300 NVL72，按需价写的是「Contact sales」，没有公开价可抄。
- CoreWeave 的 `NVIDIA A100`（8 卡 80GB，$21.60/小时）。页面 tech specs 里 A100 有 NVLINK 与 PCIe 两个变体，定价表这一行没写是哪个。按「认不出就不猜」的规矩不抄——猜错一次，A100 这个参照系的整条序列就废了。
- Nebius 的 RTX PRO 6000 与 L40S，不在 SKU 目录里。
- CoreWeave 欧洲区。按需价与北美完全相同，只有 spot 略有差异（H100 $19.51 / H200 $20.64 / B200 $34.87 对北美的 $19.71 / $20.93 / $34.11）。**只录一个地区**，否则同一天同一 price_type 会出现两个地区值——虽然 region 是主键的一部分不会覆盖，但下游按 (type, segment) 取值时哪个胜出是随机的。

**下次核对：2026-09-24 之前。** 超过 `max_age_days`（30 天）这批条目会自动降级 `stale`，退出跨平台中位数与评分，标准报价层重新只剩 Runpod 一路。

## 凭证

| 变量 | 必需性 | 说明 |
|---|---|---|
| `ALPHA_PG_URL` | 必需 | PostgreSQL 连接串，走 `shared/data/db_core.py` 统一契约 |
| `SILICONDATA_MCP_TOKEN` | 指数日采必需 | 带 `gpu_index:read` 的有效 OAuth 令牌 |
| `VAST_API_KEY` | 可选 | 匿名限频更紧，有 key 更稳 |
| `RUNPOD_API_KEY` | 可选 | 同上 |

全部从环境变量读，不写进仓库。
