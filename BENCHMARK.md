# 合成验证

Python 3.14.10，Magpie 通过本机回环 Responses 路由调用。所有请求只使用合成样例的固定分类特征。

| 运行 | 首轮耗时 | 每次请求耗时 | 每次用量 input / output / total | 正确性及异常 |
| --- | ---: | --- | --- | --- |
| 离线规则 | 7.68 ms | 无请求 | 0 | 7/7 |
| `lobsterai/glm-5.3-flash` | 2,175.82 ms | 1,199.37 / 973.36 ms | 85 / 14 / 99 <br> 90 / 13 / 103 | 8/8，回报模型与请求一致 |
| `lobsterai/deepseek-v4-flash` | 2,379.77 ms | 1,334.24 / 1,038.42 ms | 105 / 77 / 182 <br> 110 / 39 / 149 | 8/8，回报模型与请求一致 |
| `lobsterai/MiniMax-M3` | 1,224.52 ms | 1,220.97 ms | 272 / 43 / 315 | 7/8，回报模型一致，输出未通过固定标签校验，保留异常并结束本轮模型调用 |

四组第二轮均无新增状态和模型请求，缺口仍在待核。GLM 和 DeepSeek 请求的 effort 都是 `off`，路由仍分别回报 23 和 112 reasoning tokens。上游实际 effort 和账单价格待核。首版默认 GLM，依据为合成小样通过、同次对照用量较低。切换默认后再次运行 GLM，八项通过，首轮 2,162.61 ms，两次用量 95 和 100 tokens。MiniMax 仅供 bench 复现，保留 `invalid_model_hint`。

```sh
python3 run.py verify
python3 run.py bench --no-magpie
python3 run.py bench --model lobsterai/glm-5.3-flash
python3 run.py bench --model lobsterai/deepseek-v4-flash
python3 run.py bench --model lobsterai/MiniMax-M3
```
