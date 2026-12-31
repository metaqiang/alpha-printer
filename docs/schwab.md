# 嘉信只读成交图

页面能按股票和纽约日期查看账户成交与 5 分钟线。合成演练独立运行。以嘉信行情驱动的模拟遇到查询失败会停止，不切换成合成价格。**尚未用真实账户完成联调。页面没有实盘下单、撤单或自动跟单权限。**

## 本机配置

1. 通过[嘉信开发者门户](https://developer.schwab.com/products/trader-api--individual)核实本人账户是否可使用个人 Trader API，按[官方应用申请指引](https://developer.schwab.com/user-guides/apis-and-apps/create-an-app)取得所需的账户交易及市场数据权限。授权条件和可用数据以本人账户为准。
2. 用已批准的应用完成官方 OAuth 2.0 授权。用同一授权查询 `GET /trader/v1/accounts/accountNumbers`，核实选中的账户并取得 `hashValue`。本项目没有登录页面、令牌刷新服务或密钥文件。不要把账户密码、应用密钥、刷新令牌或账户号发到聊天框或页面。
3. 仅向本机后端注入环境变量 `SCHWAB_ACCESS_TOKEN` 和 `SCHWAB_ACCOUNT_HASH`。前者是当前访问令牌，后者是上一步的 `hashValue`。例如在 macOS 终端进入项目目录后，用以下 zsh 命令在子 shell 中隐藏输入，不将值写进命令历史。只在受信任的单用户电脑使用。
   
   ```zsh
   (
     read -rs 'SCHWAB_ACCESS_TOKEN?Access token > ' || exit 1
     printf '\n'
     read -rs 'SCHWAB_ACCOUNT_HASH?Account hash > ' || exit 1
     printf '\n'
     export SCHWAB_ACCESS_TOKEN SCHWAB_ACCOUNT_HASH
     python3 server.py
   )
   ```

4. 打开终端打印的本机网址，在嘉信只读视图选择股票和交易日后手动查询。显示已配置仅代表凭据格式通过检查。遇到授权过期或权限不足，先向嘉信核实，再使用更新后的令牌重启服务。重启前暂停模拟并确认状态。无凭据时可使用合成演练和历史回测。

同机其他进程可能访问本地接口。不要代理到公网、转发本机端口或将本服务部署在共享服务器。后端的只读约束仅针对本应用，令牌本身可能拥有更多权限，请妥善保管。

## 当日后台跟踪

嘉信视图可以主动启动 1 至 4 只白名单股票的只读跟踪。它与历史回放使用不同的后台线程。启动后立即查询，随后每 60 秒依次读取各股，整轮都成功后才替换上一批数据。更新时间是纽约时间下本轮的完成时间，行情和交易流水本身可能更早。切换标签页或关闭浏览器不会停止任务，前提是电脑醒着且本地服务在运行。

- 使用项目内 2024–2028 年的完整交易日日历。仅在纽约时间 09:30 至 16:00 之间允许启动，跳过周末、已收录的休市和提前收市日。临时停市需另行确认。16:00 后执行最后一轮并自动停止，后续更正可手动查阅。
- 令牌过期、网络错误或返回异常会停止跟踪，保留的上一轮数据可能过时。查询失败不会自动重发，不会产生委托。避免跟踪期间重复发起独立查询。
- 同一服务的页面共享一个任务。主动停止会立即清空跟踪记录，正在进行的请求完成后会被丢弃。收盘或异常停止后，结果仅存内存，纽约日期变化后清除。重启服务需重新主动启动。
- 后端使用带本机会话令牌的 `POST /api/schwab/watch`。请求示例为 `{"action":"start","symbols":["MU","NVDA"]}`、`{"action":"status"}` 和 `{"action":"stop"}`。查询状态只读取本机缓存。

## 图表口径

- 页面使用经本机会话令牌校验的 `POST /api/schwab/day`。请求体只需 `symbol` 和 `day`，例如 `{"symbol":"MU","day":"2025-07-01"}`。历史数据深度取决于账户和数据源。示例日期仅说明格式。
- 后端分别向 `api.schwabapi.com` 请求 `GET /marketdata/v1/pricehistory` 和 `GET /trader/v1/accounts/{hashValue}/transactions`。每次仅允许一个查询任务。总等待上限 10 秒，不跟随重定向，不自动重试。服务端不会保存原始响应，账户标识与令牌不会进入图表。
- 以纽约时区 09:30 至 16:00 为查询边界，自动处理夏令时。只显示已结束的 5 分钟线，剔除盘前盘后行情，缺失 K 线不填补。单日查询不会独立校验提前休市时间。若盘中最后一笔发生在未结束的 K 线内，成交记录可能先出现，稍后刷新再看图标。
- 成交取有效 TRADE 流水的普通股条目，以流水时间定位，按活动编号去重。用证券数量正负和开平仓方向区分买入、卖出、卖空及回补。只返回本次所选股票的时间、方向、价格、股数和来源。缺乏完整成本基础时盈亏留空。券商流水可能延迟、合并成交或更正，图上没有记录不能证明未成交。
- **如有断线、报错、未知委托或持仓差异，先在嘉信官方客户端核对未结委托、持仓、部分成交和保护单，避免重复下单。** 回放的确认或跳过操作只影响模拟账户。

## 执行适配器的边界

`schwab.build_order` 可构造普通股整股、常规时段、当日有效的限价委托。仅用于接口契约测试。`OrderAdapter` 不提供网络发送器，默认拒绝提交，页面没有启用入口。隔离测试向适配器注入测试替身，用同一 SQLite 账本和稳定的委托标识防止重复派发。先持久化未知状态，再调用测试替身。即便返回 201，也只记为已受理。超时或异常维持未知状态并锁定新提交。不能靠换标识、重建账本或重启进程处理未知订单。

真实自动执行还需要独立授权、实时行情质量校验、购买力与持仓核对、可借券校验、订单生命周期与部分成交处理、异常对账、风控联动和真实环境验收。另见[接管演练说明](execution.md)。本版不具备这些实盘执行条件。

可用以下两条命令离线复核。

```sh
python3 -m unittest discover -s tests -p 'test_schwab.py' -v
python3 -m unittest discover -s tests -p 'test_brokerfeed.py' -v
```

测试固定使用模拟响应和发送替身，不需要真实凭据。

## 参考资料

- 嘉信的[官方功能介绍](https://www.schwab.com/learn/story/ways-ai-trading-tools-help-increase-efficiency)和[开发者指南](https://developer.schwab.com/user-guides)说明能力和申请流程。实际接口以授权后官方文档为准。
- 适配字段另参考社区的[历史行情接口](https://schwab-py.readthedocs.io/en/latest/client.html)、[交易流水示例](https://github.com/tylerebowers/Schwabdev/blob/main/docs/pages-raw/api.md)和[委托方向说明](https://schwab-py.readthedocs.io/en/latest/order-builder.html)。社区样例无法替代账户实测。
