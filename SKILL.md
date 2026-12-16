---
name: sales-message-triage
description: 用 Hermont 本地预览双微信、飞书 IM 和邮件的销售消息增量，整理项目关联、证据定位和人工待核事项。适用于巡查导出后的分拣和验收复跑。
---

# 销售消息分拣

- 从 `python3 run.py scan --input examples/offline.jsonl --no-magpie` 离线试跑。已授权的巡查接入使用仓外私有配置，入口与范围见 [README](README.md)。
- 从已授权的来源取增量，归一化为 [README](README.md) 所示的 JSONL。保留实际读取账号、会话 ID、消息 ID 和已有 Case 关联。两端同一事件只有在导出者握有可回查的共同证据时才填跨端关联字段。
- 用 `python3 run.py scan --input FILE --state FILE` 预览。把确知的覆盖缺口随输入传入。复跑时沿用独立的分拣状态文件，确认预览后才按任务授权使用 `--commit-state`。
- 从 `evidence` 回查原消息。预约变化核实新安排，采购意向核实正式订单，已付款凭证核实实际入账。`candidate` 表示消息含明确表述。涉及业务更新、发送或排班时按原工作流办理。
- Magpie 只接收固定的分类标签。模型建议只供人工待核，路径异常时保留待核。需要离线复跑可加 `--no-magpie`。用 `python3 run.py verify` 和 `python3 run.py bench` 验证回归与合成样例。
