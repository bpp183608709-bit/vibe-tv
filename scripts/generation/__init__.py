"""消除阶段的按需生成管道。

模块分工：
  trigger        立案之后判"够不够一次消除"，不够就落任务
  prompt_builder 纯函数组装 prompt（含 token 截断）
  validator      三道校验关：答案自校验 / 难度初筛 / 相似度去重
  worker         队列 Worker：认领 → 生成 → 校验 → 入库 / 重试 / 兜底
  monitor        事后质量监控：用够 10 次且正确率异常 → suspended
  review_cli     人工复核命令行
  session        学生端视图（S1 不泄露 / S2 无感等待）
  config         config/generation.yaml 的加载器
  store          三张表的唯一数据访问层
"""
