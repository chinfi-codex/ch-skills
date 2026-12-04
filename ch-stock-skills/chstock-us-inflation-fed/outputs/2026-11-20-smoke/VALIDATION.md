# 独立 skill 验证记录

日期：2026-11-20

## 离线

- `python3 -m unittest discover -s tests -v`：14 项通过。
- 覆盖动态年份/无 `coed` 截止、BLS M11 新于 FRED M10、完整/部分发布、缺失不前填、缓存显式降级、实绩覆盖 Nowcast、PCE 情景指数推算、旧 analysis 拒绝、Polymarket 兄弟市场归一化、Kalshi 空报价、地区演讲链接发现、讲话正文关键词提取。

## 联机

- BLS：成功，完整官方月 2026-10。
- Cleveland Nowcast：成功，2026-10/11；PCE 与 CPI 分别处理实绩覆盖。
- Fed 文本：21 项成功，含 Board 讲话、FOMC 声明/纪要和地区联储演讲；St Louis 索引传输失败并保留错误。
- Polymarket：成功，按 5 个兄弟市场归一化；12 月、1 月、3 月和 4 月会议。
- FRED：主机级超时/HTTP2 错误，未伪装成功。使用显式 `--previous` 缓存 PCE 至 2026-09，evidence 和 HTML 首屏均标记 `degraded=true`、FRED `ERROR`。

## 端到端

- evidence：12 个月 CPI、11 个月 PCE 实绩、6 位官员原文匹配、8 个 PCE 预测区间点。
- HTML：18 个组件，`--strict` 文本保全通过，浏览器 local gate 通过。
- 桌面和 390px 移动端视觉检查通过；来源失败与缓存状态在首屏可见。
- 旧 evidence 硬门禁：模拟 fresh collector=2026-11、report=2026-10，渲染以 `stale evidence` 失败，未发布 HTML。

## 三个测试提示

1. 12+3 个月、2% PCE、官员意图和 HTML：端到端通过。
2. “11 月 CPI 已出为何没抓到”：采集器报告官方最新月与镜像状态；fixture 验证 BLS M11 优先，Nowcast 不覆盖实绩。
3. 结合 Waller/Jefferson 最新讲话：原文成功采集；analysis 将事实、推导、置信度分列，6 个来源 URL 全部匹配。
