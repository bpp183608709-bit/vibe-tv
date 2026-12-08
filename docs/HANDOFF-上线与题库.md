# 交接：上线收尾与题库建设

> **用途**：新建一个对话接着做时，让新会话用最少的上下文接上现状。
> **用法**：把文末「交接提示词」里对应那一段（M3 题库 / 运维收尾 / M2 补齐）整段复制到新对话，其余内容由新会话自己读文件获得。
> **本文件是协作状态，不是规格。** 计划在 `docs/PLAN-上线与题库.md`，规则在 `docs/RULES.md`，接口在 `docs/QUIZ.md` / `docs/PARENTAL.md`，账号体系在 `docs/ACCOUNT.md`，决策在 `docs/待定事项-做题换时长.md`。
> 写于 2026-11-18 00:40，依据是 `git log` 到 `6563d87`、本地验收 **225/225**。

---

## 0. 三十秒现状

| 项 | 值 |
|---|---|
| 仓库 | 本地 `/Volumes/个人/code/aerial-tv-main`，远端 `github.com/bpp183608709-bit/vibe-tv`，分支 `main` |
| 同步状态 | 与远端 `main` 同步（2026-11-19 推送至 `896bf43`） |
| 服务器 | 阿里云 ECS，Ubuntu 22.04，`47.95.198.148`，root 用 `~/.ssh/misty_deploy` 登录 |
| 服务 | systemd `wrong-quiz.service`（答题/H5）+ `wrong-quiz-worker.service`（生题队列），`/opt/wrong-quiz`，一进程三监听：**443 家长页（`tvparent.vibedemo.cn`）/ 9443 电视 / 8100 loopback**，没有 nginx |
| 数据库 | MySQL 8 `quiz`（生产，**31 表**）、`quiz_acceptance`（验收库，每次重建）、`quiz_restore`（恢复演练） |
| 证书 | 家长页用 Let's Encrypt **域名证书** `tvparent.vibedemo.cn`，**2027-02-17 06:58 GMT 到期**，`cert-hook.sh` 自动搬运；9443 用自签 CA，手机必弹警告，那是给电视钉的。旧 IP 证书已于 2026-11-19 `certbot delete` |
| 电视 | TCL `Aerial TV`，APK `versionCode=91`，已绑账号，做题→签票→兑换 30 分钟在公网跑通 |
| 验收 | 本地 SQLite **256/256**、`pytest` **277 passed / 1 skipped**；MySQL 空库跑法见 §4 |
| 卡在哪 | 无阻断项。R2/R3 已于 2026-11-27 发布（§6.2），R4 监控 timer + 复核队列同日上线（§6.3），R5 电视端真机验过（§6.4），三处观感修正进 1.74（§6.5）；剩余 R6 数据运营 |

---

## 1. 线上环境事实（都已在机器上验证过）

```
/opt/wrong-quiz/                 应用目录（属主 wrongquiz:tvault，750）
  bin/app                        systemd 的 ExecStart，读 QUIZ_* 环境变量
  bin/cert-hook.sh               把 LE 证书搬到 tls/h5.pem(644)/h5.key(600) 后 restart
  bin/backup.sh                  mysqldump | gzip，保留 7 天
  bin/healthcheck.sh             探活 + 题库行数 + 备份新鲜度
  tls/h5.pem, tls/h5.key         家长页证书（当前是 LE 那张）
  tls/tv-ca.pem 等               电视自签 CA，换它就要重装 APK
  deploy.env                     QUIZ_DSN / QUIZ_TICKET_KEY 等（不进仓库）
/etc/tvault/wrong-quiz-pass.env  主密码，0400 root
/var/backups/wrong-quiz/         文件备份 + 源码快照 code-<时间戳>/
/var/log/wrong-quiz*.log         服务、备份、探活日志
```

常用命令（在服务器上）：

```sh
systemctl status wrong-quiz --no-pager
journalctl -u wrong-quiz -n 80 --no-pager
curl -sk https://127.0.0.1:443/v1/auth/me -o /dev/null -w '%{http_code}\n'    # 401 = 活着（回退到 8443 时改端口）
sh /opt/wrong-quiz/bin/healthcheck.sh; echo $?
```

定时任务（`crontab -l`）：

```
15 3 * * *  /opt/wrong-quiz/bin/backup.sh      >> /var/log/wrong-quiz-backup.log
*/10 * * * * /opt/wrong-quiz/bin/healthcheck.sh
```

**证书续期**由 snap 的 `snap.certbot.renew.timer` 负责（每天 07:06 CST 跑）。签发命令当时用的是
`certbot certonly --standalone --ip-address 47.95.198.148 --preferred-profile shortlived`，续期配置在
`/etc/letsencrypt/renewal/47.95.198.148.conf`。

---

## 2. 最近这 12 个提交做了什么（倒序）

| 提交 | 内容 |
|---|---|
| `6563d87` | 换密保时显示「现在的问题」原文（本轮最后一个功能改动，已上线） |
| `dd9be98` / `952b256` | S2 清单第 13 步补规则、重出设置页截图 |
| `ec0a3a9` | 换密保必须先答对旧答案；补长度规则 UI；验收 217→223 |
| `9487352` | S2 手机真机验收清单（16 步） |
| `10038a3` | 安全头 4 条 + 静态 ETag（CSP、nosniff、Referrer-Policy、HSTS） |
| `640dfd5` | 文档：手机家长页只能走 8443 |
| `4b073b9` | `versionCode` 90→91 |
| `6bd71eb` | TLS 握手加 5 秒上限，半开连接不再钉死监听 |
| `2916643` | 家长页换 LE IP 证书，电视端证书不动 |
| `cf9b073` | M1 完成记录 |
| `5155d54` | 当贝安装通道失效，改走多屏互动 |

**已验证跑通的链路**：电视出题 → 作答 → 判分 → `quiz_session` submitted/score=5 → `ticket` 签发 →
电视本地验签兑换 → `dailyBudget 60000→1860000`。`ticket.redeemed_at` 为 NULL 是设计（电视不回执）。

---

## 3. 代码地图与四个坑

| 位置 | 职责 | 坑 |
|---|---|---|
| `server/app/api.py` | HTTP 路由、TLS 两个监听、静态文件 | ① 自定义 TLS 必须在 accept 之后 `settimeout` 再 `wrap_socket`，**不能把 `server.socket` 包一层**，否则一条半开连接钉死 accept；② 安全头方法不能叫 `_secure`，Handler 里已有同名方法会覆盖 |
| `server/app/auth.py` | 账号、会话、密保、找回、设备绑定 | `set_question()` 替换问题要 `old_answer`，错答与 `recover` **共用** `recover_fail_count`/`recover_locked_until`（5 次/15 分钟） |
| `server/app/h5.py` | 家长页接口（今天/设置/错题/周报/学习进度） | 配置写入要 bump `device_config.version`，电视靠版本号拉取 |
| `server/app/grade.py` `picker.py` `mix.py` `mastery.py` | 判分、选题配比、掌握度 | 规格在 `docs/WRONGBOOK.md`，改之前先读 |
| `server/web/` | 家长 H5，无构建步骤，`index.html + app.js + app.css` | 文案全在 `app.js` 顶部 `TEXTS`，**五种语言（zh/en/ru/uk/kk）必须同时加**，脚本里不许写死文字 |
| `server/tools/acceptance.py` | 端到端验收 | 只跑在**自建空库**上，`--dsn` 显式给，绝不指生产 |
| `deploy/` | unit、MySQL 参数、备份、探活、runbook、`bin/app` | ③ 换过证书或改过 `bin/app` 后，**服务器上那份可能还是旧版**，部署完要 `md5` 对一次 |
| `app/`（Android TV） | 出题页、本地验签、兑换 | 发 TCL 版本前先 `versionCode +1`；测试一律 release + `cmd package compile -m speed -f app.orchard.tv` |
| `lite/` | Android 4.x | 本功能不跟进 |

端口语义（易错）：**443 家长页（LE 域名证书，手机不警告）、9443 电视（自签，手机必警告）**。两个端口服务全部路由，
所以「打错端口也能打开，但一定弹证书警告」——看到警告先看端口，不要重装证书。

---

## 4. 怎么验（新会话第一步照抄）

```sh
cd /Volumes/个人/code/aerial-tv-main
node --check server/web/app.js                     # 前端语法
.venv/bin/python server/tools/acceptance.py        # 期望 256/256，约 20 秒，自动建新库
```

服务器上跑全量（MySQL，先重建空库）：

```sh
ssh -i ~/.ssh/misty_deploy root@47.95.198.148 'sh /opt/wrong-quiz/server/tools/acceptance_mysql.sh'
```

其他自检：`server/tools/check_schema_parity.py --mysql`（真库与 SQLite 列数一致）、
`server/tools/check_tv_silence.py`（电视端零表达扫描）。

知识数据四条离线校验（不连库，纯文件）：`knowledge-eval/scripts/check_schema.py`、`check_content.py`、
`check_outline_coverage.py`（课本目录差集：漏 / 错指 / 单元名 / 题干篇名 / 退役篇名，`--strict` 时 gap 也算失败）、
`check_coverage_matrix.py`。改过 `knowledge-eval/data/` 就跑前三条。

出图（看界面，不是界面稿）：`(python3 -m http.server 8811 --directory server/web &) ; sleep 2; node server/tools/preview_h5.mjs`
产物在 `docs/mockups/live-*.png`。**这台机器上 headless Chrome 会偶发卡在 `Page.enable`（DevTools attach 超时），
重跑两三次才成一次；不要为此改脚本逻辑，先重跑。**

---

## 5. 下一步做什么（按依赖排序）

| 环节 | 现在能不能开工 | 第一天的输入 | 完成标志 |
|---|---|---|---|
| **运维收尾**（§6 第 1、2 条） | ✅ 随时 | 无 | 续期后 `tls/h5.pem` 自动更新且服务重启；备份连续 2 天有新文件 |
| **M2 剩余**（PWA 添加到主屏幕、域名） | ✅ | 无 | 手机从桌面图标打开无地址栏；`quiz.qust.me:8443` 直连不弹证书 |
| **M3 题库（一期 ~1000 题）** | ⛔ 缺素材 | **语文、英语课本目录页照片**、教材版本、考哪几科 | 26 批入库，抽检不合格率 ≤5% |
| **M4 增量生题** | 🟡 管道 + 监控已上线（2026-11-27） | 真实作答触发一次消除 | 连续 7 天夜里自动补货，白天无库存告警 |
| **M5 拍照 OCR 录错题** | ⛔ 依赖 M2+M3 | 百炼 `qwen-vl-ocr` Key | 拍卷子→逐题确认→下一组出现该知识点 |

题库现状（**2026-11-21 01:15 迁移后直接查生产库**）：**1917 题 / 67 个诊断节点 / 28 个单元**
（数学 864、语文 576、英语 477），三科各 45 / 30 / 40 格，每格 3 易 3 中 3 难。M3 的一期题库已全部入库，
五道闸（schema / content / outline / ability / matrix）在本地全绿，`pytest 158 passed`。

> 注：`docs/PLAN-上线与题库.md` §1.2 里写的「30 个全部 `verified=false`」已经过时——当前库里
> 没有 `verified` 这类字段，别照着它改表。

---

## 6. 风险与待办（按紧急度）

1. **✅ 已修（2026-11-18 00:48）：证书续期现在有部署钩子。** 之前
   `/etc/letsencrypt/renewal-hooks/deploy/` 是空的，续期只更新 `/etc/letsencrypt/live/`，不会搬到
   `/opt/wrong-quiz/tls/h5.pem`。现在 `90-quiz-h5.sh` 指向 `/opt/wrong-quiz/bin/cert-hook.sh`（进仓库了），
   `snap run certbot renew --dry-run --run-deploy-hooks` 证明钩子被调用，日志见 `/var/log/wrong-quiz-cert.log`。
   **注意 `--dry-run` 默认不跑 deploy hook，必须加 `--run-deploy-hooks`，否则验不出接线。**
   下一个可观测点：域名证书 **2027-02-17 06:58 GMT 到期**，到期前续期应写出 `deployed, notAfter=...`。
   （2026-11-19 换域名后，旧 IP 证书那条 lineage 已删除，钩子只认 `tvparent.vibedemo.cn`。）
2. **🟡 备份 cron 从没在 03:00 跑过**（现有那份 `quiz-20261117-092055.sql.gz` 是手工的）。
   等一个凌晨或直接手动执行 `bin/backup.sh`，确认新文件 + `healthcheck.sh` 返回 0。
3. **🟡 认证屏没有「取消/返回」。** 设置页进「找回问题」「修改密码」后，除了浏览器返回没有出口。
   症状是用户被关在表单里。建议加一个返回箭头，回到设置页。
4. **✅ 2026-11-19：备案通过，家长页已切到域名。** `vibedemo.cn` 备案已下（阿里云协助、云解析托管），
   家长页走 `https://tvparent.vibedemo.cn`（443，LE 域名证书）。电视仍是 `https://47.95.198.148:9443`，APK 不用重出。
   切换步骤与回退见 `deploy/README.md` §7；注意手机上原有的配对被 cookie 绑在旧 IP 上，需要重新配对一次。

   实际执行记录（2026-11-19 15:57 CST）：

   - A 记录 `tvparent → 47.95.198.148` 生效后签证书，`certbot certonly --standalone`，到期 2027-02-17；
   - unit 补 `AmbientCapabilities=CAP_NET_BIND_SERVICE`（`systemctl show` 已确认 `cap_net_bind_service`），
     `deploy.env` 的 `QUIZ_H5_PORT` 8443 → 443，**8443 已不再监听**（外网 `ConnectionRefused`）；
   - `cert-hook.sh` 换成带 `RENEWED_LINEAGE` 过滤的版本，旧 IP 证书 `47.95.198.148` 已 `certbot delete`；
   - `certbot renew --dry-run --no-random-sleep-on-renew` 通过（默认的随机等待最多 8 分钟，演练时别省这个参数）；
   - 外网验证：`curl https://tvparent.vibedemo.cn/` → 200，`/v1/auth/me` → 401，证书 subject `CN=tvparent.vibedemo.cn`。
5. **✅ 2026-11-19：本地已推到远端 `main`（`1c6a7c2`）。** 之后每次改完记得 `git push`。
6. **🟢 出图脚本偶发卡死**（headless Chrome），已加 `showMain()` 防止连拍同一屏，复现率未根治。
7. **🟢 `S2-手机验收清单.md` 的 16 步还没有逐条打勾**——链路本身已被证明可用，缺的是记录。

---

### 6.1 ✅ 已完成（2026-11-21 01:07）：重导题库上生产

> **生产库已是 28 unit / 67 topic / 1917 题**，每格 3/3/3 反例 0，结构与 `schema.sql` 逐列逐索引一致，
> 作答类表全 0，`healthcheck` 返回 0。执行记录见 [`docs/migration-2026-11-21.md`](migration-2026-11-21.md)。
> 回滚点：`/var/backups/wrong-quiz/quiz-20261121-010706.sql.gz` + 同 stamped 的 `code-*/pre-migrate-code.tar.gz`。
> 下面这段保留作历史：**流程仍然可用，但不要重复跑**（DDL 是一次性的，第二次会撞列已存在）。

`knowledge-eval/data/` 在 2026-11-19 改了三科结构（语文换成 26 课、英语按 2026 秋新版重建、数学按 2024 新版重排成 9 个条目），**线上库还是旧内容**：`unit.name_zh` 仍是「艺术之美」「Cities in China」，缺英语 U9，语文 `d11/d12` 还挂着已删除的课文。这是数据与代码不同步，不是代码缺陷——只部署代码不会自愈，H5 报告会继续显示课本里没有的章节。

**不要单独跑，跟着下一次部署一起做。** 顺序不可颠倒。

> **2026-11-20 已在生产副本上完整演练过一遍**，记录、可复制命令与修订清单见
> [`docs/migration-drill-2026-11-20.md`](migration-drill-2026-11-20.md)。
> 演练跑出两处只有"库里有数据"才会撞的唯一键冲突（已修在 `import_curriculum` / `import_questions` 里），
> 另有两处本文件的说明已过期，下面用 ⚠ 标出。

```bash
# 1) 备份（先确认文件新鲜、gzip 能解开）
deploy/bin/backup.sh

# 2) 部署新代码之后，先跑 DDL（各跑一次；都是加法，但 MySQL 8 没有 ADD COLUMN IF NOT EXISTS）
mysql -uroot quiz < server/db/migrate-2026-11-19-flat-nodes.sql
#    能力线判档：mastery_event 加 ability_tag 并回填，新建 ability_mastery 并回填历史档位。
#    它依赖 question.ability_tag 已经存在，跑之前先确认：
#      mysql -uroot quiz -e "SHOW COLUMNS FROM question LIKE 'ability_tag'"   -- 必须有行
mysql -uroot quiz < server/db/migrate-2026-11-19-ability-mastery.sql

# 3) 重导节点，再导题目（都按 business key upsert，可重复执行）
#    ⚠ 导入器按 <repo>/knowledge-eval/data 找题库文件，而 /opt/wrong-quiz 下没有 knowledge-eval/。
#      部署必须把 knowledge-eval/data/*.json 一起放上去，只传 server/ 会导 0 题。
su -s /bin/sh wrongquiz -c '.venv/bin/python -m server.tools.import_curriculum --dsn "$DSN"'
su -s /bin/sh wrongquiz -c '.venv/bin/python -m server.tools.import_questions  --dsn "$DSN"'
#    预期输出（相对旧库，不是空库）：
#      import: ok — 1 textbooks, 1 units, 21 topics, 7 skipped_topics
#      questions: ok — 1881 created, 36 updated, 6046 options, 390 answers
#    ⚠ skipped 必须是 7 条。若看到 14 条，说明用的是旧版导入器（它在每个单元处理时就判残留，
#      把"只是从 u01 搬到 u02"的 d01–d04 也算进去了），那种情况只能按下面的 code 清单删。

# 4) 重启
systemctl restart wrong-quiz
```

**第 3 步之后必须清理 7 个残留 topic 和 3 道残留题。** 导入器只 upsert、从不删（删了会孤立作答记录），
三科重建删掉的内容会留在库里；更麻烦的是**数学的聚合 code 被重新占用了**——`math-6up-u04` 原来是「比」，
新版是「生活中的负数」，导入后那一行会被就地改写。于是留在库里的「比」诊断节点会挂到「负数」这一章下，
报告里出现「负数 → 按比分配」这种组合。**必须手工删，不能只靠重导。**

按顺序做，每步先看计数再动手：

```sql
-- 1) 要删的 topic 清单（6 个数学 + 1 个英语）
SELECT id, code, name_zh, unit_id, chapter_order FROM topic
 WHERE code IN ('english-6up-d05',
                'math-6up-d10','math-6up-d11','math-6up-d12',
                'math-6up-d20','math-6up-d21','math-6up-d22');

-- 2) 先处理挂在上面的 3 道题（math-6up-d11 的「按比分配」），否则外键挡住删 topic
SELECT q.id, q.stem FROM question q JOIN topic t ON t.id = q.topic_id WHERE t.code = 'math-6up-d11';
SELECT COUNT(*) FROM quiz_answer a
  JOIN question q ON q.id = a.question_id JOIN topic t ON t.id = q.topic_id
 WHERE t.code = 'math-6up-d11';        -- 期望 0

-- 3) 作答记录为 0 才删题（先删子表再删主表；这三道题考的是六下内容，留着只会出现在错题本里）
DELETE qo FROM question_option qo JOIN question q ON q.id = qo.question_id
  JOIN topic t ON t.id = q.topic_id WHERE t.code = 'math-6up-d11';
DELETE qa FROM question_answer qa JOIN question q ON q.id = qa.question_id
  JOIN topic t ON t.id = q.topic_id WHERE t.code = 'math-6up-d11';
DELETE qt FROM question_topic qt JOIN question q ON q.id = qt.question_id
  JOIN topic t ON t.id = q.topic_id WHERE t.code = 'math-6up-d11';
DELETE q FROM question q JOIN topic t ON t.id = q.topic_id WHERE t.code = 'math-6up-d11';

-- 4) 删 topic 前，每一项引用都必须是 0
SELECT t.code,
       (SELECT COUNT(*) FROM question      q WHERE q.topic_id = t.id) AS questions,
       (SELECT COUNT(*) FROM topic_mastery m WHERE m.topic_id = t.id) AS mastery,
       (SELECT COUNT(*) FROM topic_signal  s WHERE s.topic_id = t.id) AS signals
  FROM topic t
 WHERE t.code IN ('english-6up-d05','math-6up-d10','math-6up-d11','math-6up-d12',
                  'math-6up-d20','math-6up-d21','math-6up-d22');

-- 5) 三列全 0 的行才删
DELETE FROM topic WHERE code IN ('english-6up-d05','math-6up-d10','math-6up-d11','math-6up-d12',
                                 'math-6up-d20','math-6up-d21','math-6up-d22');

-- 6) ⚠ 这一步已经失效，等于空操作。
--    旧「综合与实践」(math-6up-u09) 确实没了，但新版数学第 9 个条目 math-6up-u-review（复习与关联）
--    在导入时按 (textbook_id, ordinal=9) 兜底匹配，就地接管了那一行（row id 不变，code 被改写）。
--    所以 math-6up-u09 根本不存在，下面两条都不该有输出/影响。
SELECT COUNT(*) FROM unit WHERE code = 'math-6up-u09';    -- 期望 0
SELECT name_zh FROM unit WHERE code = 'math-6up-u-review'; -- 期望 复习与关联
-- 不要为了"看起来做完了"去 DELETE 这一行：删掉就少一个单元（27 而不是 28）。
```

**任何一步计数非 0 就停下问人**，不要连带删作答记录、也不要靠 `ON DELETE CASCADE` 蒙过去。
若第 2 步查到作答记录（孩子真的做过这三道题），改成只退不删：`UPDATE question SET retired_at = NOW() …`，
但那样 topic 删不掉，报告里仍会显示这一章，需要单独决定怎么处理历史作答。

（本次同时改了 `import_curriculum` 的残留检测：原来按 `ordinal` 比对，节点删除后序号被别人占用就静默放过；现在按 `code` 比对，缺节点会打印 `still in the database but gone from the file`，不再无声无息。）

验收（数字来自 `check_schema.py` 当前打印的 95 nodes / 1917 questions；每科题库补完后更新）：

```sql
SELECT COUNT(*) FROM unit;      -- 期望 28（数学 9 + 语文 8 + 英语 11，第 11 个是阅读拓展板块）
SELECT COUNT(*) FROM topic;     -- 期望 67（数学 25 + 语文 22 + 英语 20）
SELECT COUNT(*) FROM question;  -- 期望 1917（数学 864 + 语文 576 + 英语 477）
SELECT COUNT(*) FROM ability_mastery;  -- 有作答才有行；空库为 0，不是错
SELECT name_zh FROM unit WHERE code='english-6up-u09';  -- 期望 I don't feel well
SELECT name_zh FROM unit WHERE code='math-6up-u04';     -- 期望 生活中的负数（这一行是被改写的，不是新建的）
SELECT name_zh FROM unit WHERE code='math-6up-u-review';-- 期望 复习与关联（接管了旧「综合与实践」那一行）
-- 空格子反例应为 0 行：
SELECT t.code, q.ability_tag, SUM(q.difficulty=1), SUM(q.difficulty=2), SUM(q.difficulty=3)
  FROM question q JOIN topic t ON t.id=q.topic_id
 GROUP BY t.code, q.ability_tag
HAVING SUM(q.difficulty=1)<>3 OR SUM(q.difficulty=2)<>3 OR SUM(q.difficulty=3)<>3;
```

---

### 6.2 ✅ 已完成（2026-11-27 22:25–22:31）：R2 + R3 两次发布

**R2（22:25–22:27）：薄弱项状态机。** 停服 → `backup.sh`（`quiz-20261127-222548.sql.gz`）+ 代码
快照 `code-r2-20261127-2225/` → rsync `server/app` `server/db` → `migrate-2026-11-21-weakness-state.sql`
→ 起服。**`weakness` 13 → 24 列**，`DEFAULT_WINDOW=15`、立案 <0.6 / 结案 ≥0.8 已在生产代码里；
8 个关键文件 md5 逐一对齐；`healthcheck.sh` 返回 0，`/readyz` db+llm 均 ok，443/9443 都 200，
`/v1/auth/me` 401；`question` 仍 1917，`weakness` 仍 0 行（无回填，本来就空）。

**R3（22:27–22:31）：生成管道。** 再备份一次（`quiz-20261127-222748.sql.gz`）→ 建
`/opt/wrong-quiz/{scripts,config}` 并 rsync（生产目录原先没有这两个）→
`migrate-2026-11-22-generation.sql` → **28 → 31 表**（`generation_task` 18 列 / `generated_question`
20 列 / `generation_attempt` 6 列，三表均 0 行）→ 装 `wrong-quiz-worker.service` 并 `enable --now`。

Worker 首启踩了两个坑，都已写进 `docs/generation-pipeline.md` §12.5：`ExecStart` 必须用
`/opt/wrong-quiz/.venv/bin/python`（系统 python 没有 pymysql），且必须包在 `tvault-run.sh` 里
（否则没有 `DEEPSEEK_API_KEY`，exit 78）。当前 `active`、`enabled`、常驻 78.7 MB（上限 256 MB），
空队列 12 秒只有 1 行日志，`systemctl stop` 走 SIGTERM 优雅退出（"Deactivated successfully"，无 SIGKILL）。

**未验证的一条**：真实任务落行还没发生——生产此刻没有待补题的作答。孩子下一次点「消除」且节点题池
不足时，第一条 `generation_task` 才会出现。检查方式：

```sql
SELECT task_id, diagnostic_node_id, need_count, status, created_at
  FROM generation_task ORDER BY created_at DESC LIMIT 5;
SELECT COUNT(*) FROM generated_question;   -- 校验通过的题才会进来
```

回滚点：`/var/backups/wrong-quiz/quiz-20261127-222548.sql.gz`（R2 前）、`quiz-20261127-222748.sql.gz`
（R3 前）、`code-r2-20261127-2225/pre-r2-code.tar.gz`（R2 前代码）。

---

### 6.3 ✅ 已完成（2026-11-27 23:15–23:18）：R4 监控 timer + 复核队列

**部署件**：`wrong-quiz-monitor.service`（oneshot）+ `wrong-quiz-monitor.timer`
（`00,06,12,18:10`，`Persistent=true`，随机延迟 ≤5 分钟避开整点与 03:15 备份）+ `/opt/wrong-quiz/bin/review`。
监控**不走 tvault**（不需要密钥），也**不给 `ReadWritePaths`**（不写文件）。

**端到端验证（生产，探针数据已清理）**：

| 步骤 | 结果 |
|---|---|
| 空表扫描 | `scanned at 23:16:23: 0 newly suspended -> []`，exit 0，207 ms |
| 插一道 `suspended` 探针 | `review --list` 显示 1 道；`--show` 出全文与作答 |
| `--reject` 后再 `--pass` | 报 `rejected questions are permanent and cannot be restored`，exit 2 |
| 插 `active` 题 + 10 条错答 | 扫描打印 `question_suspended ... usage=10 rate=0.0000`，队列出现该题 |
| 再扫一次 | `0 newly suspended`（幂等） |
| `--pass` 后再扫 | `0 newly suspended`，`usage_count` 重算为 0（只数 `reviewed_at` 之后的作答，§16.3） |
| 清理 | `generation_task/generated_question/generation_attempt` 全 0 行，`question` 仍 1917 |

**下一次自动扫描**：2026-11-28 00:14（timer 已 `enabled`，`list-timers` 可见）。

### 6.4 ✅ 已完成（2026-11-28 09:34–10:05）：R5 电视端接上消除接口（真机验过）

服务端 `/v1/elimination/{start,answer}` 早在 R1 就在（`server/app/api.py` 304–335），Kotlin 侧一直是零引用。
这次把「结果页 → 再练一组 → 五道题 → 回到结果页」接完。

**改了什么**（`app/src/main/java/app/orchard/tv/`）：

| 文件 | 改动 |
|---|---|
| `quiz/QuizWire.kt` | 新增 `DrillQuestion` / `DrillSet`（**没有 `correct` / `accepted` 字段**）与 `drillSet()` / `drillCorrect()`；`key` 当不透明串，不解析 |
| `quiz/QuizClient.kt` | `drillSet(context, topicId)`、`drillAnswer(context, topicId, key, chosen)` |
| `quiz/QuizRun.kt` | `Stage.Drilling` / `Stage.Drilled`；`drillTopicId()` 取本组错得最多的节点；`startDrill()` / `answerDrill()` / `backToVerdict()` |
| `ui/parental/QuizScreen.kt` | 抽查页（选择 / 填空两套）、结果页第三颗按钮「再练一组」、返回键在抽查页回结果页 |
| `res/values*/strings.xml` | 五语 5 条：`parental_quiz_drill` / `_done` / `_score` / `_right` / `_wrong` |
| `server/tools/check_tv_silence.py` | 白名单加 `type`（会话题面只给 `key/stem/type/options`） |

**三个刻意的取舍**：

1. **答案在服务端，不在电视**。会话接口不返回 `correct`，所以按下去要等一次往返才变色。这一趟换来的是一张
   「改不了答案、也看不出题从哪来」的页面（S1）。
2. **抽查不换时长、不计次数**。不设十分钟上限，只保留三分钟无操作退出；不出现「做题换时长」标签。
   因此结束页**不是**终点——返回结果页，已经挣到的分钟和错题本都还在（`backToVerdict()`）。
3. **一次答错不重发**。`/elimination/answer` 每题追加一行 `generation_attempt`，不是幂等接口，
   所以网络断了就结束这一组，不冒写两笔账的风险。

**验证**：

| 项 | 结果 |
|---|---|
| 单测 | `:app:testStandardDebugUnitTest` **225 passed, 0 failed**（新增 3 条 wire 用例：无来源字段、错题+冷却、`{"correct":true}`） |
| 零表达 | `python3 -m server.tools.check_tv_silence` → `ok (57 wire keys, 9 banned words)` |
| 服务端回归 | `pytest knowledge-eval/tests` **278 passed, 1 skipped**（新增 1 条预置选择题判分用例） |
| 出包 | `assembleStandardRelease` / `assembleGuardRelease` 均成功，含 lintVital；`versionCode 92 / versionName 1.73`（guard 为 `1.73-guard`） |
| 线上路由 | 对生产 9443 发 `POST /v1/elimination/start`、`/answer` → 均 `401 bad-device`（路由在，鉴权在前） |
| **真机** | ✅ 小米电视 `MiTV_MFTP0`（Android 9，192.168.6.123）真机跑通：锁屏 → 一组五题（4/5，+30 分钟）→ 三颗按钮 → 抽查五题 → 结束页 → 回成绩 |

**真机抓到 3 个单测碰不到的问题**（前两个已修并上生产）：

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 抽查里**每道选择题都判错** | `session._grade_preset` 只比 `answer_norm` + `question_answer`，而选择题答案在 `question_option.is_correct=1`、`answer_norm` 是 NULL；电视送字母 `B` | 补一条 `question_option` 查询（字母+原文都收），口径对齐 `grade._accepted_answers`；已 rsync 上生产并重启 |
| 2 | 抽查页打开 4 秒后自己退回锁屏 | `startDrill()` 未刷新 `touchedAt`，继承了上一组最后一次作答的 3 分钟闲置截止 | 开头 `touch()`；回归：结果页停 3.5 分钟再进抽查，页面稳定 |
| 3 | 结束页按钮写「回到锁屏」，实际回结果页 | 复用了 `parental_quiz_back` | 新增 `parental_quiz_drill_back`（五语「回到成绩」） |

**这次真机测试在生产留下的数据（如实，同日已全部清理，见 §6.5）**：设备
`01M8FWNSMPQ3VVNEQ0H0ZGGK8S` 今日 `quiz_answer` 15 行（12 对 / 3 错）、`daily_state`
success_count=3、awarded_ms=5 400 000——即今天的「三组 / 90 分钟」额度被测试用完。
这些行全部是联调造的（09:34 之前 `dailyUsed`、`sessionUsed` 都是 0），当天第二次联调后被
一并删除，恢复到 11-28 上午之前的状态。若将来还要手工还额度，用这一行（**只清计数**）：

```sql
UPDATE quiz.daily_state SET success_count=0, attempt_count=0, fail_count=0,
       awarded_ms=0, cooldown_until=NULL WHERE device_id='01M8FWNSMPQ3VVNEQ0H0ZGGK8S' AND day_key=CURDATE();
```

电视侧家长设置已还原（`parental_limits` 回 `daily:0 / session:60 / interval:20`，
`parental_reset` 清零今日计数），锁屏已解除，回到 Aerial 首页。

**装机与联调命令**（详见 `docs/generation-pipeline.md` §17）：

```bash
adb connect 192.168.6.123:5555
adb install -r app/build/outputs/apk/standard/release/app-standard-release.apk
adb shell am broadcast -a app.orchard.tv.CONFIG -n app.orchard.tv/.guard.ConfigReceiver --ez parental_state true
```

### 6.5 ✅ 已完成（2026-11-28 10:11–10:40）：电视端三处观感修正（真机验过，1.74）

三个都是「坐在沙发上才看得出来」的问题，没有一个被单测覆盖：

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 锁屏倒计时是小时级时，数字冲出圆圈 | `parental_clock_hours` 是 `h:mm:ss`，7 个字符塞进 152dp 的环；休息时长满一小时时第一眼就是 `1:00:00` | 格式改 `h:mm`（五语同步），另按字数降字号：4 字符 42sp、5 字符 34sp |
| 2 | 选项多字时字号偏小，三米外看不清 | 选项用 `Type.Body`（**14sp**），只有题干是 24sp；选项是这张页面要读的东西 | 按本组最长选项算字号，`520dp / 宽度单位`，夹在 16–22sp；短选项（"visit"）拿满 22sp，长选项（30 字）降到 17sp，仍是一行 |
| 3 | 通过了还显示「再练一组」 | `canDrill` 只看有没有错题，不看通没通过 | 通过页不再出这个入口（`drill = canDrill && !passed`）；错过题的通过仍留「看看错题（n）」；**失败页的三颗按钮不变** |

**真机验证（小米电视 MiTV_MFTP0，192.168.6.123）**：

| 场景 | 结果 |
|---|---|
| `interval=60` 计满单次时长 | 环内显示 `1:59`，完整落在圆环里，不再压到弧线 |
| 选项 9 字 / 20 字 / 30 字三组题 | 全部单行、无裁切；截图对比 14sp 时期明显放大 |
| 5/5 通过 | 只有「继续观看」 |
| 4/5 通过（含 1 道错题） | 「继续观看」+「看看错题（1）」，**没有「再练一组」** |
| 0/5 未通过 | 三颗按钮齐全；点「再练一组」抽查页照常打开（入口没被误伤） |

**联调数据清理（与 §6.4 口径一致，这次做彻底）**：今日 30 行 `quiz_answer`
（09:36–10:23，全部来自两次联调）、1 行 `weakness`（`english-6up-d02`，由这些作答算出来的）、
1 行 `daily_state` 均已删除，删前各存一份在
`/var/backups/wrong-quiz/testdata-*.sql`。`question` 仍 1917，生成管道三表仍 0 行。
电视侧家长设置回 `daily:0 / session:60 / interval:20`，`parental_reset` 已跑，`state=Normal`。

包：`versionCode 93 / versionName 1.74`，standard 与 guard 均出包成功；app 单测 225 passed，
零表达 `ok (57 wire keys, 9 banned words)`。

### 6.6 ✅ 已完成（2026-12-08 22:20–23:10）：0 = 不可看 / 720 = 不限（1.80 / 99）

一句话：每日额度两端重定义，两端操作统一成 30 分钟一档。规格见 `docs/PARENTAL.md`「0 = 不可看」。

**改了什么**
- 电视端 `ParentalStore`：`NO_LIMIT_MINUTES = 720`、`DAILY_STEP_MINUTES = 30`，`withDailyStep` 两端相扣；
  旧的 `withDailyHours` / `withDailyMinutes` / 1 分钟档全删。`saveLimits` 写 `daily_semantics_v2`，
  `migratedDays` 只在升级后第一次读设置时把老 0 改成 720。
- 电视端 `WatchTimer`：`dailyExhausted` 去掉 `dailyBaseMs > 0` 守卫（0 即已用完）；`extendDaily` /
  `openWindow` 同理；`configure(pardonIfSpent)` **不豁免 0 的那天**（`0 >= 0` 否则每次都豁免）。
- 电视端界面：每日那行从「时 + 分」两段改成一个步进器；锁屏按 `dailyBaseMs` 判做题入口，
  不可看日标题「今天不能看电视」、脚注只提密码（五语）。
- 服务端：`h5.budget_minutes` / `config_of`（0 读作 0，只有旧单值才当 720）、`_today.nowatchable`；
  `limits.quota_state(daily_ms)` 0 不给奖；`quiz_next` 403 `no-watch-day`。
- H5：30 分钟一档、`fmtLimit` 显示「不可看 / 不限」、今日卡不可看态；设置页账号卡 + 退出登录；
  `#auth-back` / `#pair-back` 补回头路。
- 一次性迁移：`server/tools/migrate_daily_zero.py`（干跑默认）、`config_audit.source` 加 `'migrate'`
  （`server/db/migrate-2026-12-08-audit-migrate-source.sql`，生产已 ALTER）。

**验收**
- `acceptance.py` 270/270；`server/web/app.js` `node --check` 通过。
- app 单测 253 passed（`LimitsTest` 重写为 `withDailyStep`，`WatchTimerTest` 默认日额度改 720 并补
  「不可看当天锁屏 / 不豁免」两条）。
- 真机（小米 MiTV-MFTP0，1.80/99）：每日子页一次 → 30 分钟（60→90「1 小时 30」）；0 ← 左 → 720；
  720 → 右 → 0；周一设 0 后 `days[0]=0` 而当天（周二）`today=720` 仍 `Normal`；周二设 0 →
  `dailyBase=0`、锁屏「今天不能看电视」只有「家长入口」；密码「给孩子加 30 分钟」→ `dailyExtra=1800000`
  解除锁屏，用完 30 分钟后仍**无**做题入口，脚注只提密码。
- 生产：`server/{app,tools,web,db}` 已同步（属主 wrongquiz:tvault），服务重启，`healthcheck.sh` 四项 ok；
  `device_config` 里验收留下的 `[1,1,1,1,60,60,60]` 已改回 `[720,720,720,720,60,60,60]` 并写审计。
- 回到电视：`days=[720,720,720,720,60,60,60]`、`session=60`、`interval=20`、计数清零、`Normal`；
  心跳与生产 v32 一致。

---

## 7. 新会话必须遵守的纪律（从 `AGENTS.md` 抄来的，别重新讨价还价）

- **先写范围卡再动手**：目标一句话、改哪些文件、验收标准带数字、这次不做什么、前提。确认之后才改第一个字。
- **一次 commit 只做一件事**，提交信息里写清验收数从 X 到 Y。
- **验收只跑空库**，生产库只读；`--dsn` 从命令行给，不从 `deploy.env` 取。
- **没在真机/真服务上验过，不说「已完成」**。
- 不提交 `local/`（签名密钥、家里电视 IP）；不改户主数据。
- 改文案必须五种语言同时加。
- 调试失败两次就停手读代码，不许换端口/重跑脚本试探。

---

## 8. 交接提示词（复制这一段）

### 版本 A：M3 题库建设（最长的一条，缺素材就会卡）

```
接手 aerial-tv-main 的 M3 题库建设。先读 docs/HANDOFF-上线与题库.md、docs/PLAN-上线与题库.md §M3、
docs/QUIZ.md、docs/RULES.md，然后按 AGENTS.md 的规矩先给我一张范围卡（目标/改哪些文件/验收标准带数字/
这次不做什么/前提），我确认后再动手。

目标：把六年级上册语文、数学、英语的知识点树补齐（生产库现在 86 题 / 30 知识点 / 16 单元，
数学 8 个单元齐，语文 4 个、英语 4 个），然后按 docs/PLAN 的 26 批流水线入库，一期约 1000 题。

我这边会提供：语文和英语课本目录页照片、教材版本、这次要考哪几科。没有这些之前，你先只做
「导入链、五道闸、抽检脚本」这部分，不要凭记忆编造目录。

验收：server/tools/acceptance.py 225/225 不回归；导入脚本 --dry-run 能对一批真题报出
「入库几题、被哪道闸拦下几题」；抽检不合格率 ≤5%。
```

### 版本 B：运维收尾（半天，先做这个）

```
接手 aerial-tv-main 的线上运维收尾。先读 docs/HANDOFF-上线与题库.md §1 和 §6，然后给我范围卡。

要解决两件事：
1. Let's Encrypt IP 证书续期没有 deploy hook（/etc/letsencrypt/renewal-hooks/deploy/ 为空），
   证书 2026-11-23 20:42 GMT 到期。把 deploy/bin/cert-hook.sh 装成钩子（补可执行位、chown wrongquiz），
   用 snap run certbot renew --dry-run 证明「钩子执行 → 服务重启 → tls/h5.pem 的 notAfter 变新」。
2. 确认 bin/backup.sh 的 cron（每天 03:15）真的产出了新文件，healthcheck.sh 返回 0。

验收：dry-run 前后对比 tls/h5.pem 的 notAfter；/var/backups/wrong-quiz 出现当天新文件；
systemctl is-active wrong-quiz 仍为 active。别动业务代码，这次只碰部署件。
```

### 版本 C：M2 补齐（PWA + 认证屏返回）

```
接手 aerial-tv-main 的 M2 收尾。先读 docs/HANDOFF-上线与题库.md、docs/S2-手机验收清单.md、
docs/PLAN-上线与题库.md §M2，然后给我范围卡。

两件事：
1. 认证屏（找回问题/修改密码）没有取消或返回，用户除了浏览器返回没有出口——加一个返回设置页的箭头，
   五种语言文案同时加。
2. PWA：确认 manifest + 图标 + 独立窗口（S2 清单第 16 步），补 iOS 的 apple-touch-icon 与
   theme-color，保证「添加到主屏幕」后没有地址栏。

验收：acceptance.py 从 225 起只增不减；preview_h5.mjs 出新图证明返回键到位；手机真机从桌面图标打开
无地址栏。手机侧用 443（`https://tvparent.vibedemo.cn`），不要用 9443。
```

### 通用开头（不确定做什么时用这段）

```
接手 aerial-tv-main 的做题换时长项目。先读 docs/HANDOFF-上线与题库.md，再按需读它引用的
PLAN / RULES / QUIZ / ACCOUNT / 待定事项。读完先向我复述「现在的线上状态、下一个该做的环节、
需要我提供什么」，不要直接开始改代码。
```
