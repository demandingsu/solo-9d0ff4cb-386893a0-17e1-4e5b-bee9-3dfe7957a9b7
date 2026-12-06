# 版画坊续印台

海报印到一半时的续印管理网页：登记印台当前色版与每张纸的应印/已印版序，
自动把**错版纸单列重印**，为其余纸排出**换版次数最少**的续印单；
师傅按批回报实装色版与本批实印纸张，系统只登记勾中的纸，按实报结果更新
重印名单并重排余下批次，**旧批回报一律退回**。进度全部保存在 SQLite。

## 启动（Docker Compose）

```bash
docker compose up --build
# 浏览器打开 http://localhost:5000
```

- 数据库落在命名卷 `printshop-data` 的 `/data/printshop.db`，容器重建不丢进度。
- 生产环境请通过环境变量覆盖 `SECRET_KEY`；数据库路径由 `DATABASE` 控制。

本地无 Docker 时也可直接运行：

```bash
pip install -r requirements.txt
DATABASE=./instance/printshop.db python wsgi.py
# 或 gunicorn -b 0.0.0.0:5000 wsgi:app
```

## 业务规则与实现

### 建档（`/setup` → `/create`）

- 最多 6 张纸，每张应印/已印版序最多 4 道，色版用逗号分隔（如 `青,品,黄,黑`）。
- 已印版序与应印版序**开头对不上**的纸标记为 `reprint`，单列在仪表盘的
  「重印名单」，不参与续印排程；已印完（前缀等长）的纸标记为 `done`。
- 其余 `active` 纸按剩余版序进入排程。校验：空作业拒收、超 4 道拒收、纸号重复拒收。

### 最小换版排程（`printshop/scheduler.py`）

把每张纸的剩余版序看成队列，一批只能印同一种色版，本批把所有「队首正好是
该色版」的纸各推进一步。**每张纸在同一批至多出现一次**：同一张纸连印两道
同色版（如 `青,青`）时拆成相邻两批，杜绝「勾一次记两道」，相邻两批同版
不换版。问题规模极小（≤6 张 × ≤4 道），用 **Dijkstra 状态搜索**求换版
次数最少的批次序列，状态为「每张纸的已推进步数 + 上一批色版」，边权为
「本批色版与**上一批色版**不同则 1」——首批若与印台当前色版相同则零换版；
印台未装版（空串）时首批只是装版，同样零换版。
`tests/test_scheduler.py` 用逐纸顺序全排列穷举对照，验证换版次数确实最优。

### 回报（仪表盘批次卡片 → `/report`）

- 师傅填**实装色版**、勾选本批实际印过的纸；只有勾中的纸会登记，
  且一张纸一批只登记一道（计划纸号与勾选均去重，防御历史脏批次）。
- 实装色版与该纸应印的下一道相同：已印版序追加一道，印完转 `done`。
- 实装色版不符：勾中的纸判错版，转 `reprint`，版序不追加。
- 未勾选的纸不做任何改动；批次关闭后，按当前所有 `active` 纸的实际剩余队列、
  以**实装色版为新的装机色版**重新排程（已回报批次保留为审计轨迹）。
- `job.current_plate` 同步更新为本次实装色版：重启后余下排程与换版次数
  都从这块版起算。
- 应用启动时执行一次自愈（`repair_pending_batches`）：旧版本可能把同纸两道
  同版合并进一批（`paper_nos` 纸号重复），发现这种待回报脏批次时按已登记
  进度与当前色版重排，已回报记录原样保留；多 worker 并发启动用
  `BEGIN IMMEDIATE` 串行化，干净库为空操作。
- 已回报批次再次提交 → 提示「旧批回报一律退回」，库内零改动；
  非队首的待回报批次同样拒收，保证严格按批顺序回报。

### 数据模型（SQLite，`printshop/db.py`）

| 表 | 关键字段 |
| --- | --- |
| `job` | `current_plate`（印台当前实装色版，每次回报后同步为实装色版，重启据此起算换版次数） |
| `sheet` | `paper_no`、`should_seq`、`printed_seq`、`status`（active/done/reprint/reprint_done） |
| `batch` | `seq_no`、`plate`、`paper_nos`（每批每纸至多一次）、`status`（pending/reported）、`actual_plate`、`reported_papers`、`reported_at` |

单作业模型：重新建档会清空旧作业（页面上有「清空重建」按钮，带确认）。

## 实测

```bash
pip install pytest
PYTHONPATH=. pytest tests -q
```

已在本机用 gunicorn（2 worker）+ HTTP 脚本实测通过，结果见下文交付说明。

## 目录

```
printshop/
  app.py        # Flask 路由：建档、仪表盘、回报、清空重建
  scheduler.py  # 前缀判定 + Dijkstra 最小换版排程
  db.py         # SQLite 连接与建表
  templates/    # base / setup / dashboard 三个页面
tests/          # 排程单测（含穷举对照）+ 端到端场景测试
wsgi.py         # gunicorn 入口
Dockerfile, docker-compose.yml, requirements.txt
```
