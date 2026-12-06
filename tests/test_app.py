"""端到端实测：错版单列、部分印完重排、旧批回报退回。"""
import sqlite3

import pytest

from printshop import create_app
from printshop.scheduler import parse_seq


@pytest.fixture()
def app(tmp_path):
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.db")})
    yield app


@pytest.fixture()
def client(app):
    return app.test_client()


def create_job(client, current_plate, rows):
    data = {"current_plate": current_plate}
    for i in range(1, 7):
        if i <= len(rows):
            paper, should, printed = rows[i - 1]
            data[f"paper_{i}"] = paper
            data[f"should_{i}"] = should
            data[f"printed_{i}"] = printed
        else:
            data[f"paper_{i}"] = f"p{i}"
            data[f"should_{i}"] = ""
            data[f"printed_{i}"] = ""
    return client.post("/create", data=data, follow_redirects=True)


def get_batches(app):
    db = sqlite3.connect(app.config["DATABASE"])
    db.row_factory = sqlite3.Row
    rows = db.execute(
        "SELECT id, seq_no, plate, paper_nos, status FROM batch "
        "ORDER BY seq_no"
    ).fetchall()
    db.close()
    return [dict(r) for r in rows]


def get_sheets(app):
    db = sqlite3.connect(app.config["DATABASE"])
    db.row_factory = sqlite3.Row
    rows = db.execute(
        "SELECT paper_no, should_seq, printed_seq, status FROM sheet ORDER BY id"
    ).fetchall()
    db.close()
    return [dict(r) for r in rows]


def pending_head(app):
    return next(b for b in get_batches(app) if b["status"] == "pending")


def test_misprint_sheet_is_listed_and_excluded_from_batches(client, app):
    """场景一：已印版序对不上应印开头 → 单列重印，不进续印单。"""
    create_job(
        client,
        "青",
        [
            ("p1", "青,品,黄", "青"),       # 正常，剩 品,黄
            ("p2", "青,品,黄", "品"),       # 错版：应先印青却已印品
            ("p3", "青,品", "青,品"),       # 已印完
        ],
    )

    sheets = {s["paper_no"]: s for s in get_sheets(app)}
    assert sheets["p1"]["status"] == "active"
    assert sheets["p2"]["status"] == "reprint"
    assert sheets["p3"]["status"] == "done"

    batches = get_batches(app)
    all_papers = {p for b in batches for p in parse_seq(b["paper_nos"])}
    assert "p2" not in all_papers, "错版纸不得进入续印批次"
    assert "p3" not in all_papers, "已印完的纸不得进入续印批次"
    assert "p1" in all_papers

    # 页面上要出现重印名单
    page = client.get("/job/1").get_data(as_text=True)
    assert "重印名单" in page and "p2" in page


def test_partial_report_reregisters_only_checked_and_replans(client, app):
    """场景二：部分纸未勾选不登记，按实报结果重排余下批次。"""
    create_job(
        client,
        "青",
        [
            ("p1", "青,品,黄", "青"),
            ("p2", "青,品,黄", "青"),
        ],
    )
    batches = get_batches(app)
    first = batches[0]
    assert first["plate"] == "品"
    assert parse_seq(first["paper_nos"]) == ["p1", "p2"]

    # 师傅只勾 p1（p2 本批没印），实装色版正确
    resp = client.post(
        f"/job/1/batch/{first['id']}/report",
        data={"actual_plate": "品", "printed_paper": ["p1"]},
        follow_redirects=True,
    )
    assert resp.status_code == 200

    sheets = {s["paper_no"]: s for s in get_sheets(app)}
    assert sheets["p1"]["printed_seq"] == "青,品"
    assert sheets["p1"]["status"] == "active"
    assert sheets["p2"]["printed_seq"] == "青", "未勾选的纸不得登记"
    assert sheets["p2"]["status"] == "active"

    # 第一批已关闭，余下批次基于实装色版 品 重排
    batches = get_batches(app)
    assert batches[0]["status"] == "reported"
    head = pending_head(app)
    # p2 的下一版是 品，且当前实装正是 品 → 首排 品，只含 p2
    assert head["plate"] == "品"
    assert parse_seq(head["paper_nos"]) == ["p2"]

    # p2 印成品
    client.post(
        f"/job/1/batch/{head['id']}/report",
        data={"actual_plate": "品", "printed_paper": ["p2"]},
    )
    # 再印 黄 批（p1、p2 队首都是黄）
    yellow = pending_head(app)
    assert yellow["plate"] == "黄"
    assert parse_seq(yellow["paper_nos"]) == ["p1", "p2"]
    client.post(
        f"/job/1/batch/{yellow['id']}/report",
        data={"actual_plate": "黄", "printed_paper": ["p1", "p2"]},
    )
    sheets = {s["paper_no"]: s for s in get_sheets(app)}
    assert all(s["status"] == "done" for s in sheets.values())
    assert not [b for b in get_batches(app) if b["status"] == "pending"]


def test_wrong_actual_plate_marks_reprint(client, app):
    """回报实装色版与应印不符：勾中的纸转重印名单。"""
    create_job(client, "青", [("p1", "青,品,黄", "青")])
    first = get_batches(app)[0]
    assert first["plate"] == "品"

    client.post(
        f"/job/1/batch/{first['id']}/report",
        data={"actual_plate": "黑", "printed_paper": ["p1"]},  # 错装黑版
        follow_redirects=True,
    )
    sheets = {s["paper_no"]: s for s in get_sheets(app)}
    assert sheets["p1"]["status"] == "reprint"
    assert sheets["p1"]["printed_seq"] == "青", "错版不登记版序"
    assert not [b for b in get_batches(app) if b["status"] == "pending"]

    page = client.get("/job/1").get_data(as_text=True)
    assert "重印名单" in page


def test_stale_batch_report_is_rejected(client, app):
    """场景三：旧批重复回报一律退回，进度不变。"""
    create_job(
        client,
        "青",
        [("p1", "青,品", "青"), ("p2", "青,品", "青")],
    )
    first = get_batches(app)[0]
    # 第一次回报：只勾 p1
    client.post(
        f"/job/1/batch/{first['id']}/report",
        data={"actual_plate": "品", "printed_paper": ["p1"]},
    )
    sheets_before = get_sheets(app)
    batches_before = get_batches(app)

    # 旧批（已 reported）再次回报：必须退回
    resp = client.post(
        f"/job/1/batch/{first['id']}/report",
        data={"actual_plate": "黄", "printed_paper": ["p1", "p2"]},
        follow_redirects=True,
    )
    assert "旧批回报一律退回" in resp.get_data(as_text=True)
    assert get_sheets(app) == sheets_before, "旧批回报不得改动纸张进度"
    assert get_batches(app) == batches_before, "旧批回报不得改动批次"

    # 非队首的待回报批次同样拒绝（直插库模拟）
    db = sqlite3.connect(app.config["DATABASE"])
    cur = db.execute(
        "INSERT INTO batch (job_id, seq_no, plate, paper_nos, status) "
        "VALUES (1, 99, '黑', 'p9', 'pending')"
    )
    rogue_id = cur.lastrowid
    db.commit()
    db.close()
    resp = client.post(
        f"/job/1/batch/{rogue_id}/report",
        data={"actual_plate": "黑"},
        follow_redirects=True,
    )
    assert "只能回报当前最早的待回报批次" in resp.get_data(as_text=True)
    assert get_batches(app) == batches_before + [{
        "id": rogue_id, "seq_no": 99, "plate": "黑",
        "paper_nos": "p9", "status": "pending",
    }]


def test_validation_errors(client):
    """表单校验：空作业、超四道、重复纸号。"""
    r = client.post("/create", data={"current_plate": ""},
                    follow_redirects=True)
    assert "至少填写一张纸" in r.get_data(as_text=True)

    r = create_job(client, "", [("p1", "A,B,C,D,E", "")])
    assert "最多 4 道" in r.get_data(as_text=True)

    r = client.post(
        "/create",
        data={
            "current_plate": "",
            "paper_1": "x", "should_1": "A", "printed_1": "",
            "paper_2": "x", "should_2": "B", "printed_2": "",
        },
        follow_redirects=True,
    )
    assert "重复" in r.get_data(as_text=True)


def test_persistence_across_requests(client, app):
    """进度由 SQLite 保存：新应用实例指向同一库文件仍能读到进度。"""
    create_job(client, "青", [("p1", "青,品", "青")])
    first = get_batches(app)[0]
    client.post(
        f"/job/1/batch/{first['id']}/report",
        data={"actual_plate": "品", "printed_paper": ["p1"]},
    )
    app2 = create_app({"TESTING": True, "DATABASE": app.config["DATABASE"]})
    client2 = app2.test_client()
    page = client2.get("/job/1").get_data(as_text=True)
    assert "已印完" in page


def test_same_plate_consecutive_steps_use_separate_batches(client, app):
    """同版连印：同一张纸的两道同色版必须拆成两批，勾一次只登记一道。"""
    create_job(client, "青", [("p1", "青,青,品", "")])
    batches = get_batches(app)
    assert [b["plate"] for b in batches] == ["青", "青", "品"]
    for b in batches:
        assert parse_seq(b["paper_nos"]).count("p1") == 1, (
            "同一张纸在一批内只能出现一次"
        )

    # 回报第一道青：只登记一道，且印台当前色版更新为青
    first = batches[0]
    client.post(
        f"/job/1/batch/{first['id']}/report",
        data={"actual_plate": "青", "printed_paper": ["p1"]},
    )
    sheets = {s["paper_no"]: s for s in get_sheets(app)}
    assert sheets["p1"]["printed_seq"] == "青", "勾一次只能登记一道"
    assert sheets["p1"]["status"] == "active"

    # 第二批仍是青（相邻同版不换版），回报后再登记一道
    second = pending_head(app)
    assert second["plate"] == "青"
    client.post(
        f"/job/1/batch/{second['id']}/report",
        data={"actual_plate": "青", "printed_paper": ["p1"]},
    )
    sheets = {s["paper_no"]: s for s in get_sheets(app)}
    assert sheets["p1"]["printed_seq"] == "青,青"

    # 余下只剩品一道；印台当前是青，故余下换版次数为 1
    head = pending_head(app)
    assert head["plate"] == "品"
    page = client.get("/job/1").get_data(as_text=True)
    assert "余下待回报批次换版次数：1" in page


def test_partial_report_replans_from_actual_plate_and_restarts(client, app):
    """部分回报后按实报色版重排；重启应用后仍从该色版起算换版次数。"""
    create_job(
        client,
        "青",
        [
            ("p1", "青,品,黄", "青"),
            ("p2", "青,品,黄", "青"),
        ],
    )
    first = get_batches(app)[0]
    # 只勾 p1，本批实装 品
    client.post(
        f"/job/1/batch/{first['id']}/report",
        data={"actual_plate": "品", "printed_paper": ["p1"]},
    )
    db = sqlite3.connect(app.config["DATABASE"])
    db.row_factory = sqlite3.Row
    job = db.execute("SELECT current_plate FROM job WHERE id = 1").fetchone()
    db.close()
    assert job["current_plate"] == "品", "回报后印台当前色版必须更新为实装色版"

    # 重启：新建应用实例指向同一库，余下排程与换版次数从 品 起算
    app2 = create_app({"TESTING": True, "DATABASE": app.config["DATABASE"]})
    client2 = app2.test_client()
    head = pending_head(app2)
    assert head["plate"] == "品"  # p2 下一道是品，当前实装即品，零换版
    page = client2.get("/job/1").get_data(as_text=True)
    assert "印台当前色版：" in page and "<code>品</code>" in page
    # 品（不换）→ 黄（1 次换版）
    assert "余下待回报批次换版次数：1" in page

    # 已回报记录照常可查
    db = sqlite3.connect(app2.config["DATABASE"])
    db.row_factory = sqlite3.Row
    reported = db.execute(
        "SELECT * FROM batch WHERE status = 'reported'"
    ).fetchall()
    assert len(reported) == 1
    assert reported[0]["actual_plate"] == "品"
    assert reported[0]["paper_nos"] == "p1,p2"  # 计划纸号保留
    assert reported[0]["reported_papers"] == "p1"  # 实际只登记勾中的 p1
    db.close()

    # 续印完成
    client2.post(
        f"/job/1/batch/{head['id']}/report",
        data={"actual_plate": "品", "printed_paper": ["p2"]},
    )
    yellow = pending_head(app2)
    client2.post(
        f"/job/1/batch/{yellow['id']}/report",
        data={"actual_plate": "黄", "printed_paper": ["p1", "p2"]},
    )
    assert all(s["status"] == "done" for s in get_sheets(app2))


def test_startup_repairs_legacy_duplicate_paper_batches(client, app):
    """旧版本留下的「同纸重复」待回报批次，重启后按已登记进度自愈重排。"""
    create_job(client, "青", [("p1", "青,青,品", "")])
    # 直插库模拟旧排程：两道青被合并进一批，paper_nos 里 p1 重复
    db = sqlite3.connect(app.config["DATABASE"])
    db.execute("DELETE FROM batch")
    db.execute(
        "INSERT INTO batch (job_id, seq_no, plate, paper_nos, status) "
        "VALUES (1, 1, '青', 'p1,p1', 'pending')"
    )
    db.commit()
    db.close()

    # 重启即自愈：脏批次被拆成两批，已登记进度（尚未印）不变
    app2 = create_app({"TESTING": True, "DATABASE": app.config["DATABASE"]})
    batches = get_batches(app2)
    assert [b["plate"] for b in batches] == ["青", "青", "品"]
    assert all(
        parse_seq(b["paper_nos"]) == ["p1"] for b in batches
    ), "自愈后每批 p1 至多出现一次"

    # 干净库重启为空操作：批次不发生变化
    before = get_batches(app2)
    create_app({"TESTING": True, "DATABASE": app.config["DATABASE"]})
    assert get_batches(app2) == before


def test_duplicate_checkbox_submission_registers_only_one_step(client, app):
    """即使表单被构造出重复勾选，一张纸一批也只登记一道（防御旧脏批次）。"""
    create_job(client, "青", [("p1", "青,青,品", "")])
    # 直插库构造旧脏批次
    db = sqlite3.connect(app.config["DATABASE"])
    db.execute("DELETE FROM batch")
    cur = db.execute(
        "INSERT INTO batch (job_id, seq_no, plate, paper_nos, status) "
        "VALUES (1, 1, '青', 'p1,p1', 'pending')"
    )
    dirty_id = cur.lastrowid
    db.commit()
    db.close()

    client.post(
        f"/job/1/batch/{dirty_id}/report",
        data={"actual_plate": "青", "printed_paper": ["p1", "p1"]},
    )
    sheets = {s["paper_no"]: s for s in get_sheets(app)}
    assert sheets["p1"]["printed_seq"] == "青", "重复勾选不得登记两道"
