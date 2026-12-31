# 更新美股五分钟历史数据

`history_import.py` 从本地 CSV 或本人已获授权的 Alpaca 行情接口创建独立快照，默认写入 `data/fiveyear`。不读取嘉信账户、不下单、不更新旧报告。使用 `ALPHA_PRINTER_HISTORY=data/fiveyear python3 server.py --open` 可指定该目录。需要 Python 3.11 及以上版本和纽约时区数据，无额外依赖。

## 选择一种导入方式

### 本地 CSV

每只股票一份以代码命名的文件，代码必须是 `engine.NAMES` 中的美股普通股。使用同一行情口径。五分钟柱以起点标记，时间需要 ISO 8601 时区偏移。首行可使用 `timestamp,open,high,low,close,volume`，也接受 `datetime` 作为第一列。纽约冬令时开盘为 09:30−05:00，夏令时为 09:30−04:00。若数据商标记的是柱末，需要在导入前先按数据商定义转换。

在项目目录运行命令，替换文件路径和来源。若研究需要比较不同区间，可明确传入 `--start 2021-10-01 --end 2026-09-30`，日期两端均包含。

```sh
python3 history_import.py --csv /path/AAPL.csv /path/MU.csv /path/NVDA.csv /path/TSLA.csv \
  --source '供应商名称、版本和复权方式'
```

### Alpaca 只读行情

适用于已获授权的个人用户。先查阅 [官方历史 bars API](https://docs.alpaca.markets/us/reference/stockbars)、[行情权限说明](https://docs.alpaca.markets/us/docs/about-market-data-api)和[认证及来源差异](https://docs.alpaca.markets/us/docs/market-data-faq)。示例使用 SIP，实际可访问范围以个人许可及接口响应为准。IEX 只代表单一交易所，量比策略不能直接与 SIP 结果混用。

在本机受信任的 zsh 终端中执行。凭据通过隐藏输入传入当前子进程，工具仅在显式使用 `--alpaca` 时读取。请勿把密钥写入代码、命令历史、数据来源、网页或聊天。

```zsh
(
  read -rs 'APCA_API_KEY_ID?Alpaca key ID > ' || exit 1
  printf '\n'
  read -rs 'APCA_API_SECRET_KEY?Alpaca secret > ' || exit 1
  printf '\n'
  export APCA_API_KEY_ID APCA_API_SECRET_KEY
  python3 history_import.py --alpaca AAPL MU NVDA TSLA --feed sip --adjustment raw
)
```

程序只调用固定地址 `GET https://data.alpaca.markets/v2/stocks/bars`，每页最多请求 10,000 根，按分页标记读取所有股票，禁止重定向。无权限时不改用其他行情源。默认 `raw` 保留原始价格和股数，`split` 按拆股调整价格与成交量。拆股附近的量比、固定每股费用、整数股和股票代码沿革需要另行核实。股票身份按研究截止日识别，固定股票池可能含幸存者偏差。

## 校验覆盖范围

- 未提供日期时，截止日取纽约当地最近一个已收盘至少 15 分钟的完整交易日。研究区间从五年前对应日期的下一天起算，另向前申请 20 个完整交易日供指标预热。若数据缺失，初始 20 个共同完整交易日仍只用于预热，首个可测日期可能晚于请求起点。
- 每根柱换算为纽约时间，保留 09:30 至 15:55 的开始时间。剔除周末、休市、提前收市、重复、错位、少柱、零成交量和异常价格日。每个有效交易日恰好 78 根。没有补价或补量，整日过滤可能引入样本偏差。历史日历参照 NYSE 的[2020 至 2022 年](https://ir.theice.com/press/news-details/2019/NYSE-Group-Announces-2020-2021-and-2022-Holiday-and-Early-Closings-Calendar/default.aspx)及[2022 至 2024 年](https://ir.theice.com/press/news-details/2021/NYSE-Group-Announces-2022-2023-and-2024-Holiday-and-Early-Closings-Calendar/default.aspx)公告，后续日期沿用[项目日历](../data/QUALITY.md)。
- 最少需要 25 个共同有效交易日。查看终端中的实际首末日、交易日数及覆盖率。命令请求五年不代表已有完整五年。用于交易台回测时请加 `--require-complete` 并限制在 1 至 13 只股票。缺日将中止导入。
- `coverage.json` 的 `missing_by_symbol` 记录各股请求区间内缺失或不合格日期，`missing_research` 还计入因预热不足而不可测的日期。分母为要求区间内日历预计的完整交易日。清单 `manifest.json` 记录实际行情范围、剔除原因、输入摘要、转换后 CSV 摘要和覆盖报告摘要。接口模式下输入摘要对应从 API 提取的标准 OHLCV 内容。
- 已存在的目录不会被改写。再次导入时用 `--directory /path/to/new-snapshot` 创建独立快照。设置 `ALPHA_PRINTER_HISTORY` 指向新目录后重启服务即可使用。

本地校验和离线测试均不需要 API 凭据。

```sh
python3 marketdata.py --directory data/fiveyear --check
python3 -B -m unittest discover -s tests -p test_history_import.py -v
```
