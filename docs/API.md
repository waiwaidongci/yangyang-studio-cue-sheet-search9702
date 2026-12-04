# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 共用试听候选动作

试听动作与既有动作共用同一 SQLite、审计与回执事务。规划/回读始终按当前授权、
来源窗口与已确认状态重算；确认与签收按自然键幂等并登记为可重放动作。

| 动作 | 主要入参 | 说明 |
| --- | --- | --- |
| `plan-audition` | audition, desks[两席], at, query | 两席共享可见来源上按原规则择优；返回 `candidates`、`shared_audiences`、`created_handoffs`、`invalidated_handoffs` |
| `confirm-audition` | audition, desk, asset, track（可带 source/version） | 确认所听录音版本；版本已被重录替换时 409 `recording_superseded`，非本单坐席 409 `desk_not_on_audition` |
| `read-audition` | audition, at | 返回候选、两席确认情况与 `inbox`（仅两席都确认者） |
| `acknowledge-audition` | audition, asset/track 或 handoff，可带 fingerprint | 签收交接；已作废交接 410 `handoff_invalidated`，指纹不符 409 `handoff_conflict`，重试幂等 |
| `read-audition-handoffs` | audition, at | 回读凭据；不再共同可见的来源被遮罩（`masked=true`） |
| `reconcile-audition` | audition, at | 重新核对候选与交接，汇总 `pending`/`receipts`/`newly_invalidated` |

同义动作名（如 `plan-audition-sheet`、`confirm-recording-version`、
`list-audition-handoffs`、`reconcile-audition-candidates` 等）映射到同一组领域函数。
`publish-source`/`withdraw-source`/`grant-desk`/`block-desk` 在原事务内追加试听失效。
