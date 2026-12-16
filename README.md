# Hermont

Hermont 取意于 Hermes（赫尔墨斯）和 ontology（本体）。它从微信、飞书 IM 和邮件增量中识别消息所报告的销售事实，保留已有 Case 关联和待核证据。当前版本提供本地分拣、去重、缺口标记和可选的只读采集。组织、联系人、商机、订单和交付之间的实体关系属于后续建模方向。

在 macOS 或 Linux 上用 Python 3.11+ 从本目录直接试跑。以下命令用合成数据，无需安装依赖、接入账号或配置模型。

```sh
python3 run.py scan --input examples/offline.jsonl --no-magpie
python3 run.py verify
python3 run.py bench --no-magpie
```

## 配置只读巡查入口

`inbox.py` 从当前用户的 `~/.config/sales-message-triage/site.toml` 读取部署配置。参照 [配置样例](site.example.toml) 在仓外创建文件，仅允许当前用户读写（`chmod 600`）。填入已授权的地址、用户、路径和身份约束。样例使用占位值。快照和关联文件按 `patrol.directory` 解析，须在该目录内。

- 微信主端的凭据文件须是已有 MCP 提供方配置。该条目的 HTTP 地址必须与配置中的数字 IPv4 和端口完全一致，令牌只在本地进程内读取。
- 微信第二端通过已核主机密钥的 SSH 连接读取已有实例。启动脚本须提供 `resolve_instance`、`instance_env_file`、`load_env` 和 `read_token`，远端 Python 以回环地址访问服务。令牌始终留在读取实例的主机。
- 飞书 IM 和邮件通过已有 Linux 用户会话运行 `lark-cli`。程序验证配置中的用户显示名和会话返回的用户 ID，在读取后复核身份。
- SSH 使用默认密钥及主机密钥文件，跳过用户及系统 SSH 配置文件，目标端与可选跳板都启用严格主机密钥验证。配置文件只存路径与约束。API 令牌、SSH 密钥和登录态继续由现有提供方持有。

## 从微信巡查清单直接预筛

```sh
python3 inbox.py wechat --help
python3 inbox.py wechat --channel example-channel --page-size 8 --max-pages 2 --no-magpie
python3 inbox.py wechat --no-magpie
```

省略 `--channel` 即查现有巡查清单，可重复传参缩小到指定清单键。入口在两端分别核登录身份和会话可见性，以各自的消息号和时间游标为基准。分页跨过锚点同一秒并核验页间重叠。脱敏输出区分会话不可见、巡查已记未入群、未追到锚点、分页未完成、身份异常及其他读取缺口。群聊能回读但名单无法独立确认成员身份时，另标 `chat_visible_membership_unverified`。私聊员工端缺本端游标时留缺口。

聊天、Case 和消息定位以稳定引用输出。两端只在同群、同服务端消息号、同内容与 Case 一致时合并。正文在本机内存归一化和分拣。原巡查游标按其业务流程推进。现有游标只有已读消息号和时间，旧消息同号改文需要沿原渠道复核。缺口端的结果为 `hold`，完整端仍可预筛。

可选 `--dedup-state FILE --commit-dedup` 将脱敏分拣去重记到独立文件，适用于原巡查游标尚未推进时反复演练。默认只读并输出 JSON，空增量无需模型。

## 从飞书巡查时间窗预筛

```sh
python3 inbox.py im --page-size 6 --max-pages 1 --no-magpie
python3 inbox.py mail --page-size 6 --max-pages 1 --no-magpie
```

两路从各自飞书巡查游标前 10 分钟读到本轮冻结的上界。IM 沿用跨会话时间查询。已有销售 Case 证据所关联的会话可以分拣正文，其他会话的新增或修订保留脱敏定位并标为销售归属待核。IM 的查询端会返回消息明细，未知归属的明细只用于本机去重判断，结果只保留引用。附件、原件和后续业务回查沿原巡查办理。

邮件限本人主邮箱的时间窗摘要，按采购单、报价、验收、商务发票等主题词筛出待核项。正文、附件以及主题词范围外的业务邮件由原巡查补足。输出区分主题未命中数量、实际读到的时间范围、页数和分页缺口。邮件主题预筛无需模型。两路都只读生产进度，分页受限或中途失败时记录缺口，已取得且身份可核的部分标为 `hold`。

## 扫描本地增量

先准备 UTF-8 JSONL，一行一条。下面两条均为合成示例。

```jsonl
{"source":"wechat","account":"synthetic-wx-a","chat_id":"chat-1","id":"wx-123","text":"会议改到下周三。","case_id":"demo","ts":"2026-12-16T10:00:00+08:00"}
{"source":"email","account":"synthetic-mail","chat_id":"mail-thread-1","id":"mail-321","text":"已经打款，请查一下款项。","case_id":"demo"}
```

`source` 用 `wechat`、`feishu_im` 或 `email`。微信双号各用稳定的 `account`，飞书和邮件也应标明实际读取账号。必填字段为 `source`、`account`、`chat_id`、`id`、`text`，可补 `case_id` 和 `ts`。邮件按单条邮件 ID 做 `id`，会话或邮件线程 ID 做 `chat_id`。附件或语音未解时保留原件定位，归一化后的文字只是本轮可读输入。

```sh
mkdir -p local
python3 run.py scan --input local/messages.jsonl --state local/inbox.state.json
python3 run.py scan --input local/messages.jsonl --state local/inbox.state.json --commit-state
python3 run.py scan --input local/messages.jsonl --state local/inbox.state.json --no-magpie
```

默认预览，包括带 `--state` 的调用。`--commit-state` 才会写入独立分拣状态，使用文件锁、原子替换和 0600 权限。状态保留消息指纹及跨微信合并证据定位，保存在本机。首次确认写入后，同一路径重跑相同消息会静默，变更的正文或 Case 关联会重新分拣。首版按消息版本内容去重，遇到同一消息正文回滚到已见内容时也会静默。状态随唯一消息增长，适合小批增量和短期复跑。

`candidate` 表示原消息有明确表述，`review` 需要人工查看，`hold` 表示来源覆盖不全。用 `evidence` 回查原消息。采购预测、明确订单表述、转账线索和明确到账表述分开。订单和到账标签均表示消息所报内容，业务确认取原件或银行记录。程序输出本地 JSON，不会发消息、改 Case、改日程或写巡查游标。

正式采购单签发可归入订单已报告。转账截图或汇出后等回单均留待核。同一条消息出现冲正、资金退回、支付失败或回单作废时，优先按手头证据人工核对，暂停正向到账判断。有明确完成表述的资金退回才标为已报告，退款申请、明确否定和货物退回按各自状态处理。演示等预约变更、试用需求、质量问题、未解媒体和无法可靠分类的新内容进入待核。仅有简单收悉或致谢时保持静默。需要补看旧版已去重的消息，可用独立临时状态复跑原始导出。

同一消息按来源、账号、会话、消息 ID 去重。跨微信账号合并还要求可信导出方提供相同的 `event_id` 与 `event_evidence`，并且 Case 与正文一致。共同证据填可回查的稳定指针。仅凭同文或时间接近不要填。合并后保留两端定位，冲突保留待核。

## 覆盖缺口和原巡查游标

用 `--coverage local/coverage.json` 传入本轮已知缺口。文件内每项填 `source`、`account`、可选 `chat_id`。省略 `chat_id` 表示该账号全端缺口。账号填 `*` 可标记该来源全端。受影响消息保留待核，跳过去重提交，补齐后可重读。

```json
[{"source":"wechat","account":"synthetic-wx-b","chat_id":"chat-1"},{"source":"email","account":"synthetic-mail"}]
```

可同时读取现有微信、飞书消息和邮件巡查快照。

```sh
python3 run.py scan --input local/messages.jsonl --state local/inbox.state.json \
  --patrol-dir /path/to/patrol-snapshots \
  --patrol-accounts synthetic-wx-a synthetic-wx-b synthetic-im synthetic-mail
```

账号参数依次对齐微信主端、员工端、飞书 IM、飞书邮件。读取微信各会话顶层和 `employee_cursor` 的 `gap`，以及飞书两份快照的 `gap` 和 `has_more`。已有游标继续供原巡查续读，本工具读取的是快照里的覆盖信息。与现有游标共用本轮导出的 JSONL，独立建立去重状态。请通过 `--coverage` 补充快照生成之后的新缺口和新导出端点。

## Magpie 和合成验证

先走规则。仅对新的、有业务分类歧义的消息请求模型建议。同一组分类特征同轮复用，默认最多两次请求，单次 HTTP 超时 8 秒、输出上限 128 tokens。消息正文、账号、客户、Case、时间和证据定位都不进入模型请求。只读本机 Magpie 配置和模型目录，直连数字回环地址，无工具执行。默认 `lobsterai/glm-5.3-flash`，也可明确选择 `lobsterai/deepseek-v4-flash`。异常、一致性校验失败或配额用完时保留待核与异常类型，本轮无重试或自动换模型。

`bench` 固定使用十条自带的合成消息，校验分类、合并证据、缺口和二次扫描。在线分拣验证失败返回非零。合成测试的用量与复跑命令见 [BENCHMARK](BENCHMARK.md)。

采用 [MIT 许可证](LICENSE)。
