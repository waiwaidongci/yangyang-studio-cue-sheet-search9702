# 录音提示表片段操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `grant-desk` | desk, revision |
| 2 | `desk-access` | audiences |
| 3 | `publish-source` | version, enabled, source |
| 4 | `publish-source` | version, enabled, source |
| 5 | `publish-source` | HTTP 422 |
| 6 | `find-overlapping-cues` | policy_revision, source_generation |
| 7 | `build-mix-reference` | version, answer |
| 8 | `read-answer` | version, evidence_at |
| 9 | `queue-delivery` | state, channel |
| 10 | `preview-delivery` | status, answer_version |
| 11 | `explain-find-overlapping-cues` | decision |
| 12 | `publish-source` | version, source |
| 13 | `explain-find-overlapping-cues` | decision |
| 14 | `read-answer` | HTTP 410 |
| 15 | `reconcile-deliveries` | eligible, invalidated |
| 16 | `cancel-delivery` | state |
| 17 | `build-mix-reference` | version |
| 18 | `answer-diff` | changed |
| 19 | `block-desk` | blocked |
| 20 | `read-answer` | HTTP 403 |

## 共用试听候选演示

在新数据库运行
`python3 -m service --db state/audition.sqlite3 demo --scenario fixtures/audition-demo.json`。
场景覆盖两席共见来源、择优、逐席确认、签收、撤权后重排、重录换版与冻结拒绝。

| 阶段 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 两席与试听席授权、发布三条录音 | `grant-desk` / `publish-source` | revision, version |
| 两席共见来源上择优 | `plan-audition` | shared_audiences, candidate_count=1 |
| 逐席确认所听版本 | `confirm-audition` | confirmed_by, ready |
| 试听席只收两席都确认 | `read-audition` | ready_count=1 |
| 签收交接 | `acknowledge-audition` | state=acknowledged |
| 撤掉混音席部分权限后重排 | `grant-desk` / `read-audition-handoffs` | receipt_count 保持 |
| 重录换版 | `publish-source` / `reconcile-audition` | pending=0、凭据留底 |
| 旧版本不再共同可见 | `read-audition` | ready_count=0 |
| 冻结试听席 | `block-desk` / `read-audition` | HTTP 403 |
