# 生成管道验收证据

对应任务书第八节。**逐条给出测试文件、测试名、命令、结果**，跑的是 mock，没有一个请求出网。

## 0. 怎么跑

```bash
cd knowledge-eval
python -m pytest tests/test_generation_*.py -q
# 90 passed, 1 skipped        （2026-11-27，无 DEEPSEEK_API_KEY）
```

`1 skipped` 是唯一会真联网的冒烟用例（`test_t14_live_smoke_is_optional`），CI 里没有密钥时跳过，
不失败——这就是 T14 要的行为。

全量回归与门禁：

| 命令 | 结果 |
|---|---|
| `python -m pytest knowledge-eval/tests -q` | **266 passed, 1 skipped**（生成管道 103 条 = 102 passed + 1 skipped；含真调后补的 12 条坐标系/LaTeX/两空题用例） |
| `.venv/bin/python server/tools/acceptance.py` | **256/256 passed** |
| `.venv/bin/python server/tools/check_schema_parity.py` | **ok（31 tables, 328 columns）** |
| `knowledge-eval/scripts/check_schema.py` | ok（1917 题，题库规模未变） |
| `knowledge-eval/scripts/check_content.py` | ok |
| `knowledge-eval/scripts/check_outline_coverage.py` | ok（gap 0） |
| `knowledge-eval/scripts/check_coverage_matrix.py` | ok（top-up to floor 0） |

按文件分布：

| 文件 | 用例数 | 覆盖 |
|---|---|---|
| `tests/test_generation_trigger.py` | 7 | T1 / T1b / T2 / G1 / G2 / 回退 |
| `tests/test_generation_prompt.py` | 8 | T3 / T3b / P1 / P2 / 锚点校正 |
| `tests/test_generation_validator.py` | 14 | T4 / T5 / T6 / V1 / V2 / V3 |
| `tests/test_generation_worker.py` | 18 | T7 / T9 / T10 / T6b / Q1 / Q2 / V4 / 集成 1–6 / 负样本 |
| `tests/test_generation_monitor.py` | 10 | T11 / T12 / T13 / R2 / R3 / R4 |
| `tests/test_generation_session.py` | 12 | T8 / S1 / S2 / 兜底边界 |
| `tests/test_generation_api.py` | 21（1 skip） | T14 / 错误分类 / 重试退避 / 并发上限 / 日志脱敏 / 配置翻译 |

## 1. 单元测试 T1–T14

| 编号 | 要求 | 测试 | 结果 |
|---|---|---|---|
| T1 | 池子够 5 道不建任务；差 3 道建 `need_count=5` 的任务 | `test_generation_trigger.py::test_t1_sufficient_pool_creates_nothing`<br>`::test_t1_gap_creates_task_with_need_five` | ✅ |
| T1b | 预置 2 道 + 生成 3 道 → 判够用 | `::test_t1b_generated_questions_count_as_available` | ✅ |
| T2 | 本周已生成 200 道 → 降级，不建任务 | `::test_t2_weekly_budget_blocks_generation` | ✅ |
| T3 | 固定输入 → prompt 与快照逐字节一致 | `test_generation_prompt.py::test_t3_prompt_matches_snapshot`（快照 `tests/fixtures/generation_prompt_golden.txt`，846 token） | ✅ |
| T3 | 纯函数：同输入两次相同 | `::test_t3_prompt_is_pure` | ✅ |
| T3b | 超 8000 token 时按"已做题 → 已有题 → 主因线"截断，截断后 ≤ 限额 | `::test_t3b_over_budget_truncates_excludes_first`（810）<br>`::test_t3b_then_drops_existing_then_hints`（800 / 750）<br>`::test_t3b_impossible_budget_raises_instead_of_sending`（700 抛错） | ✅ |
| T4 | 答案错的题校验不通过 | `test_generation_validator.py::test_t4_wrong_answer_is_rejected_by_rule`<br>`::test_rule_check_accepts_equivalent_forms`（3/4 = 0.75 = 75% 视为同一答案）<br>`::test_llm_only_path_is_flagged`<br>`::test_llm_second_opinion_disagreement_blocks`<br>`::test_english_word_form_rule`<br>`::test_unverifiable_answer_without_llm_is_not_released` | ✅ |
| T5 | 声称"中"但 30 字单步 → 不通过 | `::test_t5_medium_claim_with_short_single_step_stem_is_rejected`<br>`::test_difficulty_rules_accept_well_formed_items`<br>`::test_invalid_difficulty_label_is_blocked` | ✅ |
| T6 | 相似度 0.8 的第二道不通过 | `::test_t6_similar_questions_are_caught`<br>`::test_different_questions_are_not_caught`<br>`::test_similarity_is_deterministic` | ✅ |
| T6b | 学生 A 已生成的题，学生 B 生成相似题 → 不通过 | `test_generation_worker.py::test_t6b_duplicate_check_spans_students` | ✅ |
| T7 | API 连续 3 次失败 → failed，降级题标 `source=review`，仅当前学生可见 | `::test_integration_three_bad_attempts_fall_back_to_review` | ✅ |
| T8 | 学生端响应不含 `source/generated/review/suspended` | `test_generation_session.py::test_t8_generated_questions_reach_the_session`<br>`::test_s1_responses_never_contain_production_words`（ready / partial / preparing 三种） | ✅ |
| T9 | pending → running → validating → done，每步状态正确 | `test_generation_worker.py::test_t9_state_machine_walks_pending_running_validating_done`（同时断言 Q2 的三行日志） | ✅ |
| T10 | running 超 5 分钟 → 回退 pending（只回退一次） | `::test_t10_stale_running_is_requeued_once` | ✅ |
| T11 | `usage_count=10`、`correct_rate=0.05` → suspended | `test_generation_monitor.py::test_always_wrong_is_suspended_after_ten_uses`<br>`::test_always_right_is_suspended_too`（> 0.95 同样异常）<br>`::test_low_usage_is_never_suspended`（9 次不动）<br>`::test_normal_rate_stays_active`（0.7 不动） | ✅ |
| T12 | 连扫两次只 suspend 一次，队列一条 | `::test_second_scan_does_not_duplicate` | ✅ |
| T13 | passed → active；rejected → 永久下架 | `::test_pass_restores_active`<br>`::test_reject_is_permanent`<br>`::test_only_suspended_can_be_reviewed`<br>`::test_rejected_stem_still_blocks_regeneration`（R2 后半句：rejected 的题干仍在去重语料里） | ✅ |
| T14 | 集成测试必须 mock；无 `DEEPSEEK_API_KEY` 时跳过而非失败 | `test_generation_api.py::test_t14_live_smoke_is_optional`（skipif）<br>其余 89 条全部注入 `conftest.FakeClient` 或 monkeypatch `llm._post`，不构造真连接 | ✅ 1 skipped |

## 2. 集成测试（6 个场景）

全部走真实 schema 的 SQLite + 真实阈值（相似度 0.7、难度初筛 2 条），只把模型换成 `FakeClient`。

| 场景 | 测试 | 断言 |
|---|---|---|
| 1. 首批 5 道全过 | `test_integration_first_batch_all_pass` | 任务 done；5 道入库；`status=active`、`source=generated`；只调 1 次 |
| 2. 3 过 2 错 → 重试补齐 | `test_integration_partial_then_retry` | 通过的 3 道立即入库；共 5 道；调 2 次；`error` 含 `answer_conflict` |
| 3. 连续 3 次只过 2 道 | `test_integration_three_bad_attempts_fall_back_to_review` | 任务 failed；调 3 次（V5）；库中只有 2 道；兜底题 `source=review`、key 全是预置题 |
| 4. API 超时 | `test_integration_api_timeout_falls_back` | failed；`error` 含 `api_timeout`；只调 1 次（不重试） |
| 5. 与已有题相似度 ≥ 0.7 | `test_integration_duplicate_forces_retry` | 判重复 → 重试；`error` 含 `duplicate`；调 2 次 |
| 6. 学生 B 复用全局池 | `test_integration_second_student_reuses_generated_pool` | 触发器返回 `sufficient`；任务数仍是 1 |

## 3. 负样本（5 条）

| 负样本 | 测试 | 结果 |
|---|---|---|
| `exclude_summaries` 超 15 条只取最近 15 | `test_generation_worker.py::test_prompt_caps_exclude_summaries_at_fifteen` | ✅ |
| `existing_generated_summaries` 超 15 条只取最近 15 | `::test_prompt_caps_existing_summaries_at_fifteen` | ✅ |
| 同一薄弱项重复触发 3 次只建 1 个任务 | `test_generation_trigger.py::test_g1_same_weakness_reuses_one_task` | ✅ |
| difficulty 不在 {易,中,难} → 拦截 | `::test_generation_worker.py::test_invalid_difficulty_label_never_reaches_the_bank`（"中等"必须被拒，库中 0 道） | ✅ |
| review 题试图写入 `generated_question` → 被拒绝 | `test_generation_session.py::test_review_question_cannot_be_inserted_at_all`（库约束 `CHECK (source='generated')` 直接报错）<br>`::test_fallback_questions_are_session_only` | ✅ |

另外补了三条任务书没写、但值得钉住的：`test_unknown_ability_line_is_rejected`（自称的能力线
不在主因线里就拒收）、`test_answered_questions_do_not_come_back`（答过的题不再出现）、
`test_suspended_question_is_not_offered`（挂起题立刻从会话消失）。

## 4. 硬断言对照

| 断言 | 落点 | 证明 |
|---|---|---|
| **G0** 生成题算可用题 | `trigger.available_questions()` 是唯一实现 | T1b、集成 6 |
| **G1** 同学生同薄弱项只 1 个在飞任务 | `active_task()` + `active_key` 唯一索引 | `test_g1_same_weakness_reuses_one_task`（3 次触发 1 条任务） |
| **G1b** 30 天内已有题摘要进 prompt | `store.recent_generated_summaries()` | `test_prompt_caps_existing_summaries_at_fifteen`（摘要确实出现在 prompt 里） |
| **G2** 周上限 200 | `store.weekly_generated()` | T2 |
| **P1** prompt 纯函数 | `prompt_builder.build()` 不读库不看钟 | `test_t3_prompt_is_pure` |
| **P2** 截断顺序固定 | `build()` 的 while 循环 | T3b 三条；`test_prompt_too_long_degrades_instead_of_crashing` 补了"截到底仍超" |
| **V1** 至少过 A 或 B | `validator.check_answer()` | T4 六条；A、B 都不可用时返回 `answer_unverified` 不放行 |
| **V2** 难度阈值可配置 | 全部读 `validation.difficulty.*` | T5 三条（夹具改阈值即改判定） |
| **V3** 相似度确定性 | 纯函数 Jaccard | `test_similarity_is_deterministic` |
| **V4** 比对走索引 | `idx_generated_node_status` | `test_v4_duplicate_lookup_uses_the_node_status_index`（看 `EXPLAIN QUERY PLAN`） |
| **V5** 单任务调用 ≤ 3 次 | `queue.max_attempts=3` | 集成 3（`client.calls == 3`） |
| **Q1** 优雅关闭 | `request_stop()` 置位，任务跑完再退 | `test_q1_stop_finishes_current_task_then_exits`（任务 done、第二条仍 pending、只调 1 次） |
| **Q2** 状态变更日志 | `Worker._transition()` | `test_t9_...`（断言 `running/validating/done` 三行齐全） |
| **S1** 响应不含 5 个关键词 | `session.FORBIDDEN` + 按构造裁剪字段 | T8、`test_s1_responses_never_contain_production_words` |
| **S2** 未完成时先给已有的题 | `build()` 三态 | `test_s2_partial_returns_what_exists`、`test_s2_preparing_gives_one_generic_message` |
| **R1** 监控不阻塞作答 | 扫描只改 status | `refresh_counters` 与作答链路完全分离（`test_generated_answer_writes_the_ledger_only`） |
| **R2** rejected 不可逆、题干不许重生 | `monitor.review()` 里主动判断；`node_corpus()` 不筛状态 | `test_reject_is_permanent`、`test_rejected_stem_still_blocks_regeneration` |
| **R3** 扫描幂等 | `WHERE status='active' AND suspended_at IS NULL` | T12 |
| **R4** 统计异步 | 作答只写 `generation_attempt` | `test_counters_are_recomputed_from_attempts`、`test_generated_answer_writes_the_ledger_only` |

## 5. 决策 C 的补偿机制说明

### 为什么需要它

决策 C 放弃了"人工抽检前置"这道闸门：校验通过即写入正式题库，**所有触发消除的学生都能取到**。
这意味着一道答案错的题会先被孩子做到，然后才被发现。承认这个代价，就必须用别的东西补：
**用使用数据反过来找坏题**，而不是事前猜。

### 触发条件

```
每 6 小时（monitor.interval_hours）
  for 每道 status='active' 的生成题:
      refresh_counters()   # 从 generation_attempt 重算 usage / correct / rate
      if usage_count >= 10 and (correct_rate < 0.10 or correct_rate > 0.95):
          status = 'suspended'，suspended_at = now，进人工复核队列
```

三个细节都是刻意的：

1. **门槛 10 次**。一道题被两个人做对不能说明什么；10 次以下不动，避免少量样本误伤（T11 负样本）。
2. **两端都算异常**。`> 0.95` 和 `< 0.10` 一样有害：太易的题会占掉消除短窗的名额，孩子做完了
   却没练到薄弱点，等于用一道假题换走了 20 分钟。
3. **异步重算**。作答请求只往 `generation_attempt` 写一行，不碰 `usage_count`。扫描时一次性重算，
   所以作答链路永远不会因为统计而变慢（R4）。

### 复核流程

```bash
python -m scripts.generation.review_cli --list             # 队列
python -m scripts.generation.review_cli --show gen-01J...   # 题干、答案、解析、最近 10 条作答
python -m scripts.generation.review_cli --pass gen-01J...   # 题目无误 → active（学生群体特殊）
python -m scripts.generation.review_cli --reject gen-01J... # 题目有误 → rejected（永久）
```

判 rejected 之后不可恢复（R2）：否则会出现"复核—恢复—再异常"的循环，而每循环一次就有 10 个
孩子多做一道错题。同一题干也不会被重新生成：第三关的比对语料**不筛状态**，`rejected` 的题干
照样参与比对，撞上就判重复（`test_rejected_stem_still_blocks_regeneration`）。

### 与"事前抽检"的取舍

| | 事前抽检（未采用） | 事后监控（采用） |
|---|---|---|
| 延迟 | 每题都要等人看一眼，题目供给有断点 | 生成即用，零等待 |
| 成本 | 人工按题计费，与题量线性 | 人工只看异常的那 1%–5% |
| 覆盖 | 只能看"像不像有问题的题" | 只能看"真的被做错的题" |
| 漏网 | 抽检过的题也可能错 | 前 10 次使用一定漏网 |
| 结论 | 在"孩子等着做题"的场景里不成立 | 用监控频率 + 复核速度弥补 |

一句话：**这道闸门是滞后的，但它是真实数据驱动的**；事前抽检是即时的，但它只证明"人看着像对"。

### 已知的薄弱点（如实）

- 前 10 次使用一定漏网。一个节点一周可能就 5–10 人次，也就是说一道坏题可能撑到复核之前
  都不会被标记。
- 学生群体特殊（比如某个班刚讲过）会让好题的正确率冲高到 0.95 以上而被挂起，复核成本转移到
  人工。这是 `--pass` 存在的理由。
- 复核是 CLI，不是后台页面。这一轮没有教师端，CLI 是唯一入口。

## 6. 与任务书的差异（如实报告）

| 任务书 | 实现 | 原因 |
|---|---|---|
| 7.4 `usage_count` 从 `answer_record` 统计 | 单独建 `generation_attempt` 表 | 工程里没有 `answer_record`；`quiz_answer` 的外键指向 `question.id`（自增整数），而生成题只有字符串 id `gen-<ULID>`，塞不进去 |
| 兜底 review 题"记录在学生的本次消除会话中" | 存在 `generation_task.fallback_questions`（JSON） | 会话不落表（每次重新推演），所以"本次会话"需要一个落点；放任务行里省掉第四张表 |
| 生成题的 `source` 取值 generated / review | 库里约束 `source = 'generated'` | review 题不进全局题库是硬约束，与其靠代码自觉，不如让库拒绝（负样本第 5 条） |
| "每 6 小时扫描一次" | `monitor.py --loop` 的 `time.sleep` | 这台机器上 cron 只有系统项，且 6 小时一次不需要 cron 的精度；`--once` 也能被 cron 调用 |
| "Worker 每 5 秒轮询" | `queue.poll_seconds=5`，睡眠切成 0.2 秒可中断段 | 否则收到 SIGTERM 要等满 5 秒才退出（Q1） |
| 任务书示例表结构 | 增加了 `reclaims`、`fallback_questions`、`active_key` | 前两个是实现 T10 与兜底所需；`active_key` 是 G1 的数据库级兜底（并发下唯一索引挡住第二次插入） |

### 没做到 / 没验证的

1. ~~没有真实调用过 DeepSeek~~ → 2026-11-26 夜已在生产服务器上真调 6 次，见第 7 节。
   答案正确率、难度分布、批内相似度都验过了；拦下的 6 个问题全部改成代码或硬规则。
2. **方法 A 覆盖有限**：数学只认"题干里恰好一个算式"，英语只认"用所给词的适当形式填空"，
   其余全靠方法 B（模型自己给自己判卷）。`llm_only` 标记就是给这件事留的账。
3. **未部署**：迁移脚本 `server/db/migrate-2026-11-22-generation.sql` 未在生产执行；
   Worker / 监控的 systemd unit 只写在文档里，没有安装。上线顺序：迁移 → 配密钥 → 启 Worker →
   启监控。
4. **未压测**：单 Worker 的吞吐没有测过。按每个学生每周最多 200 道、每个任务最多 3 次调用估算，
   一个节点一次消除 5 道题约 1–3 次调用、10–30 秒，家用规模（个位数学生）足够。

---

## 7. 真调记录（2026-11-26 夜，生产服务器）

**方式**：代码只解包到 `/opt/wrong-quiz/local/smoke`（临时目录，跑完已删），密钥由 `tvault-run.sh`
注入，全程没有打印、没有落盘、没有写生产库，也不碰生产进程。

```bash
cd /opt/wrong-quiz/local/smoke
runuser -u wrongquiz -- env \
  CREDENTIALS_DIRECTORY=/run/credentials/wrong-quiz.service \
  TVAULT_DIR=/var/lib/tvault/wrong-quiz \
  /usr/local/bin/tvault-run.sh wrong-quiz \
  /opt/wrong-quiz/.venv/bin/python -m scripts.generation.smoke --verify
```

| 轮次 | 耗时 | prompt / completion | 难度分布 | 批内最高相似度 | 自校验 |
|---|---|---|---|---|---|
| 1（无 `--verify`） | 2.7s | 506 / 563 | 2中1难2易 ✅ | 0.13 | — |
| 2（无 `--verify`） | 3.3s | 506 / 760 | 2中1难2易 ✅ | 0.15 | — |
| 3 | 3.1s | 560 / 603 | 2中1难2易 ✅ | 0.11 | 1/5 |
| 4（+校验） | 3.3s | 560 / 644 | 2中1难2易 ✅ | 0.04 | 1/5 |
| 5 | 3.3s | 560 / 666 | 2中1难2易 ✅ | 0.03 | 4/5 |
| 6（最终） | 2.8s | 604 / 838 | 2中1难2易 ✅ | 0.02 | **5/5** |

### 真调才现形的 6 个问题

单元测试全绿、真调第一轮就 1/5 —— 这 6 条全是 mock 抓不到的：

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 题干出现 `\frac{3}{8}` | prompt 旧规则写着"LaTeX 或纯文本都可"；题库 1917 道题没有一个 LaTeX，电视端也不渲染 | `validator.plain_math()` 入库前确定性替换；翻不掉的 `\alpha` 判 `latex_residue`；prompt 第 5 条改硬规则 |
| 2 | 选择题 4/5 判 `answer_conflict` | 题目 `correct_answer` 存选项原文，方法 B 只回一个 `A` | `validator.align_answer()`：字母 ↔ 选项原文，两个方向都对齐 |
| 3 | 判断题判冲突 | 题目存 `正确`，二次求解回 `√` | `canonical_answer()` 把 `√/对/T` 归一成 `正确`；入库时判断题统一存 `正确/错误` |
| 4 | "边长 3/8 米的周长"判错 | 正则找不到运算符时把 `/` 当除号，`3/8` 被算成 3÷8 | `_expressions()`：除号两侧紧贴数字的匹配不算算式 |
| 5 | `8/3` vs `24/9` 判冲突 | 纯字符串比较 | `answer_matches()` 追加数值比较（`Fraction`，1.5 也认） |
| 6 | `20/7；大` vs `正确；20/7；大` | 模型出"先算再说明"的两空题，孩子端只有一个输入框 | 按形状拦：答案含分号或题干两个 `____` → `multi_blank_answer`；prompt 第 6 条写明"每题一个作答位置" |

### 人工复核（最后一轮 5 道）

| 题 | 我的答案 | 模型答案 | 一致 |
|---|---|---|---|
| 计算 2/7 × 3 | 6/7 | 6/7 | ✅ |
| 5/8 米 × 3 根的列式 | 5/8 × 3 | A（= 5/8 × 3） | ✅ |
| 4/9 × 2 的意义判断 | 正确 | 正确 | ✅ |
| 桶油 7/12 千克 × 3 桶用去 5/6 千克 | 11/12 | 11/12 | ✅ |
| 3/8 × 4 的算式意义 | 4 个 3/8 相加 | A | ✅ |

`llm_only` 比例 4/5：方法 A 只覆盖"题干里恰好一个算式"的填空，其余全靠二次求解——与设计预期
一致，不是回归。

---

## 8. 任务书 §8 的 10 条自查

在 Ubuntu 22.04.5、`wrongquiz` 账号下逐条执行（`env -i` 清空环境）：

| # | 项目 | 命令 | 结果 |
|---|---|---|---|
| 1 | 只靠环境变量能启动 | `env -i HOME= PATH=/usr/bin:/bin DEEPSEEK_API_KEY=sk-fake-0123456789 QUIZ_DSN=... bin/app`（另配端口） | ✅ 起来了，`event=startup model=deepseek-flash key_present=True ports=18444,18101 db=mysql` |
| 2 | 缺 Key 快速失败 | `env -u DEEPSEEK_API_KEY python -m scripts.generation.worker --once` | ✅ 退出码 78，stderr 只有一句 |
| 3 | 不依赖 HOME | 同上但 `HOME=` | ✅ 正常启动（配置、证书、DSN 全绝对路径） |
| 4 | 不写允许范围外的路径 | `strace -f -e trace=openat,creat` | ⚠️ **未验证**：沙箱约束只在 systemd 单元里生效，临时进程跑不出真实结论；靠 `ProtectSystem=strict` + 只往 stdout 打日志来保证 |
| 5 | 端口可覆盖 | `--listen 0.0.0.0:18444` / `PORT` | ✅ 监听到 18444 与 18101。注意 `bin/app` 里 `deploy.env` 在环境变量之后 source，所以线上要改端口得改 `deploy.env`，`PORT=... systemctl restart` 不生效 |
| 6 | 日志无 Key | `grep -c "sk-" app.log` | ✅ 0 次 |
| 7 | 前台运行 | `ps -o pid,ppid` | ✅ python 是 `runuser` 的直接子进程，没有第二层；`bin/app` 用 `exec` |
| 8 | SIGTERM 优雅退出 | `kill -TERM` | ✅ 退出码 0，最后一行 `event=stopped listeners=2`，用时 < 1s |
| 9 | 不调 tvault | `grep -rn tvault scripts/ server/app/` | ✅ 只出现在注释与一句 FATAL 文案里，没有 invoking |
| 10 | 无硬编码密钥 | `grep -rn "sk-[A-Za-z0-9]\{8,\}"` | ✅ 0 处 |

---

## 9. R1：MySQL 空库全链路（2026-11-26）

本地 277 条测试全跑在 SQLite 上，生产是 MySQL 8。这一节记录真库上的结果。

| 项 | 结果 |
|---|---|
| 迁移（11-21 状态机 + 11-22 生成管道，在生产结构上逐条执行） | ok |
| `check_db_parity` 结构 | **31 表 / 328 列 ok** |
| `check_db_parity --content` 内容规则 | ok |
| 导入课程 / 题库 | 28 unit、67 topic / **1917 题、6046 选项、390 答案** |
| `scripts.generation.r1_smoke`（触发 → 真调 Worker → 监控 → 复核 → 会话，十步） | **全部通过** |
| 生成结果 | 6 道（3 易 2 中 1 难），任务 `done`，一次调用约 3 秒 |
| G0 跨学生 | 第二个学生看得到 6 道，触发直接 `sufficient` |
| S1 会话视图 | `status=ready`，题数 5，序列化后无 `source/generated/candidate/review/suspended` |
| 库约束 | 写 `source='review'` 被 MySQL 拒绝：`3819 Check constraint 'ck_generated_source'` |
| 监控 | usage=11 全错 → suspended → 复核 passed → active；再扫幂等 0 条；rejected 不可逆 |
| MySQL 空库验收 | **256/256 passed**（`quiz_accept_r1`，schema.sql 建库） |
| 生产 `quiz` | 未变：28 表 / weakness 13 列 / 1917 题 / 服务 active |

真库才暴露的 6 个问题（保留字 `key`、JSON 列返回字符串、"生成 0 道题"、`json_object` 与裸数组
冲突、难档字数下限与建议字数打架、复核通过后被下一次扫描再次挂起）逐条记在
`docs/generation-pipeline.md` §16.2，修法与回归测试都在同一个提交里。

测试总数：**277 passed, 1 skipped**（跳过的仍是唯一会真联网的冒烟）。
