# 数据源与失效模式

## BLS / FRED

- BLS API v1 无 key 可用，每批最多 25 个序列；本 skill 分 SA/NSA 两批。
- 不固定 `coed` 或截止月份。根据采集日期动态确定年份，再根据完整官方月滚动窗口。
- FRED 是镜像与 PCE 来源，可能比 BLS 慢。BLS 新于 FRED 时使用 BLS 并标 FRED `STALE`。
- BLS 新闻稿网页可能反爬，但 API 可独立成功；不要用网页失败推断 API 无数据。
- 2025 年 10 月 CPI 未发布，相关环比和同比留空。

## Cleveland Nowcast

正式页面：`https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting`。旧 JSON 端点和旧页面路径可能漂移，优先解析页面表格。Nowcast 只作估计，不能覆盖官方实绩。

## Fed 文本

Board RSS 只覆盖理事会成员；地区联储需官方索引。全文抓取失败时保留错误，不把标题当政策证据。

## Polymarket / Kalshi / CME

- Polymarket 必须合并同一会议全部降息、维持和加息市场，再归一化；单看“不动”会误判。
- Kalshi 公开系列可能返回空 bid/ask，空报价不进入概率计算。
- CME 明确反爬，本 skill 不抓 FedWatch。
