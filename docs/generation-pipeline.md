# 消除阶段题目生成管道

薄弱项立案后，如果"预置题 + 已生成题"凑不出一次消除所需的 5 道（2 中 + 1 难 + 2 易/中），
由这条管道按主因线动态向 DeepSeek 要题；三道校验全过才写入正式题库，**全局可用**（决策 C）。

管道的定位是**补位**，不是替代：1917 道预置题库一字未动，立案窗口、消除短窗、等级边界也一字未动。
预置题够用时这条管道完全不会被触发。

---

## 一、一次生成的生命周期

```
① 判分事务提交
   └─ grade.py / h5.py 在 with db.tx() 之外调用 trigger.after_answers()
      └─ 任何异常都被吞掉并记日志：生成坏了不能回滚孩子的判分

② 触发器 generation.trigger.check(学生, 节点)
   ├─ 池子够 → sufficient，什么都不做
   ├─ 已有在飞任务 → reuse_task（G1）
   ├─ 本周已生成 ≥ 200 道 → budget_exceeded（G2）
   └─ 否则 → 落一行 generation_task(status=pending)，带上缺口与已做题 ID 黑名单

③ Worker（scripts/generation/worker.py，5 秒轮询，单并发）
   pending → running → validating → done / failed
   每轮按"当前还缺什么"重新组装 prompt，最多 3 次

④ 三道校验（scripts/generation/validator.py）
   答案自校验 → 难度初筛 → 3-gram 去重
   ├─ 通过 → generated_question(status=active)，立即可被所有学生取到
   └─ 3 次仍凑不齐 → failed + 兜底（该学生做过的预置题，只进本次会话）

⑤ 事后监控（scripts/generation/monitor.py，每 6 小时）
   usage_count ≥ 10 且 correct_rate < 0.10 或 > 0.95 → suspended，进人工复核队列
   复核 passed → active；rejected → 永久下架
```

## 二、文件分工

| 文件 | 职责 | 明确不做什么 |
|---|---|---|
| `scripts/generation/config.py` | 读 `config/generation.yaml`，启动时校验必需键 | 不写类型体操（值保持标量/dict） |
| `scripts/generation/store.py` | 唯一的 SQL 出口：任务、生成题、账本、池子、缺口 | 不判断业务（不决定要不要生成） |
| `scripts/generation/trigger.py` | 判断"够不够"，落任务（G0/G1/G2） | 不调模型、不写题 |
| `scripts/generation/prompt_builder.py` | 纯函数组装 prompt，按固定顺序截断 | 不读库、不看时钟（P1） |
| `scripts/generation/deepseek.py` | HTTP 传输，方法 B 的二次求解 | 不重试（重试由 Worker 计数） |
| `scripts/generation/validator.py` | 三道关的纯函数判断 | 不取比对语料（Worker 取） |
| `scripts/generation/worker.py` | 编排：认领、重试、入库、兜底、状态日志 | 不决定阈值（全都来自 config） |
| `scripts/generation/monitor.py` | 事后扫描、复核状态迁移 | 不参与作答链路（R1） |
| `scripts/generation/review_cli.py` | 人工复核的命令行 | 不写复核理由（只有 passed/rejected） |
| `scripts/generation/session.py` | 学生端视图：ready / partial / preparing | 不泄露任何来源信息（S1） |

`scripts/` 放在仓库根而不是 `knowledge-eval/` 里：服务端运行时（`server/app/api.py`、
`grade.py`、`h5.py`）要 import 它，跟着 `server/` 的可导入路径走。

## 三、触发点与三道硬约束

触发点在**判分/录错题事务提交之后**，两处：

- `server/app/grade.py`：电视端交卷判分后，按本次涉及的 topic 逐个触发；
- `server/app/h5.py`：家长录纸质错题后触发（纸面错题也会立案）。

两处都放在 `with db.tx()` 之外，理由有两条：触发要读薄弱项行，行在事务里还不存在；
入队失败必须不能把孩子的判分回滚。

| 约束 | 含义 | 落点 |
|---|---|---|
| **G0** | 生成题算可用题，池子全局共享 | `trigger.available_questions()` 是唯一实现，触发器与 Worker 共用 |
| **G1** | 同学生同薄弱项同时只允许一个在飞任务 | 先查 `active_task()`，再由 `generation_task.active_key` 的唯一索引兜底（并发下另一路插不进来） |
| **G1b** | 30 天内同节点同线同难度的生成题摘要注入 prompt | `store.recent_generated_summaries()`，`ORDER BY created_at DESC` |
| **G2** | 单学生单自然周 ≤ 200 道 | `store.weekly_generated()` 数**已落库的生成题行数**，不是"请求次数" |

`need_count` 恒为 5：一次消除的量。缺口只影响中/难的配比，不影响总量——凑 5 道是这条管道的
唯一目标，"多给几道备着"没有意义，孩子只做 5 道。

## 四、队列：数据库任务表 + 轮询

这台机器上没有 Redis / RabbitMQ / Celery（`server/requirements.txt` 明确要求依赖表短），
装一个只为放十几条任务不值当。所以队列就是 `generation_task` 表本身：

- 每 5 秒查一条 `status='pending'`，`ORDER BY created_at` 取最早；
- 认领是一条带条件的 UPDATE（`WHERE task_id=? AND status='pending'`），改到行的才算认领成功，
  多 Worker 并发也不会重复处理；
- 单 Worker 串行处理：同时调 API 只会触发限流；
- 任务总时限 120 秒（含所有重试），超时记 `timeout` 后走兜底；
- Worker 崩溃后 `running` 超过 5 分钟自动回退 `pending`，**只回退一次**（`reclaims` 列），防止
  "崩—回退—再崩"的死循环。

**Q1 优雅关闭**：收到 SIGTERM / SIGINT 只置位 `_stop`，当前任务跑完再退出，不打断在途调用，
也不丢中间状态（每条状态变更都已经落库）。轮询睡眠是 0.2 秒一段的可中断短睡，不会等满 5 秒。

**Q2 状态日志**：每次状态变更一行，字段固定，便于 grep 与事后对时间线：

```
task_state task=<id> status=running at=2026-11-22 09:00:00 elapsed=0.0 error=-
task_state task=<id> status=validating at=... elapsed=0.0 error=-
task_state task=<id> status=done at=... elapsed=3.2 error=-
```

## 五、三道校验关

### 5.1 答案自校验（V1）

| 科目 | 方法 A（优先） | 边界 |
|---|---|---|
| 数学 | 题干**恰好**含一个可解析算式时用 `Fraction` 验算 | 题干是"一个数的 3/4 是 12，求这个数"这种就落到方法 B；硬猜算式比不猜更危险 |
| 英语 | 只认"用所给词的适当形式填空"，用词形规则表判定 | 不规则词（`_IRREGULAR`）只认表内形式，否则 `goed` 会被"加 ed"这条规则放行 |
| 其余 | 一律方法 B | — |

方法 B 是让模型**不看原答案**重解一遍（`DeepSeekClient.solve`），两答案归一化后比对。
方法 A 通过直接放行；仅方法 B 通过记 `llm_only` 标记（`verify_flags` 里），
供事后比较"仅 LLM 校验的题正确率是否显著低于规则验算的题"。方法 A、B 都不可用时**不放行**。

### 5.2 难度初筛（V2）

阈值全部来自 `config/generation.yaml` 的 `validation.difficulty.*`，满足 `min_rules_passed`
（默认 2）条即通过：

| 难度 | 判据 |
|---|---|
| 易 | 题干 ≤ 50 字；步骤标记 ≤ 1 且无多小问；无干扰词；数字简单 |
| 中 | 50—150 字；2—3 个步骤标记（或 1 个 + 多小问）；有干扰词或易混词；数字不算简单 |
| 难 | ≥ 100 字或多小问；≥ 3 步（或 2 步 + 多小问）；有易混点或逆向；≥ 2 个数字且不简单 |

某一轮因"难度标注与题干不符"被拒的比例超过 `difficulty_fail_retry_ratio`（0.5）时，
**下一次重试的 prompt 追加一段难度锚点校正**（`prompt_builder.ANCHOR_FIX`）：要求先按字数与
步骤数定难度、再写题干。首轮不加这段——首轮就加等于预设模型一定会标错。

### 5.3 相似度去重（V3 / V4）

3-gram 字符 Jaccard，`≥ similarity_threshold`（0.7）判重复。比对对象四个：

1. 该学生在该节点下已做过的题（`exclude_question_ids`，落任务时冻结）；
2. 本次批次内已通过的题（边入库边进语料，一个批次里不会出现两道相似的）；
3. 该节点下全部预置题；
4. 该节点下**全部状态**的生成题（含 `suspended` 与 `rejected`）——跨学生（T6b），
   这是决策 C 的关键：挂起/下架不等于删除，题干还留在库里的意义就是别再有人造同一道。

对象 3、4 由 `store.node_corpus()` 一次取齐；对象 4 的查询走 `idx_generated_node_status`，
V4 要求的"不得全表扫描"由测试直接看 `EXPLAIN QUERY PLAN` 断言。

## 六、Prompt 与成本

- 模型 `deepseek-chat`，单次调用 `max_tokens=30000`（`api.max_tokens`）；
- prompt 输入上限 8000 token（`api.prompt_token_limit`），按 **已做题摘要 → 已有题摘要 → 主因线描述**
  的顺序截断（P2）；主因线最后动，因为它是"这道题为什么生成"的根；
- 注入的题干按 `prompt.stem_summary_chars`（50 字）截断，不把 150 字原题塞进去；
- 已做题摘要最多 15 条、已有题摘要最多 15 条（`prompt.max_*_summaries`）；
- token 估算用上界公式（CJK 1.5 token/字、其余 0.25 token/字符），确定性、不依赖分词器；
  连模板本身都放不下时抛 `PromptTooLong`，任务记 `prompt_too_long` 并降级——宁可失败，
  也不发一个必然被 API 拒绝的请求。

成本上限是硬约束：单学生单自然周 200 道，到达即 `budget_exceeded`，不自动放宽。
自然周固定周一 00:00 起（`store.week_start`），不放在配置里——换起点只会让"本周"没法对账。

## 七、可见性（S1 / S2）

`scripts/generation/session.py` 是学生端唯一出口，它按构造去信息，而不是"记得别带上"：

- 返回字段只有 `key / stem / type / options`（+ `status` / `message`）；
- `FORBIDDEN = ("source", "generated", "candidate", "review", "suspended")`，
  测试对**序列化后的 JSON**做断言（T8）；
- 生成任务未完成时先给已有的题（`partial`），页面显示通用 loading；一道都没有时返回
  `{"status": "preparing", "message": "该知识点练习准备中，请稍后再试"}`——固定话术，
  不暴露"正在生成"；
- 生成一旦落库，下一次调用自动带上新题，没有"补齐"这一步：会话不落表，每次都从
  「预置题 + 全局可用生成题 + 本次兜底复习题」重新推演。

对外只有两个路由（`server/app/api.py`，都在 `TV_POST_ROUTES` 里）：

```
POST /v1/elimination/start   {device_id, topic_id}          → {status, questions[, message]}
POST /v1/elimination/answer  {device_id, topic_id, key, chosen} → {correct}
```

## 八、事后监控与人工复核（决策 C 的补偿机制）

决策 C 是"校验通过即入正式题库、全局可用、不设抽检前置"。代价是错的题会先被孩子做到，
补偿手段只有这一条：等它被用够了，再从数据里把异常的挑出来。

- **频率**：每 6 小时一次（`monitor.interval_hours`），`--loop` 常驻或 `--once` 单跑；
- **门槛**：`usage_count ≥ min_usage`（10）才判。一道题被两个人做对不能说明什么；
- **两端都算异常**：正确率 < 0.10，或 > 0.95。太易的题会占掉消除短窗的名额，一样该下架；
- **幂等**（R3）：`UPDATE ... WHERE status='active' AND suspended_at IS NULL`，
  两次扫描只有一次改到，复核队列里不会出现两条；
- **不可逆**（R2）：`rejected` 之后再想恢复直接报错，不是靠调用方自觉；
- **不阻塞**（R1）：扫描只改 `status`，不参与作答链路。

正确率不是实时累加的（R4）：作答只往 `generation_attempt` 写一行，`usage_count` /
`correct_count` / `correct_rate` 由 `monitor.refresh_counters()` 在每次扫描前从账本重算一遍。

复核流程：

```bash
python -m scripts.generation.review_cli --list              # 队列
python -m scripts.generation.review_cli --show gen-01J...    # 全文 + 最近 10 条作答
python -m scripts.generation.review_cli --pass gen-01J...    # 题目无误 → active
python -m scripts.generation.review_cli --reject gen-01J...  # 题目有误 → rejected（永久）
```

## 九、配置说明

所有阈值都在 `config/generation.yaml`，改这里不改代码。加载器 `scripts/generation/config.py`
只支持本项目用到的 YAML 子集：两层映射、标量、行内注释；写列表或锚点会直接报错，而不是猜
（服务器 `.venv` 里没有 PyYAML，而 `server/requirements.txt` 要求依赖表短）。

| 键 | 默认 | 调大的后果 | 调小的后果 |
|---|---|---|---|
| `api.max_tokens` | 30000 | 单次更贵，容易撞输出上限 | 一次生成不出 5 道题，重试变多 |
| `api.prompt_token_limit` | 8000 | prompt 更长、更准，但更贵 | 主因线描述先被截断，题目容易跑偏 |
| `api.timeout_seconds` | 90 | 慢连接不失败，但任务时限 120 秒会先到 | 正常请求也可能被判超时 |
| `queue.task_timeout_seconds` | 120 | 单任务占住 Worker 更久 | 三次重试跑不完就降级 |
| `queue.running_stale_seconds` | 300 | 崩溃的任务回退更慢 | 正常的长任务会被误回退 |
| `queue.max_attempts` | 3 | 违反 V5 的成本上限 | 更容易降级到复习题 |
| `budget.weekly_question_limit` | 200 | 花钱更多 | 提前降级 |
| `validation.similarity_threshold` | 0.7 | 放过更多近似的题 | 正常题被误判重复 |
| `validation.min_rules_passed` | 2 | 难度初筛更严，重试变多 | 难度标注形同虚设 |
| `validation.difficulty.*` | 50/50/150/100 | — | — |
| `validation.difficulty_fail_retry_ratio` | 0.5 | 很少触发锚点校正 | 一动就加校正段落 |
| `monitor.min_usage` | 10 | 坏题流通更久 | 少量样本就判异常，误伤正常题 |
| `monitor.low/high_correct_rate` | 0.10 / 0.95 | 更少题进复核 | 复核队列变长 |
| `prompt.stem_summary_chars` | 50 | prompt 更长 | 摘要太短，模型看不出"别撞哪道题" |
| `prompt.max_exclude_summaries` | 15 | 挤掉别的段落 | 重复率高 |

## 十、运维手册

### 10.1 启动

```bash
# Worker（常驻）
.venv/bin/python -m scripts.generation.worker
.venv/bin/python -m scripts.generation.worker --once     # 只跑一轮，调试用

# 监控（单跑 / 常驻）
.venv/bin/python -m scripts.generation.monitor
.venv/bin/python -m scripts.generation.monitor --loop
```

两个进程都需要 `DEEPSEEK_API_KEY`（Worker 需要，监控不需要）。密钥只从环境变量读，不落盘。
systemd unit 参考 `wrong-quiz-generation-worker.service`（见 10.6），**本轮未安装到生产**。

### 10.2 查任务状态

```sql
-- 队列里有什么
SELECT task_id, student_id, diagnostic_node_id, status, attempt, created_at, error
FROM generation_task WHERE status IN ('pending','running') ORDER BY created_at;

-- 某个学生本周生成了多少道（预算口径）
SELECT COUNT(*) FROM generated_question g JOIN generation_task t ON t.task_id = g.task_id
WHERE t.student_id = ? AND g.created_at >= ?;

-- 最近失败的任务与原因
SELECT task_id, diagnostic_node_id, error, finished_at
FROM generation_task WHERE status = 'failed' ORDER BY finished_at DESC LIMIT 20;

-- 复核队列
SELECT question_id, usage_count, correct_rate, suspended_at
FROM generated_question WHERE status = 'suspended' ORDER BY suspended_at;
```

### 10.3 处理 failed 任务

`error` 字段是分号分隔的原因串，按 `;` 拆开看。注意 `status='done'` 的任务也可能带 `error`——
那是被拒题目的原因记录（"5 道里 2 道是 duplicate"），不影响任务成功。

| 原因 | 含义 | 处理 |
|---|---|---|
| `answer_conflict` | 方法 A/B 判答案不对 | 正常现象。同一节点连续多次都是它，看是不是该节点的题本来就难验算 |
| `difficulty_mismatch` | 难度标注与题干特征不符 | 正常现象。整轮都这样会自动加锚点校正；长期偏高则调 `validation.difficulty.*` |
| `duplicate` | 与已有题相似度 ≥ 0.7 | 说明池子已经被覆盖，可以检查是不是把阈值调得太松 |
| `api_timeout` / `http_5xx` | 网络或上游 | 可重试的错误 Worker 自己会重试，到 3 次为止 |
| `missing_api_key` | 没配密钥 | 配 `DEEPSEEK_API_KEY` 再启 Worker |
| `prompt_too_long` | 8000 token 也装不下 | 调小 `prompt.max_*_summaries` 或 `stem_summary_chars` |
| `timeout` | 任务总时限 120 秒到 | 上游慢，或 `max_attempts` 太大 |

failed 之后不需要人工重跑：任务已经释放 `active_key`，该学生下次判分时会重新触发。
想立刻补一轮，直接手工插一条 pending 任务（`active_key` 必须为空）。

### 10.4 执行人工复核

见第八节的四条命令。判定标准：`--show` 看题干、答案、解析、最近 10 条作答——如果作答记录里
明明是正确答案却被判错，就是题有问题，`--reject`；如果错的人都错在同一个地方而题干确实有
歧义，也是 `--reject`；如果错的五花八门、答案本身没错，是学生群体特殊，`--pass`。

### 10.5 调监控阈值

改 `config/generation.yaml` 的 `monitor.*` 后重启监控进程即可，不需要迁移。
注意 `min_usage` 是硬门槛：一次扫不到就永远不会扫到，所以**调大**比调小安全。

### 10.6 systemd unit 参考（未安装）

```ini
[Unit]
Description=wrong-quiz generation worker
After=network-online.target mysql.service
[Service]
WorkingDirectory=/opt/wrong-quiz
EnvironmentFile=/opt/wrong-quiz/deploy/generation.env   # DEEPSEEK_API_KEY=...
ExecStart=/opt/wrong-quiz/.venv/bin/python -m scripts.generation.worker
Restart=always
KillSignal=SIGTERM
TimeoutStopSec=180
[Install]
WantedBy=multi-user.target
```

`TimeoutStopSec` 要大于 `queue.task_timeout_seconds`，否则优雅关闭会被 systemd 强杀。

### 10.7 别用 `pgrep -f` 找进程（踩过一次）

`pgrep -f "server.app.api"` 会把**生产进程**一起匹配进来——临时实例和生产实例是同一条命令行。
2026-11-26 夜给 smoke 收尾时就这么把生产主进程 SIGTERM 掉了：`Restart=on-failure` 对退出码 0 不
重启，服务停在 `inactive`，直到下一次 `systemctl is-active` 才发现，`systemctl start wrong-quiz`
才拉回来。停机窗口约两分钟（00:32–00:34），期间 `8443 / 9443 / 8100` 全部不通。

临时实例要定位进程，用父进程反查：

```bash
runuser -u wrongquiz -- ... & RUNUSER=$!
PID=$(pgrep -P $RUNUSER | head -1)     # 只认 runuser 的直接子进程
kill -TERM $PID
```

## 十一、数据库

三张表，与既有 `gen_task` **不合并**：那张表是为模板生成留的（`route ENUM('template')` 是防合流的
CHECK），语义、状态机、复核流程都不一样。

| 表 | 作用 | 关键约束 |
|---|---|---|
| `generation_task` | 队列本身 | `active_key UNIQUE`（G1 的最后一道锁，终态置 NULL 释放） |
| `generated_question` | 全局题库 | `source CHECK (source='generated')`——兜底复习题只进会话，进不了这张表；`idx_generated_node_status` 服务于 V4 |
| `generation_attempt` | 生成题的作答账本 | 不复用 `quiz_answer`：后者的外键指向 `question.id`（自增整数），生成题只有字符串 id |

迁移：

```bash
mysql quiz < server/db/migrate-2026-11-22-generation.sql    # 全是 CREATE TABLE IF NOT EXISTS
```

**本轮未在生产执行**。上线前必须先跑这条迁移，否则 `trigger` 会抛异常（被吞掉，功能静默失效）。

## 十二、调用层与生产适配

这一节回答"为什么代码长这样"，也是上线前逐条打勾的清单。

### 12.1 只有一个传输层

`scripts/generation/deepseek.py` 一度自己实现过 HTTP、重试和并发。写完才发现
`server/app/llm/client.py` 已经按同一份部署规范写好了：`http.client`（连接 10 秒、读 60 秒分开）、
退避 1s → 2s → 4s 加 30% 抖动、401/402/400/422 不重试、并发 8、日志只记事件名。两套并存的结果
一定是其中一套先腐坏，而腐坏的那套通常没人看。

现在分工是死的：

| 关注点 | 落点 | 生成管道做什么 |
|---|---|---|
| 密钥 | `credentials.load_api_key()` / `llm.require_key()` | 进程入口调用一次，缺失 exit 78 |
| 超时 | `llm.CONNECT_TIMEOUT=10` / `TOTAL_TIMEOUT=60` | 只把 `api.timeout_seconds` 传进去 |
| 重试与退避 | `llm.RETRY_DELAYS=(1,2,4)` + 30% 抖动 | 不做，只用 `retryable` 决定降级 |
| 并发上限 | `llm.DEFAULT_CONCURRENCY=8`（`DEEPSEEK_CONCURRENCY` 可覆盖） | 不做 |
| 日志 | `llm.event()`：`level= event=` 加数字字段 | 不做 |
| 模型名 | `config/generation.yaml` → `chat(model_name=)` | 传配置值 |
| 内容校验 | 本仓库 `scripts/generation/validator.py` | 三道关 |

`DeepSeekClient` 现在只做三件事：翻译配置、把 `LLMError` 换成 `ApiError`（Worker 只认识
`.code` / `.retryable`）、拼方法 B 的 prompt。

### 12.2 密钥的唯一路径

```
/etc/tvault/wrong-quiz-pass.env  (0400 root:root)
  → systemd LoadCredential
  → /run/credentials/wrong-quiz.service/pass.env
  → /usr/local/bin/tvault-run.sh 解密并注入
  → 进程环境变量 DEEPSEEK_API_KEY
  → credentials.load_api_key()
```

- 不落盘、不进配置文件、不进命令行（`ps` 可见）、不缓存。
- 缺失时 `exit(78)`（EX_CONFIG），stderr 只有一句 `FATAL: DEEPSEEK_API_KEY 未注入，请检查 tvault 凭证`。
- 日志里连"长度/前缀"都不出现；`test_transport_logs_never_contain_the_key` 用真实值扫全文。

### 12.3 `thinking` 必须显式关

V4.1 在部分通道默认开启思考。不传 `thinking` 字段不等于关闭它——那只是"用服务端默认"。
生成 5 道题的 JSON 一旦被 `reasoning_content` 占满 `max_tokens`，返回就是半截 JSON，
`parse_items` 直接 0 道，任务白跑一次还花了钱。

所以 `chat(thinking=False)` 会显式发 `{"type": "disabled"}`。`thinking=None` 是留给"确实要默认值"
的逃生口，不是默认值。

### 12.4 重试不叠加

传输层最多 4 次 HTTP（初次 + 3 次重试），耗尽后抛 `retryable=False`。Worker 看到 `False` 直接
降级，不再 `continue`。若两层都重试，最坏是 3 × 4 = 12 次请求，钱和延迟都翻四倍。

| 状态 | 传输层 | Worker |
|---|---|---|
| 429 / 500 / 502 / 503 / 504 | 退避重试，最多 3 次 | 收到 `retryable=False`，降级 |
| 网络超时 | 同上 | 同上 |
| 401 | 不重试，标 degraded | 降级 |
| 402 | 不重试，ERROR + 余额告警 | 降级 |
| 400 / 422 | 不重试，记 `bad_request` | 降级 |

### 12.5 生产部署清单（云端 + 瘦客户端）

拓扑固定：服务端与家长 H5 在 ECS，电视只是答题前端。因此——

- **Worker 是独立 systemd unit，不塞进 `wrong-quiz.service`**：它崩了不能影响答题；答题服务重启
  也不该打断一个正在生成的批次。
- **`/opt/wrong-quiz` 对服务只读**：Worker 不写日志文件、不写 SQLite、不用 `/tmp` 暂存。日志全走
  stderr，由 journald 收走。
- **三样最容易漏的东西**：`scripts/`、`config/`、`knowledge-eval/data/`。生产目录下原本没有前两个，
  只 rsync `server/` 会让 Worker 启动即 `ImportError`，导入器会导 0 题。
- **密钥不要写进 unit**：`EnvironmentFile` 只放 `QUIZ_DSN` 之类；`DEEPSEEK_API_KEY` 由
  `tvault-run.sh` 注入。在 unit 里写 `Environment=DEEPSEEK_API_KEY=...` 等于把密钥写进
  `/etc/systemd/system/`，一 `systemctl cat` 就泄露。

真件是 `deploy/systemd/wrong-quiz-worker.service`，部署时 `scp` 到
`/etc/systemd/system/`。**三处与"照抄主服务"不同的地方，少一处就起不来**：

```ini
[Service]
User=wrongquiz
Group=tvault
WorkingDirectory=/opt/wrong-quiz
EnvironmentFile=-/opt/wrong-quiz/deploy.env
Environment=TVAULT_DIR=/var/lib/tvault/wrong-quiz
LoadCredential=pass.env:/etc/tvault/wrong-quiz-pass.env
ExecStart=/usr/local/bin/tvault-run.sh wrong-quiz /opt/wrong-quiz/.venv/bin/python -m scripts.generation.worker
ReadWritePaths=/opt/wrong-quiz /var/lib/tvault/wrong-quiz
```

| 少了它 | 症状 |
|---|---|
| 用 `/usr/bin/python3` 而不是 `.venv/bin/python` | `FATAL: 数据库连接失败（ModuleNotFoundError）`——系统 python 没有 pymysql |
| 不走 `tvault-run.sh` + `LoadCredential` | `SystemExit(78)`，stderr 只有一句「DEEPSEEK_API_KEY 未注入」 |
| `ReadWritePaths` 漏 `/var/lib/tvault/wrong-quiz` | `vault not found ...: read-only file system`（TinyVault 每次启动要 chmod 加固该目录） |

2026-11-27 第一次部署时前两条都踩了：先报 ModuleNotFoundError，改了解释器仍报，实因是
`ExecStart` 已经换了但 `daemon-reload` 前的旧单元还在跑；`systemctl restart` 一次后正常。
排查顺序：`systemctl show -p ExecStart` 看实际命令行，再 `systemd-run` 在同样沙箱里跑
`python -c "import pymysql"` 对照，不要靠猜。

**停止语义**：SIGTERM 只置位，让在途请求跑完。若超过 30 秒被 SIGKILL，任务留在 `running`，
由 `queue.running_stale_seconds=300` 回收、`queue.max_reclaim=1` 限制次数——不会无限重跑。

监控是**另一对** unit（`deploy/systemd/wrong-quiz-monitor.{service,timer}`），不与 Worker 共用：

- `Type=oneshot` + `OnCalendar=*-*-* 00,06,12,18:10`（避开 03:15 备份），`Persistent=true`；
- **不走 tvault**：扫描只读库、只改 `status`，不需要 `DEEPSEEK_API_KEY`；
- **不需要 `ReadWritePaths`**：一行文件都不写，`ProtectSystem=strict` 下只读 `/opt` 就够；
- 正常 200 ms 结束，`TimeoutStartSec=120`，卡住即判失败等下一轮。

复核队列的入口是 `/opt/wrong-quiz/bin/review`（`deploy/bin/review`），不是裸 `python -m`：

```bash
/opt/wrong-quiz/bin/review --list
/opt/wrong-quiz/bin/review --show gen-01J...
/opt/wrong-quiz/bin/review --pass gen-01J...
/opt/wrong-quiz/bin/review --reject gen-01J...
```

**为什么包一层**：`review_cli` 要 `QUIZ_DSN`（`auth_socket`，uid 必须是 `wrongquiz`），而 `deploy.env`
只有服务账号读得到。root 直接跑会落到 `sqlite::memory:`，于是打印「复核队列为空」——看起来像没有待办，
实际是连错了库。这个假空队列比报错更危险。

### 12.6 依赖

不新增。HTTP 走标准库；`server/requirements.txt` 仍然只有 `pymysql` 与 `sympy`。
1.6 GB 的机器上，每多一个常驻依赖都是风险。

### 12.7 如实说明的差距

- `http.client` 做到了连接 10 秒、读取 60 秒分离；**没有**实现"总时长硬上限"——一次慢速滴流的
  响应仍可能超过 60 秒。
- ~~没有 `DEEPSEEK_API_KEY`~~ → 2026-11-26 夜已在生产服务器真调 6 次，见 §14。

### 12.8 上线前的唯一人工验收

**服务器上不需要任何人交出密钥。** 密钥在 tvault 里，用服务自己的凭证目录跑就行：

```bash
cd /opt/wrong-quiz                                  # 代码要在，scripts/ 与 config/ 是必漏项
runuser -u wrongquiz -- env \
  CREDENTIALS_DIRECTORY=/run/credentials/wrong-quiz.service \
  TVAULT_DIR=/var/lib/tvault/wrong-quiz \
  /usr/local/bin/tvault-run.sh wrong-quiz \
  /opt/wrong-quiz/.venv/bin/python -m scripts.generation.smoke --verify
```

`--verify` 会逐题跑第一关（多花 5 次短请求，约 1 分钱），把"这道题能不能进库"直接告诉你。
`smoke` 打印耗时、`usage`、`finish_reason`、难度分布、逐题答案、批内最高相似度。**五道题的答案
自己算一遍**；错一道，这条管道就不该上线。

生产服务自己的健康检查已经能回答"密钥在不在"，不用调 API：

```bash
curl -s http://127.0.0.1:8100/healthz
# {"status": "ok", "model": "deepseek-flash", "key_present": true, "uptime_s": 493}
```

## 十三、已知限制（如实）

1. ~~没有真实调用过 DeepSeek~~ → 已真调 6 次（§14），最后一轮 5 道全过、答案人工复核全对。
   难度分布每次都精确对上。仍然只是**一个节点、六个样本**，不能代表语文/英语。
2. **方法 A 覆盖有限**：数学只认题干里恰好一个算式，英语只认"用所给词适当形式填空"，
   其余全靠方法 B。等于说大部分题的答案正确性依赖模型自己给自己判卷，`llm_only` 标记就是给
   这件事留的账。
3. **会话不落表**：每次调用重新推演，"本次会话"的边界只有 (学生, 节点)。同一节点隔几天再来
   仍是同一批题（已答过的不再出现）。对 5 道题的短窗来说这个近似够用。
4. **兜底复习题存在任务行里**（`generation_task.fallback_questions`），不是独立表。好处是不用
   第四张表，代价是只保留最近一次失败任务的那批题。
5. **单 Worker**。多 Worker 时认领靠带条件的 UPDATE 仍然安全，但没有做过压测。
6. **`stem_len` 不更新**：生成题的 `stem` 长度没有单独列，难度初筛实时算，不影响判断。

## 十四、真调校准（2026-11-26）

验证方式：代码解包到 `/opt/wrong-quiz/local/smoke`（临时目录，跑完已删），密钥由 `tvault-run.sh`
注入，不写库、不碰生产进程。共 6 次调用，`deepseek-flash`、`thinking=off`、3 秒上下、每次约
1200 token。

**mock 全绿、真调第一轮只有 1/5 通过**，下面 6 条是 mock 永远抓不到的：

| 现象 | 修法 | 落点 |
|---|---|---|
| 题干出现 `\frac{3}{8}` | 入库前 `plain_math()` 转成 `3/8`；翻不掉的 `\alpha` 判 `latex_residue` | `validator.py` / `worker._clean` |
| 选择题 4/5 判冲突 | 题目答案存选项原文、方法 B 只回 `A` → `align_answer()` 两个方向对齐 | `validator.py` |
| 判断题 `√` vs `正确` | `canonical_answer()` 归一；判断题入库统一存 `正确/错误`，别的写法判 `bad_judge_answer` | `validator.py` / `worker._clean` |
| `3/8` 被当成 3÷8 验算 | `_expressions()`：除号两侧紧贴数字不算算式 | `validator.py` |
| `8/3` vs `24/9` 判冲突 | `answer_matches()` 追加数值比较（`Fraction`，`1.5` 也认） | `validator.py` / `session._grade_generated` |
| 两空题 `20/7；大` | 答案含分号或题干两个 `____` → `multi_blank_answer`；prompt 第 6 条写死"每题一个作答位置" | `worker._clean` / `prompt_builder` |

改完之后最后一轮 5/5 通过，五道题的答案人工复核全对。`llm_only` 比例 4/5（方法 A 只覆盖单算式
填空），与设计预期一致。

**还没校准的三科**：这次只打了数学 `math-6up-d01` 一个节点。语文的"口语交际/习作"类节点、英语的
语法填空能不能出成机器可判的题，没有真调过——上线后按科目各跑一次 `smoke --config` 指向对应
样例再定。

---

## 十五、批量口径与题干长度（2026-11-26 定）

### 15.1 一次要几道：按档算缺口，不是按总数

`_quota(gap, need_total, batch_max, surplus)`：

| 情形 | 要什么 |
|---|---|
| 全新节点（0 道） | 4 中 3 难 3 易 = 10 道（多要一倍作余量，2:2:1 分给难/中/易） |
| 池子 2 道易、缺 2 中 1 难 | 第二轮只要 3 道（余量只在第一轮给，重试只补缺的） |
| 池子 7 道但**一道难都没有** | 只要 1 道难（按档算缺口；按总数算会得 0，prompt 写成「生成 0 道题」） |

第三条是 2026-11-26 演练里连撞三次的坑：模型老老实实回了 `{"questions": []}`，任务三次重试
全空后 failed。缺口必须**按难度档**算，`need_total - gap.total` 那个写法会把已补的中档重复
算一遍，还会在总数超标时得出 0。

### 15.2 题干长度：三个数字必须互相忍得住

| 配置 | 值 | 依据 |
|---|---|---|
| `prompt.stem_suggest_chars` | 120 | 题库 1917 道实测中位 83、p90 137、p95 153 |
| `prompt.stem_max_chars` | 150 | 电视端 15.5px 字号、960×540dp，再长就挤占选项区；超出判 `stem_too_long` |
| `validation.difficulty.hard_min_stem` | 100 | 「难」档初筛下限 |

**建议值不能低于难档下限**：第一版把建议写成 100，模型写的「难」题都在 90 字上下，被初筛
一条条打回，三次重试凑不出 1 道难档。现在 120 落在 100–150 中间。

prompt 里每一档都写明字数范围（`题干 50—150 字` / `100—150 字` / `50 字以内`），数字由
`validation.difficulty` 现取，改配置时 prompt 跟着动，不会出现"配置改了、提示词还写着旧数"。

### 15.3 `max_tokens` 是"最多说多少"，不是配额

一批 10 道：题干 ≤150 字、4 个选项、解析 ≤50 字，约 400–480 token/题，加 JSON 外壳
4500–4800。所以 `api.max_tokens: 5000`。调大不多花钱（按实际输出计费），调小会把 JSON 截成
半截、一道都解析不出来。

---

## 十六、MySQL 空库全链路演练（R1，2026-11-26）

本地测试一直跑 SQLite，而生产是 MySQL 8。`?` 占位符、JSON 列、`CHECK`、保留字——这几样
一次都没在真库上验过。R1 就是补这一刀，全程只碰 `quiz_acceptance`。

### 16.1 做过的步骤

```bash
# 1. 只读导出生产结构（mysqldump --no-data），导进空库
mysqldump -uroot --no-data --skip-comments --skip-add-drop-table quiz > /tmp/quiz_structure_before.sql
mysql -uroot -e "CREATE DATABASE quiz_acceptance CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
mysql -uroot quiz_acceptance < /tmp/quiz_structure_before.sql        # 28 表 / weakness 13 列，与生产一致

# 2. 按生产升级路径跑两个迁移（不是直接灌 schema.sql）
mysql -uroot quiz_acceptance < server/db/migrate-2026-11-21-weakness-state.sql
mysql -uroot quiz_acceptance < server/db/migrate-2026-11-22-generation.sql
python knowledge-eval/scripts/check_db_parity.py                     # 31 表 / 328 列 ok

# 3. 导入课程与题库，再验内容规则
python -m server.tools.import_curriculum                             # 28 unit / 67 topic
python -m server.tools.import_questions                              # 1917 题 / 6046 选项 / 390 答案
python knowledge-eval/scripts/check_db_parity.py --content           # ok

# 4. 触发 → Worker（真调）→ 监控 → 复核 → 会话，一个脚本走完
runuser -u wrongquiz -- env CREDENTIALS_DIRECTORY=/run/credentials/wrong-quiz.service \
  TVAULT_DIR=/var/lib/tvault/wrong-quiz /usr/local/bin/tvault-run.sh wrong-quiz \
  /opt/wrong-quiz/.venv/bin/python -m scripts.generation.r1_smoke \
  --dsn "mysql://wrongquiz@localhost/quiz_acceptance?unix_socket=/run/mysqld/mysqld.sock"

# 5. 另开一个空库灌 schema.sql，跑 256 条验收
runuser -u wrongquiz -- python -u -m server.tools.acceptance --dsn mysql://.../quiz_accept_r1
```

结果：`check_db_parity` 31 表 / 328 列 ok、内容规则 ok；演练脚本十步全过（生成 6 道、任务
`done`、G0 跨学生可见、S1 无泄漏、监控挂起幂等、复核 passed/rejected、周预算计数）；
**MySQL 上验收 256/256**。生产 `quiz` 全程未变：28 表 / weakness 13 列 / 1917 题 / 服务 active。

### 16.2 只有 MySQL 才暴露的六个问题

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | `pymysql ... 1064` 语法错，报在 `q.code AS key` 附近 | `KEY` 是 MySQL 8 保留字；SQLite 允许裸用 | 7 处别名改成 `` AS `key` ``（SQLite 也认反引号） |
| 2 | `options` 打印出来是 56/44/58（字符串长度） | MySQL 的 JSON 列经 pymysql 回来是 `str`，不是 list | 读侧一律走 `store.loads()`；演练脚本也照此断言 |
| 3 | prompt 写「生成 **0** 道题」，模型回 `{"questions": []}`，三次重试全空 | 缺口按总数算，池子 7 道但缺难档时剩余量算成 0 | `_quota()` 改成按难度档算缺口（§15.1） |
| 4 | 模型回 `{"type": "json_object", "content": []}`，一道都解析不出 | 接口开着 `json_object`，prompt 却要"裸数组"，模型两头为难 | 输出规范改成 `{"questions": [...]}`；`parse_items` 三种形状都认，空批记 `empty_batch` |
| 5 | 「难」档连续被 `difficulty_mismatch` 打回 | 建议字数 100 = 难档下限 100，模型写的难题 90 字上下 | 建议改 120，且每档字数范围直接写进 prompt（§15.2） |
| 6 | 复核 passed 之后，下一次扫描又把它挂起，永远出不了队列 | 统计口径只看历史正确率，人工决定被 6 小时后的扫描覆盖 | `refresh_counters` 只数 `reviewed_at` 之后的作答（§16.3） |

第 2 条不是 bug 而是提醒：**任何直接 `db.query` 的脚本都得自己 `loads`**，`store` 里的查询
函数已经做了，绕过它们就会拿到字符串。

### 16.3 复核不能被下一次扫描推翻

`refresh_counters` 的计数范围加了 `answered_at > reviewed_at`：人工判过 passed，统计时钟从
那一刻重新开始，旧证据留在 `generation_attempt` 账本里但不参与"是否异常"。

没有这条，6 小时一次的扫描会把刚放行的题重新挂起——演练里就是这样，复核队列永远是同一道题。
放了之后新证据照样算数（再错 10 次还会挂起），复核不是一次性豁免。

---

## 十七、电视端联调（R5，2026-11-28）

第一次把 `/v1/elimination/*` 接到小米电视（MiTV_MFTP0，Android 9）上真机跑通：锁屏 → 一组五题
（4/5 通过，+30 分钟）→ 结果页三颗按钮 → 抽查五题 → 结束页 → 回成绩。真机抓到 3 个 mock 和单测
都碰不到的问题，前两个已修并上线。

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 抽查里**每一道选择题都判错** | `session._grade_preset` 只比 `answer_norm` + `question_answer`；而选择题的正确答案在 `question_option.is_correct=1`，`answer_norm` 常年是 NULL（`question.id=127` 就是），电视端送来的是字母 `B` | `_grade_preset` 补一条 `question_option` 查询，字母与原文都收；口径对齐 `grade._accepted_answers` |
| 2 | 抽查页打开 4 秒后自己退回锁屏 | `startDrill()` 没刷新 `touchedAt`，抽查页继承了上一组最后一次作答的三分钟闲置截止时间；在结果页停留超过 3 分钟必现 | `startDrill()` 开头 `touch()`；回归检查：结果页停 3.5 分钟再进抽查，页面稳定 |
| 3 | 结束页按钮写「回到锁屏」，按下去却回到结果页 | 复用了结果页的 `parental_quiz_back` | 新增 `parental_quiz_drill_back`（五语「回到成绩」），按钮与行为一致 |

**第 1 条值得记住**：会话这一层是"另写一条判分路径"的典型受害者——生成题在
`_grade_generated` 里自己对齐了字母与原文，预置题却直接调了旧的比对函数。两处判分口径必须由
一个地方定义，`grade.py` 已经有一份，`session.py` 该复用它而不是重写。

**真机验证清单**（电视在线、`adb connect <ip>:5555`）：

1. `am broadcast -a app.orchard.tv.CONFIG -n app.orchard.tv/.guard.ConfigReceiver --ez parental_state true`
   先存一份状态字符串，收尾时用 `--es parental_restore '<原串>'` 还原。
2. `--ei parental_watch_min 60` 计满一次休息，`--es parental_limits '{"daily":1}'` 让锁屏出「做题，换 30 分钟」
   （`quizOffered` 要求 `dailyBudgetMs > 0`，`daily:0` 时这一项根本不画）。
3. 答完一组：**未通过**时三颗「回到锁屏 / 看看错题（n）/ 再练一组」各 166dp 不换行；
   **通过**时只有「继续观看」和（有错题时的）「看看错题（n）」——再练一组是给没过的那一组的。
4. 抽查页：选项按下后**要等一次往返**才变色（答案只在服务端）；无「做题换时长」标签、无「这题没学过」。
5. 返回键回结果页；结束页「回到成绩」回结果页，「继续观看」仍在。
6. 收尾：`--es parental_limits '{"daily":0,"session":60,"interval":20}'` + `--ez parental_reset true`。

`uiautomator dump` 在答题页会偶发 `ERROR: could not get idle state`（倒计时每秒重绘）；先
`rm -f /sdcard/ui.xml` 再 dump，失败就退回 `screencap` + 看图，不要拿上一次的 xml 当新结果。
