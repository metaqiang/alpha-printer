# 美股五分钟样本的质量检查

**结论为仅供回放和流程测试。** 开盘价几乎总与上一根收盘价相同，无法依此验证跳空、排队或真实成交价。成交量单位也未核实。任何收益率、夏普比率和最大回撤只描述这个样本在指定模拟条件下的结果，不能据此决定实盘资金规模。

## 范围

本页只记录本目录下首次导入的 [GetData](https://github.com/getdata-finance/nvda-5m-ohlcv-stocks-historical-data) 免费评估样本，独立历史面板和后续手动导入的 CSV 不在本次检查范围内。样本使用美东时间 2026 年 3 月 26 日至 9 月 25 日的 5 分钟 K 线。可用数据以科技股为主，无法代表全美股、退市股票或多个市场周期。

| 股票 | 完整日 | K 线 | 首根开盘等于上一保留日收盘 | 非整数成交量的 K 线 |
| --- | ---: | ---: | ---: | ---: |
| AAPL | 127 | 9,906 | 125 / 126 | 48 |
| AMD | 127 | 9,906 | 125 / 126 | 55 |
| AVGO | 127 | 9,906 | 125 / 126 | 53 |
| META | 127 | 9,906 | 125 / 126 | 54 |
| MSFT | 126 | 9,828 | 122 / 125 | 99 |
| NVDA | 127 | 9,906 | 125 / 126 | 52 |
| TSLA | 127 | 9,906 | 124 / 126 | 52 |

总计 69,264 根。七只股票的日期交集为 126 天。MSFT 缺少 2026 年 9 月 21 日 09:30 的首根，已排除该股票当天所有记录。AMZN 和 GOOG 的同源样本含负价格，未纳入面板。MU 未取得对应的可靠样本，不能从其他股票复制走势。

- **成交验证**。日内前后相邻的 68,376 对 K 线中，有 68,321 对的后一个开盘价与前一个收盘价完全相同，占 99.92%。因而次根开盘成交仍可能过于理想，应同时检查额外延迟和更高交易成本下的结果。
- **成交量**。股票间量级不同，部分数值含小数。暂时仅能把同一股票同一时刻的相对量用于演示，不适合估算可成交股数、市场冲击或借券能力。
- **时间**。源数据带 UTC 时区。转换为美东当地时区后，以 K 线开始时间标记。09:30 的收盘信息只能在 09:35 或之后参与决策。没有补缺、插值或价格复权，未独立验证上游价格修订和复权方法。
- **样本偏差**。按历史完整性筛选整天可能忽略停牌或盘中断线带来的损失。完整日期集合只用于离线对齐。实盘遇到缺口必须在发现时冻结新单并核对旧单，不能在早盘假设下午数据完整。
- **日历**。仅保留纽约时间 09:30 至 15:55 每五分钟各一根的完整工作日。额外排除 [NYSE 2024–2026 休市和早收盘日](https://ir.theice.com/press/news-details/2023/NYSE-Group-Announces-2024-2025-and-2026-Holiday-and-Early-Closings-Calendar/default.aspx)、[2025 年 1 月 9 日临时休市](https://ir.theice.com/press/news-details/2024/The-New-York-Stock-Exchange-Will-Close-Markets-on-January-9-to-Honor-the-Passing-of-Former-President-Jimmy-Carter-on-National-Day-of-Mourning/default.aspx)和 [2026–2028 休市和早收盘日](https://ir.theice.com/press/news-details/2025/NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar/default.aspx)。其他年份未核实节假日，需供数方预先处理。不能替代券商交易状态或交易所实时日历。

## 复核与扩展

从项目根目录执行。首次导入的来源、Git blob、原始和转换后 SHA-256、日期范围、异常日保存在 [manifest.json](manifest.json)。仓库网页上的样本会更新，恢复命令仅下载清单指定且本地缺失的版本，保留已有文件。历史 blob 不再可访问时会报告失败。GetData 的许可原文见 [GetData-LICENSE.txt](GetData-LICENSE.txt)。

```sh
python3 marketdata.py --check
python3 marketdata.py --restore-samples
python3 marketdata.py --import-csv MU /path/to/MU.csv --source "供应商及数据版本"
```

每个文件只放一只美股，第一行为 `timestamp,open,high,low,close,volume`。支持 `datetime` 代替 `timestamp`，列名忽略大小写。时间须为带时区偏移的 ISO 8601 开始时间，例如 `2026-09-25T09:30:00-04:00`。使用 `--directory` 可隔离另一组研究数据，反复指定 `--import-csv` 可一次校验多只股票。默认拒绝覆盖。传入 `--replace` 会替换该代码的整段历史和清单记录，导入前应保留原始文件。

可导入的证券代码与策略允许交易的范围分开管理。导入前核对股票身份、日期重叠、价格和成交量单位、是否为实盘可见的历史快照。重新加载策略时，交集日期过少会影响回测，建议先在单独目录验证数据。
