# 审栖 · 小型出版社匿名稿件审读分派

柳文小社的两名编辑为地方志、工艺和教育样稿匹配同行审读员。匿名摘要容易按题目猜错方向，匿名化后发邀请又可能漏查同机构或过往合作，某位审读员未回复时还会被重复占满。服务保留匿名稿和私有机构字段的分离，通过主题、回避和席位规则预排审读，再由编辑按实际回复签发匿名排班。

```sh
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl http://127.0.0.1:18669/health
docker compose down -v --remove-orphans
```

网关 18669，FastAPI 19669，PostgreSQL 18169。Python 3.11、FastAPI、scikit-learn、PostgreSQL 队列 worker、Redis 心跳及 Nginx。契约在 `/openapi.json`。本机可在 `backend` 安装 requirements，设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET`、`PROJECT_ID` 后启动 API 和 `python -m core.queue_worker`。默认启用 `SEED_DEMO`。admin、operator、viewer 的口令分别是 admin-wangxu-demo、operator-wangxu-demo、viewer-wangxu-demo。主管登记审读员、回避关联与排班，操作员提交已匿名摘要、操作邀约和录实际回复，viewer 只能查看非敏感结果。

1. 09:00 录 `MS-071` 匿名稿，摘要与机构私有联分别入库。
2. 09:15 worker 按 36 条虚构摘要给出历史类主题和概率。
3. 09:25 同机构审读员与已声明回避者不能获邀；合适的审读员只有一个可用席。
4. 09:30 发邀后等待实际回执 `ANS-071`，此时尚不能入排班。
5. 10:15 另一编辑签 `BLIND-071`，阅览人只看到稿号、匿名标题与审读编号。
6. 后发现 `MS-072` 的另一位审读员需要回避时，未冻结邀约可撤回并保留此前接受回执。

模型以匿名摘要 2–3 字符 TF-IDF 做多项式朴素贝叶斯，至少两种主题各 7 条。只建议主题匹配，不决定录用结果。发行排班还需独立审批、已接受的回执和仍然有效的回避检查。输入和机构均为演示数据。枚举见迁移 020、`domain/catalog.py` 和 `domain/invitations.py`，许可证见 LICENSE。
