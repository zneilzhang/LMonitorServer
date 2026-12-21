"""总览页辅助接口。

GET /api/overview/top-procs（v0.1）
- 仅返回当前在线服务器（规则与 live.py 一致：非未接入类型、已配置密钥、last_seen 在 15s 内）；
- 每台取 procs_raw 最新快照按 cpu 降序前 5 条（cpu 相同按 pid 升序，保证顺序稳定）；
- 按 servers.id 升序返回，供前端「各服务器 Top 5」饼图轮播与「最高占用进程」卡片实时展示。

GET /api/overview/links（v1.6）
- 服务器 IP 正/反链图：以在线服务器最新 conns 快照（探针上报的 ESTABLISHED TCP 连接聚合）生成有向链路；
- 正向链（forward）：服务器主动出站 服务器IP → 对端IP；反向链（reverse）：对端主动入站 对端IP → 服务器IP；
- 同一对 IP 的双向观测合并为一条有向边（forward / reverse 分别计数）；
- 节点包含全部纳管服务器（含离线/异常，按状态标记），以及链路涉及的外部对端 IP（按连接数保留 Top 16）；
- 仅在线服务器贡献链路，离线/未配置密钥/未接入探针的旧快照不参与，保证图实时性。
"""
import collections
import time

from fastapi import APIRouter, Request

from .auth import require_user
from .db import get_db, parse_roles
from .http_util import json_response

router = APIRouter(prefix="/api/overview", tags=["overview"])

ONLINE_WINDOW_S = 15
NOT_INSTRUMENTED_TYPES = ("harmonyos", "android")
TOP_N = 5
MAX_PEERS = 16


@router.get("/top-procs")
def top_procs(request: Request):
    require_user(request)
    now = int(time.time())
    db = get_db()
    rows = db.execute(
        "SELECT id, name, ip, type, key_hash, last_seen FROM servers ORDER BY id"
    ).fetchall()

    online = []
    for r in rows:
        if r["type"] in NOT_INSTRUMENTED_TYPES:
            continue
        if not r["key_hash"]:
            continue
        if r["last_seen"] is None or now - r["last_seen"] > ONLINE_WINDOW_S:
            continue
        online.append(r)

    # 逐台取「最新一批 Top5」：procs_raw 主键 (server_id, ts, pid) 可让 MAX(ts) 与明细
    # 都走索引定位（各 0.01ms 级）；实测改成多机一次性 IN + 相关子查询会退化为
    # 全表相关扫描（414k 行 × 子查询，148ms），故保留逐台查询。
    items = []
    for r in online:
        latest = db.execute(
            "SELECT MAX(ts) AS t FROM procs_raw WHERE server_id = ?", (r["id"],)
        ).fetchone()["t"]
        procs = []
        if latest is not None:
            procs = [
                {"pid": p["pid"], "name": p["name"], "cpu": p["cpu"], "mem": p["mem"]}
                for p in db.execute(
                    "SELECT pid, name, cpu, mem FROM procs_raw "
                    "WHERE server_id = ? AND ts = ? ORDER BY cpu DESC, pid ASC LIMIT ?",
                    (r["id"], latest, TOP_N),
                ).fetchall()
            ]
        items.append({
            "server_id": r["id"],
            "name": r["name"],
            "ip": r["ip"],
            "procs": procs,
        })
    return json_response({"ts": now, "items": items})



def _server_status(row, now):
    if row["type"] in NOT_INSTRUMENTED_TYPES:
        return "not_instrumented"
    if not row["key_hash"]:
        return "no_key"
    if row["last_seen"] is None or now - row["last_seen"] > ONLINE_WINDOW_S:
        return "offline"
    return "online"


@router.get("/links")
def links(request: Request):
    require_user(request)
    now = int(time.time())
    db = get_db()
    rows = db.execute(
        "SELECT id, name, ip, type, key_hash, last_seen, roles FROM servers ORDER BY id"
    ).fetchall()

    nodes = {}
    online_ids = set()
    for r in rows:
        st = _server_status(r, now)
        nodes[r["ip"]] = {
            "id": r["ip"],
            "kind": "server",
            "server_id": r["id"],
            "name": r["name"],
            "ip": r["ip"],
            "type": r["type"],
            "status": st,
            "roles": parse_roles(r["roles"]),
        }
        if st == "online":
            online_ids.add(r["id"])

    edges = {}
    if online_ids:
        marks = ",".join("?" * len(online_ids))
        conn_rows = db.execute(
            "SELECT server_id, peer_ip, direction, connections, ports FROM conns "
            "WHERE server_id IN (%s)" % marks, sorted(online_ids),
        ).fetchall()
        ip_by_id = {r["id"]: r["ip"] for r in rows}
        for c in conn_rows:
            server_ip = ip_by_id.get(c["server_id"]) or ""
            peer = c["peer_ip"]
            if not peer or peer == server_ip:
                continue
            if c["direction"] == "out":
                src, dst, kind = server_ip, peer, "forward"
            else:
                src, dst, kind = peer, server_ip, "reverse"
            e = edges.setdefault((src, dst), {"forward": 0, "reverse": 0, "ports": []})
            e[kind] += int(c["connections"] or 0)
            if c["ports"]:
                for part in str(c["ports"]).split(","):
                    part = part.strip()
                    if part and part not in e["ports"] and len(e["ports"]) < 6:
                        e["ports"].append(part)

    # 外部对端节点按连接数保留 Top MAX_PEERS，避免大流量主机产生海量节点
    ext_weight = collections.Counter()
    for (src, dst), e in edges.items():
        w = e["forward"] + e["reverse"]
        if src not in nodes:
            ext_weight[src] += w
        if dst not in nodes:
            ext_weight[dst] += w
    ranked = [ip for ip, _ in sorted(ext_weight.items(), key=lambda kv: (-kv[1], kv[0]))]
    kept = set(ranked[:MAX_PEERS])
    hidden = set(ranked[MAX_PEERS:])

    out_edges = []
    peer_weight = collections.Counter()
    for (src, dst), e in sorted(edges.items()):
        if src in hidden or dst in hidden:
            continue
        w = e["forward"] + e["reverse"]
        if src not in nodes:
            nodes[src] = {
                "id": src, "kind": "peer", "server_id": None, "name": "",
                "ip": src, "type": "", "status": "", "roles": [],
            }
        if dst not in nodes:
            nodes[dst] = {
                "id": dst, "kind": "peer", "server_id": None, "name": "",
                "ip": dst, "type": "", "status": "", "roles": [],
            }
        peer_weight[src] += w
        peer_weight[dst] += w
        out_edges.append({
            "source": src,
            "target": dst,
            "forward": e["forward"],
            "reverse": e["reverse"],
            "connections": max(e["forward"], e["reverse"]),
            "ports": ", ".join(e["ports"]),
        })

    for ip, n in nodes.items():
        if n["kind"] == "peer":
            n["connections"] = peer_weight.get(ip, 0)

    node_list = [n for n in nodes.values() if n["kind"] == "server"]
    node_list.sort(key=lambda n: (n.get("server_id") or 0))
    peer_nodes = [n for n in nodes.values() if n["kind"] == "peer"]
    peer_nodes.sort(key=lambda n: (-n.get("connections", 0), n["ip"]))
    node_list.extend(peer_nodes)

    return json_response({
        "ts": now,
        "nodes": node_list,
        "edges": out_edges,
        "peer_limit": MAX_PEERS,
        "hidden_peers": len(hidden),
    })

