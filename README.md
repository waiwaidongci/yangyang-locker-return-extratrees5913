# 场馆错箱物品归位复核

林汀文体馆三班储物区交接台的纯后端工作流。闭馆巡检把错放物件捡回服务台，再按柜组小票和封签归位。按封签单项判断会漏掉有相邻柜组错投的物件，全面双人核验又拖过清台，班表缺少分区复核数量。给交接台提供第二人复核概率、复核理由和清台前按柜区排序的核验清单。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18295/healthz
curl --fail http://127.0.0.1:18295/api/workflow
```

直接访问 API 使用端口 19295，通过网关使用 18295，PostgreSQL 映射至 17795。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `linting-locker-reshelving-A9.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-locker-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/locker-placement-intakes` 定位 `linting-locker-reshelving-A9.csv`。自有批次通过 `POST /api/locker-placement-intakes` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 ExtraTrees 极端随机树分类 指标 `holdout_recheck_auc`。门槛为 ≥ 0.83，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18295/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-locker-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/locker-second-check-roster?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

### 归位交接前的第二人复核

闭馆值班员从 `linting-locker-reshelving-A9.csv` 登记柜区、小票与物件的匹配分、封签是否完整、相邻柜位冲突数、拣回物件后的分钟数及清台倒计时。历史行记录最终是否经交接实绩确认需要第二人复核，待处理行的实绩占位为零。演示数据使用虚构票据编号和柜区名。

模型用 120 个极端随机树，以确定性分层留出四分之一已结单，计量 AUROC、Brier 分数和平衡准确率。全量实绩复拟合后对待归位记录评分。完整历史需要至少十条正例和十条反例。柜区与交接倒计时只影响清单，不进入模型。相邻柜位冲突至少三处，或破损封签和低匹配分同时出现时，直接进实物复核。其余物件按模型阈值及阈值下方 0.12 的复核带分流。

审批后，值班员以两人可完成的复核次数 `capacity` 领取清单。先按清台倒计时排序，同一截止时间优先处理实物证据冲突，再按复核概率排序。响应包含柜区和原因计数、延期复核 ID 及常规核对数。实物交由服务台依现有流程签认；交接响应本身只分配复核。用 `capacity=0` 检查全部待复核编号进入延期名单，用 `capacity=5` 检查下发五条记录及柜区总数。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `zone` | 类别字符串 |
| `receipt_match_pct` | 0–100 |
| `seal_intact` | 0–1 |
| `adjacent_cubby_conflicts` | 0–8 |
| `minutes_since_found` | 0–1440 |
| `minutes_to_close` | 0–240 |
| `second_check_confirmed` | 0–1 |
| `observed` | 0–1 |

调优字段为 `recheck_probability`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
