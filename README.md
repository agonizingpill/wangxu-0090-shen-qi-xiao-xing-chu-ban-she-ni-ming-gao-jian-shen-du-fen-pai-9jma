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

## 双模型主题盲测（迁移 040、`domain/blind_trial.py`）

针对一批匿名稿盲测两套主题模型，全程分阶段隔离，接口前缀 `/blind-trials`：

1. **开测定标**：admin 建批次并登记测试稿、登记恰好两套算法不同的模型；`POST /{code}/seal` 封板后稿件、模型与训练样本全部冻结。封板时把训练参考稿做成快照（`blind_trial_training`），并强制剔除测试稿本身以及与测试稿同摘要的参考稿，每主题仍须至少 7 条。
2. **双盲标注**：两位编辑各自 `POST /{code}/labels/{manuscript}` 提交标签，每稿每人仅可提交一次、只追加不改写，两人标签都落库保留。交卷前 `GET /{code}/label-sheet` 只返回本人标签与已交人数，互不可见对方标签；公布后才同时展示两人标签。
3. **第三人定夺**：仅当两人标签分歧时，由不属于两位标注者的第三位编辑 `POST /{code}/adjudications/{manuscript}` 裁定并写入定标主题；两人一致的稿件在进度/公布时自动定标，无需裁定。
4. **模型答卷**：`POST /{code}/answer-runs` 为每稿每模型建唯一答卷行并入队，worker（任务 `blind_answer`）按封板快照训练两套模型后出分。模型判不出（无可用特征或首选项置信度不足）记 `abstained`，公布命中率时按答错计；出分异常记 `failed` 且不向 worker 抛出，`POST /{code}/answer-retries` 复用同一答卷行重试——重试不新建行、不重复计稿，`attempts` 累计实际出分次数。
5. **公布闸门**：`GET /{code}/progress` 只暴露计数不泄露任何模型答案；`POST /{code}/publish` 要求全批定标主题齐全且两套答卷（含弃权）全部收齐，否则 409。公布前 `GET /{code}/results` 一律 409，公布后才返回两模型逐稿对错、命中数与命中率对照。

无 Docker/PostgreSQL 服务端时，领域与接口测试用内存 SQLite 适配层运行（`tests/sqlite_compat.py`，仅翻译少量方言，业务代码仍面向 psycopg/PostgreSQL）：

```sh
cd backend
DATABASE_URL=x REDIS_URL=redis://localhost PROJECT_ID=x JWT_SECRET=0123456789abcdef0123456789abcdef SEED_DEMO=false \
  python3 -m pytest tests/ -q
```

