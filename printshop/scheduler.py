"""续印排程：用 Dijkstra 搜索换版次数最少的批次序列。

每张纸的应印版序视为一个队列，一批只能印同一种色版；
本批把所有「队首正好是该色版」的纸各推进一步。
一张纸在同一批里至多出现一次：同一张纸连印两道同色版时，
拆成相邻两批（同版相邻不换版），杜绝「勾一次记两道」。
换版代价 = 本批色版与上一批色版不同；首批与印台当前色版一致则零换版，
印台未装版（空串）时首批只是装版，同样零换版。
"""
import heapq


def parse_seq(raw):
    """'青,品,黄' -> ['青', '品', '黄']，空白项忽略。"""
    if raw is None:
        return []
    return [tok.strip() for tok in str(raw).split(",") if tok.strip()]


def is_prefixed(should_seq, printed_seq):
    """已印版序是否与应印版序开头一致（含一张未印的情况）。"""
    return should_seq[: len(printed_seq)] == printed_seq


def remaining_queues(should_seq, printed_seq):
    """已印前缀正确时，返回剩余待印队列；否则返回 None（错版，须重印）。"""
    if not is_prefixed(should_seq, printed_seq):
        return None
    return should_seq[len(printed_seq):]


def plan_batches(paper_queues, current_plate):
    """为仍有待印版序的纸排续印单。

    paper_queues: {paper_no: [剩余色版, ...]}（只含剩余非空的纸）
    current_plate: 印台当前实装色版（可为空字符串）
    返回: [{"plate": str, "papers": [paper_no, ...]}, ...]

    规则：
      - 一批一个色版，每张纸在同一批至多出现一次（每批只推进一步）；
      - 同一张纸连印两道同色版时拆成相邻两批，相邻同版不换版；
      - 从 current_plate 起算，换版次数取全局最少（Dijkstra）。
    """
    paper_queues = {p: list(q) for p, q in paper_queues.items() if q}
    if not paper_queues:
        return []

    # 空字符串表示印台尚未装版：首批只是装版，不计换版
    current_plate = current_plate or None
    papers = sorted(paper_queues)
    # 状态 = (每张纸的已推进步数, 上一批色版)；上一批色版用 None 表示尚未开印
    start = (tuple(0 for _ in papers), None)
    targets = tuple(len(paper_queues[p]) for p in papers)

    # dist[state] = 到该状态为止的最少换版次数
    dist = {start: 0}
    prev = {}
    heap = [(0, 0, start)]  # (换版次数, 平局键, 状态)
    tie = 0
    final_state = None

    while heap:
        cost, _, state = heapq.heappop(heap)
        if cost != dist[state]:
            continue
        progress, last_plate = state
        if progress == targets:
            final_state = state
            break

        heads = {}
        for idx, pos in enumerate(progress):
            if pos < targets[idx]:
                heads.setdefault(paper_queues[papers[idx]][pos], []).append(idx)

        # 固定色版遍历顺序，保证结果稳定
        for plate in sorted(heads):
            idxs = heads[plate]  # 同一色版队首的纸各不相同，每纸只推进一次
            nxt_progress = list(progress)
            for idx in idxs:
                nxt_progress[idx] += 1
            nxt = (tuple(nxt_progress), plate)
            # 换版口径：与上一批色版比；首批与印台当前色版相同（或印台为空）
            # 则不换版
            reference = last_plate if last_plate is not None else current_plate
            new_cost = cost + (
                0 if reference is None or plate == reference else 1
            )
            if new_cost < dist.get(nxt, 10**9):
                dist[nxt] = new_cost
                tie += 1
                prev[nxt] = (state, plate)
                heapq.heappush(heap, (new_cost, tie, nxt))

    if final_state is None:  # 理论上不可达
        raise RuntimeError("排程失败：存在无法推进的纸")

    # 回溯重建批次：每条边就是一批，纸号天然不会在一批内重复
    steps = []
    state = final_state
    while state != start:
        old_state, plate = prev[state]
        old_progress = old_state[0]
        progress = state[0]
        batch_papers = [
            papers[idx]
            for idx in range(len(papers))
            if progress[idx] == old_progress[idx] + 1
        ]
        steps.append((plate, sorted(batch_papers)))
        state = old_state
    steps.reverse()

    return [{"plate": plate, "papers": batch_papers}
            for plate, batch_papers in steps]


def total_plate_changes(batches, current_plate):
    """统计续印单的换版总次数。

    current_plate 为空字符串表示印台尚未装版：首批只是装版，不计换版。
    """
    changes = 0
    plate = current_plate or None
    for b in batches:
        if plate is not None and b["plate"] != plate:
            changes += 1
        plate = b["plate"]
    return changes
