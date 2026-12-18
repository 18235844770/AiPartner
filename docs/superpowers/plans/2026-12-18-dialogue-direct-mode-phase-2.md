# 第二阶段：陪伴者对话直连模式

> 状态：**已实现（2026-12-18）**。默认 `DIALOGUE_DIRECT_MODE_ENABLED=false`，与深度两阶段并存。

## 目标

- 普通日常对话一次对话模型请求（流式表达）。
- 复杂场景保留决策 + 表达两阶段。
- 本地规则路由，不增加分类模型请求。

## 配置

```env
DIALOGUE_DIRECT_MODE_ENABLED=true
```

## 路由（`turn_routing.py`）

| 场景 | 模式 |
| --- | --- |
| 日常闲聊、分享、普通提问 | DIRECT |
| 道别/收束、拒绝话题、关系边界、事实更正、记忆冲突、对陪伴者反馈 | DEEP |
| 危机表达 | DEEP |
| 明确要求安静且无实质内容 | DIRECT（0 次模型，本地 Quiet） |

## 实现要点

- `direct_dialogue_messages`：精简人格/状态/记忆上下文。
- `synthesize_direct_suggestion`：合成可落库的决策记录与状态更新输入。
- `iter_user_turn` 按路由分支，直连只调用 `CONVERSATION_RESPONSE` 流式一次。

## 验收（待 Beta 实测）

- [ ] 普通闲聊仅 1 次对话模型请求
- [ ] 平均响应时间下降 ≥30%
- [ ] 与第一阶段合并后总请求较原始架构下降 ≥50%
- [ ] 相同剧本新旧各 30 轮对照
- [x] 自动化回归通过